"""Dagster orchestration - docs/architecture.md delivery plan phase 05.

Two jobs sharing the same eight steps (sync -> build ODS -> test ODS ->
build DI -> test DI -> build Data Lake -> test Data Lake), parameterized
differently:

- in_window_job: every ~2 min, lookback_days=1, require_final=False.
  Pulls whatever's Live or Final right now; a Live game's pitch count is
  naturally partial, so no completeness assertion. Rebuilds ODS
  incrementally, for only the game_pks sync just landed, and runs the
  incremental dbt models (stg_pitch, fct_called_pitch) incrementally.
- reconciliation_job: nightly, lookback_days=7, require_final=True.
  Re-pulls the last week and asserts completeness strictly - this is what
  absorbs Statcast's post-hoc revisions (CLAUDE.md fact #4) - and rebuilds
  ODS in full and --full-refreshes the dbt layers, which together are the
  incremental path's daily reset.

Bronze/silver/gold (ODS / DI / Data Lake, the project's preferred terms per
CLAUDE.md) are broken into separate build-then-test op pairs rather than
one `dbt build` call, so a failure surfaces as its own red box in the
Dagster run graph with its own captured logs, instead of everyone having
to dig through one combined dbt log to find which layer broke:

  build_ods_{incremental,full} -> test_ods -> build_di_{incremental,full}
      -> test_di -> build_lake_{incremental,full} -> test_lake

Each build op runs `dbt run --select <layer>`; each test op runs
`dbt test --select <layer>`. dbt's indirect test selection means
`--select staging` also pulls in the singular tests under dbt/tests/ that
ref() a staging model (e.g. assert_stg_pitch_unique_key), and likewise
`--select lake` pulls in the fct_*/agg_*/dim_* singular tests - so
"test_di"/"test_lake" run the full test suite for that layer, not just
inline schema.yml tests. test_ods runs against dbt sources
(`--select source:ods`) rather than a dbt-managed layer, since ODS itself
is plain DuckDB table loads with no transformation (see _sources.yml for
the not_null tests it checks).

A failure at any step stops the chain there - build_lake/test_lake never
run if test_di fails - since each op takes the previous op's output as
its input and Dagster won't execute an op whose upstream failed. That
chained value is the list of game_pks sync landed: build_ods needs it to
scope an incremental rebuild, and every op after it uses only whether the
list is empty, as the "nothing happened this tick, skip" signal.

Plain @op/@job rather than @asset or the dagster-dbt integration: at this
scale (a handful of models, one warehouse file) the asset-lineage/manifest
machinery is more ceremony than the pipeline needs yet. dbt runs as a
subprocess step rather than through dagster-dbt for the same reason - one
fewer dependency, one fewer thing to keep in sync with the dbt project.
"""
from __future__ import annotations

import sys
from pathlib import Path

from dagster import DefaultScheduleStatus, Definitions, ScheduleDefinition, job, op

REPO_ROOT = Path(__file__).resolve().parents[3]
DBT_DIR = REPO_ROOT / "dbt"

# Resolve alongside the running interpreter rather than trusting PATH -
# pip always installs console scripts next to the interpreter it ran
# under, whether that's a venv (local dev) or the system Python a Docker
# image uses directly. Bare "dbt" on PATH isn't reliable in either case
# without an activated shell.
_DBT_BIN = Path(sys.executable).parent / ("dbt.exe" if sys.platform == "win32" else "dbt")
DBT_BIN = str(_DBT_BIN) if _DBT_BIN.exists() else "dbt"


def _sync_op_factory(name: str, lookback_days: int, require_final: bool,
                     bat_tracking: bool = False):
    @op(name=name)
    def _sync_op(context) -> list[int]:
        from mlb_pipeline.sync import run_sync

        result = run_sync(lookback_days=lookback_days, require_final=require_final,
                          bat_tracking=bat_tracking)
        context.log.info(str(result))
        if result.games_failed:
            raise Exception(f"completeness check failed for game_pks: {result.games_failed}")
        # The game_pks, not just the count: build_ods_incremental rebuilds
        # exactly these games rather than the whole bronze layer. Every
        # downstream op still only cares whether the list is empty.
        return result.game_pks_landed

    return _sync_op


sync_realtime_op = _sync_op_factory("sync_realtime", lookback_days=1, require_final=False)
sync_reconciliation_op = _sync_op_factory(
    "sync_reconciliation", lookback_days=7, require_final=True, bat_tracking=True
)


def _build_ods_op_factory(name: str, incremental: bool):
    """ODS build op, incremental for in_window_job and full for reconciliation.

    in_window_job passes sync's landed game_pks straight through, so the
    tick only re-reads the handful of bronze partitions that actually
    changed. Measured on burrow 2026-09-12: 15 of 4,668 partitions changed
    in 24h, while a full rebuild re-read all 4,668 every 5 minutes at
    ~225s a time.

    reconciliation_job stays a full rebuild on purpose. It's the job that
    exists to absorb everything after the fact (CLAUDE.md fact #4), it runs
    once a day well off-peak, and it gives the incremental path a hard
    daily reset - so any drift it could accumulate (a bronze file rewritten
    out of band, a game that never landed cleanly on any tick) can never
    outlive one night.
    """

    @op(name=name)
    def _build_ods(context, game_pks: list[int]) -> list[int]:
        # Skip the rebuild entirely when sync found nothing worth landing -
        # most ticks outside a game window, and every tick across a
        # 6-month offseason. Avoids burning the DuckDB write lock (which the
        # UI also needs) and CPU on a no-op scan of unchanged bronze files.
        if not game_pks:
            context.log.info("no games landed this tick - skipping ODS rebuild")
            return []

        from mlb_pipeline import ods

        counts = ods.build_all(game_pks=game_pks if incremental else None)
        context.log.info(str(counts))
        return game_pks

    return _build_ods


build_ods_incremental_op = _build_ods_op_factory("build_ods_incremental", incremental=True)
build_ods_full_op = _build_ods_op_factory("build_ods_full", incremental=False)


def _run_dbt(context, args: list[str], env_overrides: dict[str, str] | None = None):
    import os
    import subprocess

    from mlb_pipeline.config import WAREHOUSE_PATH

    # subprocess only inherits the *original* env var string, not
    # config.py's resolved absolute Path - if MLB_WAREHOUSE_PATH was ever
    # set as relative, dbt (running with cwd=DBT_DIR) would resolve it
    # relative to dbt/, a different file than the one the ODS build op just
    # wrote to from the repo root. Force it absolute here explicitly.
    env = {**os.environ, "MLB_WAREHOUSE_PATH": str(WAREHOUSE_PATH), **(env_overrides or {})}

    result = subprocess.run(
        [DBT_BIN, *args, "--profiles-dir", "."],
        cwd=DBT_DIR,
        env=env,
        capture_output=True,
        text=True,
    )
    context.log.info(result.stdout)
    if result.returncode != 0:
        context.log.error(result.stderr)
    return result.returncode, result.stdout, result.stderr


def _dbt_op_factory(name: str, dbt_args: list[str], env_overrides: dict[str, str] | None = None):
    @op(name=name)
    def _dbt_step(context, game_pks: list[int]) -> list[int]:
        if not game_pks:
            context.log.info(f"no games landed this tick - skipping {name}")
            return []

        returncode, _, _ = _run_dbt(context, dbt_args, env_overrides)
        if returncode != 0:
            raise Exception(f"{name} failed (exit {returncode}); see logs above")
        return game_pks

    return _dbt_step


# DI = staging models (dbt/models/staging), Data Lake = gold models
# (dbt/models/lake). Path-based selection ("staging"/"lake") also pulls in
# every singular test under dbt/tests/ that ref()s a model in that folder,
# via dbt's default indirect-selection behavior - so test_di/test_lake run
# that layer's full test suite, not just inline schema.yml tests.
# --exclude assert_stg_pitch_matches_feed_pitch_count, and this is a real
# ordering fix rather than a preference.
#
# That test compares di.stg_pitch against ods.statsapi_feed_pitch. dbt's
# default indirect selection is EAGER - a test is pulled in when ANY of its
# parents is selected - so referencing the ODS source drags it into this op,
# which runs BEFORE build_di has rebuilt stg_pitch. It therefore compares a
# freshly-rebuilt ODS table against a stale DI one.
#
# Usually invisible: the test only checks Final games, and a game's last
# pitches land while it is still Live, so by the time the status flips DI has
# caught up and the counts agree. It breaks the moment the two layers fall out
# of lockstep. Found live 2026-09-15 after ingestion had been paused for a day
# - ODS took a backfill of ten games from 09-13 while DI lagged one step, and
# every tick failed on gaps of 12 to 114 pitches. Rebuilding DI, with no other
# change, made the identical test pass.
#
# Excluding it here loses no coverage: `--select staging` selects it too (via
# stg_pitch, verified with `dbt ls`), so it still runs in test_di - at the
# point in the chain where both sides have actually been rebuilt. Before this
# it ran twice per job, once too early and once correctly.
test_ods_op = _dbt_op_factory(
    "test_ods",
    ["test", "--select", "source:ods",
     "--exclude", "assert_stg_pitch_matches_feed_pitch_count"],
)
test_di_op = _dbt_op_factory("test_di", ["test", "--select", "staging"])
test_lake_op = _dbt_op_factory("test_lake", ["test", "--select", "lake"])

# stg_pitch and fct_called_pitch are incremental models (see their
# headers). A realtime tick runs them incrementally; the nightly job
# --full-refreshes both layers, which is what absorbs Statcast's
# restatements outside the 7-day lookback and resets any drift the
# incremental path could accumulate - the dbt-layer counterpart of
# build_ods_full.
# A LOWER thread count here than the global MLB_DUCKDB_THREADS. Two reasons.
#
# The one that bites: dbt forces a full refresh when an incremental model
# finds an existing VIEW in its place (full_refresh_mode = should_full_
# refresh() or existing_relation.is_view). stg_pitch IS a view until this
# lands, so the very first tick after deploy rebuilds all 1.37M rows no
# matter which op runs it - and on 2 threads that OOMs, leaving the view
# in place so the NEXT tick does the same thing. That's a failure loop
# until someone runs a full refresh by hand, not a one-off. At threads=1
# the first tick just takes ~5 minutes once and succeeds.
#
# The cheap one: the steady-state incremental build is 4.3s on 2 threads
# (~7 days of games), so halving its parallelism costs a handful of
# seconds out of a ~2-minute tick. Not worth the sharp edge.
build_di_incremental_op = _dbt_op_factory(
    "build_di_incremental",
    ["run", "--select", "staging"],
    env_overrides={"MLB_DUCKDB_THREADS": "2"},
)
# MLB_DUCKDB_THREADS=2, same as the incremental op above. A full refresh of stg_pitch runs
# ~60 json_extract calls over all 1.37M rows of ods.savant_gf_pitch, and
# each one re-parses the whole ~2.3KB `pitch` document independently - so
# peak memory scales with extracts x threads, not with row count. Measured
# on burrow 2026-09-12 against the real bronze, CTAS over all 1.37M rows:
# at 4GB, 1 extract fine (9.2s), 10 fine (25.5s), 60 OOM on 2 threads in
# under a second, 60 fine on 1 thread (264s). At the raised 8GB limit the
# corner moves but doesn't disappear: 8GB/2 ok (149s), 8GB/4 OOM,
# 10GB/4 ok (116s) - roughly 4GB per 2 threads, so the global 4 threads
# does not fit at 8GB and 8 threads would need ~20GB this box lacks.
# preserve_insertion_order=false does NOT help - it isn't output
# buffering, it's the parse working set.
#
# build_lake_full is NOT affected: it reads stg_pitch as a TABLE, with no
# JSON left to parse, so it runs at the global thread count. Only the
# staging ops, the ones that touch the raw `pitch` blob, need the cap.
build_di_full_op = _dbt_op_factory(
    "build_di_full",
    ["run", "--select", "staging", "--full-refresh"],
    env_overrides={"MLB_DUCKDB_THREADS": "2"},
)

# --exclude dim_win_expectancy in-window, and NOT in the nightly job.
# The dim is a full aggregate over every pitch of every Final game, so it
# can't be built incrementally without a real rewrite (it's an avg per
# cell), and rebuilding it every couple of minutes while fct_called_pitch only
# re-grades the newest games is worse than not rebuilding it at all:
# today's pitches would be attributed against a dim that yesterday's
# pitches were never re-scored against. Freezing it between nightly runs
# means every row in fct_called_pitch, old and new, shares one
# win-probability snapshot. Costs nothing in accuracy either - it's an
# empirical average over 1.37M pitches; one evening's games don't move it.
#
# The matchup scorecard's component and projection models are excluded on
# exactly the same grounds, and the list is spelled out rather than
# globbed so adding a model to lake/ can't silently join the in-window
# tick. They are full aggregates over a season of pitches - a dense grid
# of empirical-Bayes cells - with no incremental form, and the projection
# is a convolution over every qualified batter/pitcher pair, so rebuilding
# them mid-game would re-score every matchup against components that have
# shifted by one evening's pitches. fct_plate_appearance is deliberately
# NOT excluded: it is incremental (delete+insert on game_pk, 7-day
# lookback) like fct_called_pitch, so it keeps up with live games at the
# same cost, and the components read a frozen snapshot of it between
# nightly runs exactly as fct_called_pitch reads a frozen dim.
MATCHUP_FULL_AGGREGATE_MODELS = [
    "int_matchup_pitch",
    "dim_matchup_cell",
    "agg_league_pitch_rates",
    "agg_batter_swing_profile",
    "agg_batter_contact",
    "agg_pitcher_arsenal",
    "agg_pitcher_contact",
    "fct_matchup_projection",
    "agg_matchup_baseline",
    "agg_matchup_card",
    # Pregame scorecards. Rebuilt nightly with everything else rather than
    # on the tick: they depend on fct_matchup_projection, which is a full
    # aggregate, so refreshing the cards more often than their own inputs
    # would buy nothing. A game added to the schedule during the day gets
    # its cards that night, which is well ahead of first pitch.
    "int_matchup_roster",
    "fct_matchup_scheduled_pair",
    "agg_matchup_game_card",
    # The card's zone picture. Full-season aggregates over a 13-cell
    # display grid with no incremental form, and - like the cards
    # themselves - nothing a tick could usefully refresh: a hitter's
    # season-long zone surface does not move on the strength of the three
    # pitches he has seen since the last tick. Rebuilt nightly.
    "agg_batter_zone_cell",
    "agg_pitcher_zone_shape",
    # Where each pitcher releases each pitch, for the card video. Reparses
    # five fields of the season's raw Savant JSON (~22s): nightly only.
    "agg_pitcher_release",
    # Leverage index by plate-appearance starting state, for choosing which
    # live at-bats post to X. A full aggregate over every Final game and
    # built on dim_win_expectancy, which the tick already excludes.
    "agg_leverage_index",
]

build_lake_incremental_op = _dbt_op_factory(
    "build_lake_incremental",
    ["run", "--select", "lake", "--exclude", "dim_win_expectancy"]
    + MATCHUP_FULL_AGGREGATE_MODELS,
)
build_lake_full_op = _dbt_op_factory(
    "build_lake_full", ["run", "--select", "lake", "--full-refresh"]
)


@op
def export_site_op(context, game_pks: list[int]) -> list[int]:
    # Runs only after test_lake passes - fail-closed per CLAUDE.md
    # ("Publication is fail-closed... on failure nothing ships"): a gold
    # layer that failed its tests shouldn't get republished to the site.
    if not game_pks:
        context.log.info("no games landed this tick - skipping site export")
        return []

    from mlb_pipeline.export import export_all

    counts = export_all()
    context.log.info(str(counts))
    return game_pks


@job
def in_window_job() -> None:
    landed = sync_realtime_op()
    landed = build_ods_incremental_op(landed)
    landed = test_ods_op(landed)
    landed = build_di_incremental_op(landed)
    landed = test_di_op(landed)
    landed = build_lake_incremental_op(landed)
    landed = test_lake_op(landed)
    export_site_op(landed)


@job
def reconciliation_job() -> None:
    landed = sync_reconciliation_op()
    landed = build_ods_full_op(landed)
    landed = test_ods_op(landed)
    landed = build_di_full_op(landed)
    landed = test_di_op(landed)
    landed = build_lake_full_op(landed)
    landed = test_lake_op(landed)
    export_site_op(landed)


# Both jobs write to the same DuckDB warehouse (the ODS build op, then every
# dbt build/test step) - in_window_job and reconciliation_job stepping on
# EACH OTHER is exactly the same DuckDB-single-writer-lock collision as
# in_window_job stepping on itself, just between the two job types instead
# of within one. reconciliation_job only fires once a day, but whole-
# league in_window_job ticks now regularly run 5-12+ minutes (see its own
# comment below), so a 09:00 UTC reconciliation launch has a real, if
# small, chance of landing mid-tick. One shared check, used by both
# schedules, so neither ever launches while the other is mid-run.
_PIPELINE_JOB_NAMES = ("in_window_job", "reconciliation_job")

# There's no dagster.yaml on burrow, so no run_monitoring is configured to
# detect a run whose process died mid-execution (e.g. killed by a deploy's
# docker-compose restart) and mark it FAILURE - it just sits in STARTED
# forever. Verified live: exactly this orphaned a handful of runs and, via
# this same in-progress check, wedged the schedule from ever launching
# again for ~9.5 hours straight. A real tick finishes in single-digit
# minutes even at whole-league scale (observed worst case ~12 min); this
# cutoff is generous headroom above that, not a tight SLA - past it, a
# still-STARTED run is far more likely orphaned than genuinely running,
# so it's treated as stale rather than blocking every future tick forever.
_MAX_REASONABLE_RUN_MINUTES = 30


def _pipeline_run_in_progress(instance) -> bool:
    import time

    from dagster import DagsterRunStatus, RunsFilter

    in_progress_statuses = [
        DagsterRunStatus.QUEUED,
        DagsterRunStatus.STARTING,
        DagsterRunStatus.STARTED,
    ]
    cutoff = time.time() - _MAX_REASONABLE_RUN_MINUTES * 60

    for name in _PIPELINE_JOB_NAMES:
        records = instance.get_run_records(
            filters=RunsFilter(job_name=name, statuses=in_progress_statuses),
            limit=10,
        )
        for record in records:
            # No start_time yet (QUEUED, about to start) is the one case
            # that can't be judged stale by age - treat it as genuinely
            # in progress rather than guessing.
            if record.start_time is None or record.start_time >= cutoff:
                return True
    return False


def _has_active_game_window(context) -> bool:
    from mlb_pipeline.sync import should_run_in_window

    if not should_run_in_window():
        return False

    # Whole-league ingestion (team_id=None - every team, not just the
    # Orioles) made a single in_window_job tick take anywhere from a
    # couple minutes to 10+, since sync now pulls every live/final game
    # league-wide instead of at most one. That regularly exceeds the 5-min
    # cron interval, so without this check the next tick launches while
    # the previous one (or a reconciliation_job run) is still mid-build -
    # both processes then fight over DuckDB's single-writer lock and the
    # newer one fails outright (verified live: near-constant STEP_FAILURE
    # on the ODS build op once league-wide ingestion went out). Skipping the
    # tick instead of launching a doomed-to-collide run means every tick
    # either does real work or costs a couple cheap run-records queries -
    # no wasted syncs, no noisy failed-run pileup in the UI, and the next
    # tick picks up wherever the last one left off as soon as it's
    # actually free.
    return not _pipeline_run_in_progress(context.instance)


def _no_conflicting_pipeline_run(context) -> bool:
    return not _pipeline_run_in_progress(context.instance)


# Cron evaluates every 2 min, all day, but should_execute skips the tick
# unless (a) there's a game live, starting soon, or freshly final
# (mlb_pipeline.sync.should_run_in_window, league-wide - team_id=None) and
# (b) no in_window_job run is already in progress - so the DuckDB write
# lock and CPU on burrow (shared with other services) only
# actually get used during a real game window, one run at a time, not on
# a schedule-shaped guess at one or in overlapping pairs. League-wide, the
# game-window check alone is true for most of the in-season day (some
# team is almost always playing), which is the point - every team's games
# need picking up, not just the Orioles'. should_execute's game-window
# half is just one lightweight StatsAPI schedule call, no DuckDB access,
# so evaluating it every 2 min is cheap regardless.
#
# default_status=RUNNING on both: Dagster schedules are off by default
# until someone toggles them on in the UI - the entire point here is
# automation with nobody watching a dashboard, so they need to start
# themselves the moment the daemon comes up.
# Every 2 minutes, down from 5 (2026-09-12). The point of this whole
# performance pass is getting called-pitch data onto the site while the
# game is still on, and once the tick itself dropped to ~2 min the CRON
# INTERVAL became the dominant term in end-to-end staleness, not the run.
# Before: 8.5-9 min runs against a 5-min cron meant the overlap guard
# skipped every other tick, so the site updated every ~10 min and was up
# to ~19 min stale. At a 2-min cron with a ~2-min tick, should_execute
# skips whatever would collide and the effective cadence settles at
# roughly the run duration - i.e. as fast as the pipeline can go.
#
# Note this does NOT raise the request rate at the sources: http.get
# self-throttles to 1 req/sec globally (config.REQUEST_INTERVAL_SECONDS),
# so a tighter cron changes total daily volume, never the rate MLBAM
# actually sees.
in_window_schedule = ScheduleDefinition(
    job=in_window_job,
    # February to November (spring training to the World Series). In December and
    # January every tick only fetched an empty schedule: 720 fetches a day on
    # a shared host. reconciliation_job still runs daily.
    cron_schedule="*/2 * * 2-11 *",
    default_status=DefaultScheduleStatus.RUNNING,
    should_execute=_has_active_game_window,
)

# 09:00 UTC = early morning US Eastern, per burrow's confirmed UTC clock -
# after essentially all games have gone Final. should_execute here only
# guards against colliding with an in_window_job tick still running past
# 09:00 - if that happens, this launch is simply skipped for the day and
# picked up by tomorrow's run (reconciliation always re-covers the last 7
# days, so a single missed night isn't a real data gap).
reconciliation_schedule = ScheduleDefinition(
    job=reconciliation_job,
    cron_schedule="0 9 * * *",
    default_status=DefaultScheduleStatus.RUNNING,
    should_execute=_no_conflicting_pipeline_run,
)

defs = Definitions(
    jobs=[in_window_job, reconciliation_job],
    schedules=[in_window_schedule, reconciliation_schedule],
)
