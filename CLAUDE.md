# CLAUDE.md - working context

Pitch-level MLB pipeline analysing called ball/strike accuracy and its win-expectancy
impact, plus a second product: projected plate-appearance outcomes from a batter's swing
profile against a pitcher's arsenal, drawn as a card before each at-bat.

Read `docs/architecture.md` for the platform design, `docs/data-sources.md` for the source
analysis and `docs/matchup-scorecard.md` for the matchup model. The model's verdict is that
it is **level with a naive Log5 blend, not better** - read "Matchup scorecard" below before
building on it.

These are the engineering notes: facts about the data that were established empirically,
and the traps found while building. "burrow" is the home server the pipeline runs on. This
is a published copy, so notes on running that server are left out.

Run the tests with:

```
python3 -m venv .venv && .venv/bin/pip install -e '.[dev,transform,orchestration,cards]'
.venv/bin/python -m pytest -q
```

---

## Non-obvious facts about the data

These were established empirically against live endpoints. Do not re-derive them, and do
not assume a fresh reading of the docs will surface them.

**1. Savant's CSV search silently truncates at 25,000 rows.** A month-wide pull returns
HTTP 200 with exactly 25,000 rows and no warning, containing only the *most recent* days —
it sorts descending by date and drops the tail. Ingest per `game_pk` via
`https://baseballsavant.mlb.com/gf?game_pk=<id>` instead, and assert per-game completeness
against StatsAPI. A bronze row count of exactly 24,999 is the signature of this failure.

**2. 2026 changed the coordinate system.** With ABS league-wide, `plate_x`/`plate_z` moved
from front-of-plate (≤2025) to middle-of-plate (2026+), and `sz_top`/`sz_bot` went from
stringer-set to ABS-derived (53.5% / 27% of batter height, verified: ratio 0.5047 ±0.0001,
constant per batter). **Any zone metric spanning 2025→2026 compares two different
systems.** Silver must carry an explicit `location_basis` column and gold must never mix
values within one aggregate.

**3. A strike is any part of the ball touching the zone**, not the ball's centre.
Empirically fitted: the 50% called-strike crossover sits at ~0.83 ft, matching
`8.5" plate half-width + 1.45" ball radius = 0.829 ft`. Using centre-of-ball produces a
spurious 25:1 asymmetry between stolen and lost strikes. Correct rule gives ~5.4% of takes
miscalled, split roughly evenly.

**4. Statcast restates "final" data for days.** Pitch classification, exit velocity and
expected-outcome fields get reprocessed. Use `incremental_strategy='merge'` keyed on
`(game_pk, at_bat_number, pitch_number)` with a 7-day lookback. Never append-only.

**5. High null rates are structural, not defects.** `launch_speed` 67% null (balls in play
only), `bat_speed` 55% (swings only), `miss_distance` 90% (whiffs only). All null tests
must be conditional on event type or the suite cries wolf.

**6. Other traps.** `game_type` includes spring training — filter explicitly. Doubleheaders
share a `game_date` with distinct `game_pk` — never key on date. `player_name` is the
*pitcher* when `player_type=pitcher`, formatted `"Last, First"` — join on integer IDs only.
`pybaseball`'s last PyPI release is 2.2.7 (Sept 2023), three seasons stale — hit the HTTP
endpoints directly.

**8. Pitch-timer violations land as pseudo-pitch entries in `/gf`.** An automatic ball
(`call: "VP"`) or automatic strike (`call: "AC"`) from a pitch-clock violation gets its own
entry in `team_home`/`team_away` alongside real pitches, but with `pitch_number: null` and
no location/velocity fields — no ball was thrown. `feed/live`'s `isPitch` flag correctly
excludes them. Any per-game pitch count from `/gf` must filter on `pitch_number is not
None` or it overcounts by one per violation and trips the completeness guard against
StatsAPI. Verified on `game_pk` 777655 (VP, 2025-06-03) and 777645 (AC, 2025-06-04).

**10. `savant_gf_pitch` has no calendar date, only a season `year`.** `stg_pitch`'s
`official_date`/`game_date` come from a join to `ods.statsapi_schedule_game` on `game_pk` —
without it there is no way to say which day a pitch was thrown. If a future change drops
that join, every date-based trend/aggregate silently breaks (nulls, not errors, since it's
a `left join` — there's a `not_null` test on `official_date` in both `stg_pitch` and
`fct_called_pitch` guarding this).

**11. A Live game's two data sources can legitimately disagree by a pitch or two.**
Realtime sync fetches Savant `/gf` and StatsAPI `/feed/live` as two separate HTTP calls a
moment apart; a real pitch can land in the gap. `assert_stg_pitch_matches_feed_pitch_count`
(dbt test) is scoped to `Final` games only for this reason — applying it to a `Live` game
fails on real, current data, not a bug. Found live via realtime sync on 2026-09-07.

**12. Licensing.** MLBAM terms permit individual, non-commercial, non-bulk use. Fine for a
portfolio project; do not redistribute datasets.

**13. Savant's `is_abs_challenge` flag records that a pitch was challenged, not the
outcome — and the `pitch_call`/`plate_x`/`plate_z` it carries for that pitch already
reflect the POST-REVIEW corrected state, not what the human plate umpire actually called
in real time.** Proven empirically before the fix: all 193 `is_abs_challenge=true` pitches
at full backfill scale showed `is_correct=true` under the naive geometry comparison —
statistically implausible at a ~93% league baseline. The real per-pitch outcome signal is
StatsAPI `feed/live`'s `reviewDetails.isOverturned`, exposed via the new `stg_review`
model and joined into `fct_called_pitch` as `was_overturned`
(`dbt/models/staging/stg_review.sql`, `dbt/models/lake/fct_called_pitch.sql`). Join key:
StatsAPI's `atBatIndex` is 0-indexed, Savant's `at_bat_number` is 1-indexed for the same
at-bat (`atBatIndex + 1 = at_bat_number`); `pitchNumber` matches directly. Of 193
challenged pitches, 129 matched a `reviewDetails` record and 74 were genuinely overturned —
those 74 are now correctly counted as misses. The 64 unmatched challenged pitches are a
known, unexplained gap (possible causes not yet ruled out: missing `feed_live` bronze for
some games, at-bat-index misalignment on suspended/doubleheader games) — they read as
not-overturned (the pre-fix, "trust Savant's recorded state" behavior) rather than being
excluded, so the fix is a strict improvement but not fully comprehensive yet. Separately,
`reviewDetails` isn't exclusive to ABS ball/strike challenges — reviewType `MJ` also
appears on checked-swing appeals (found 3 examples with a final call of `Foul`) — but this
is self-filtering for `fct_called_pitch` since `Foul` isn't in its taken-pitch grain. One
pitch (`game_pk` 778399, ab 29, pitch 8) showed `reviewDetails.isOverturned=true` with
Savant's `is_abs_challenge=false` — a real, low-impact (1/383k) edge case not yet
explained, noted rather than investigated further.

**14. `stg_pitch.events` is denormalised across the whole plate appearance.** The PA's
outcome is stamped on *every* pitch of that PA, not just the terminal one — 2026 shows
180,332 rows labelled `Strikeout` across 2,229 games, ~5x more than were actually thrown.
Any PA-grain metric must take the last pitch per `(game_pk, at_bat_number)`, which gives
the true 168,771 PAs and 37,174 strikeouts (22.0%, matching reality). There is no PA-grain
model in the warehouse — anything needing one has to build it. Verified 2026-09-13.

**15. Savant `/gf` carries no xwOBA, and `contextMetrics` is empty on all but batted
balls.** The pitch object has 98 fields (`stg_pitch` extracts ~60), but `contextMetrics` is
`{}` on every take, swing-and-miss and foul; on a ball in play it carries only
`homeRunBallparks` (how many of the 30 parks that ball would leave — a genuinely useful
park-neutral HR signal). `xba` exists on balls in play; expected wOBA does not exist
anywhere in the payload and must be derived from (launch_speed, launch_angle) if wanted.
Unextracted fields worth knowing about: full release/trajectory (`x0,y0,z0,vx0…az`),
`plateTime` (batter decision time), `pitcher_time_thru_order`, `is_bip_out`. Verified
against live `/gf` 2026-09-13.

**16. StatsAPI schedule `hydrate=probablePitcher,lineups` is the pregame spine.** Named
probable starters appear up to ~3 days out and the confirmed batting order once a game
reaches `Pre-Game`. Not currently ingested. This is the only way to know a matchup before
first pitch. Verified live 2026-09-13.

**21. `plate_x` and `pfx_x` are recorded in OPPOSITE reference frames.** Location is in
the catcher's frame; horizontal movement is in the pitcher's. They carry opposite signs
for the same physical direction, and nothing in the payload says so. Verified empirically
against 2026 rather than assumed:

| | |
|---|---|
| Hit-by-pitch mean `plate_x` | **-1.92 for a RHB**, **+2.01 for a LHB** (n=1,128/873) |
| Fastball (FF/SI) mean `pfx_x` | **+0.855 for a RHP**, **-0.892 for a LHP** |

A batter's body is on his own side of the plate, so negative `plate_x` is the third-base
side. A RHP's arm side is *also* the third-base side, so his fastball's arm-side run must
move toward negative `plate_x` - yet `pfx_x` reads positive. Cross-checked on pitch types
whose direction is unambiguous: a RHP's sweeper reads -1.126 (glove side) and his
changeup -1.323 (hardest arm-side run), both inverted the same way. `break_x_inches` is
`pfx_x * 12` exactly (correlation 1.000, slope 12.0) - same frame, same quantity,
different units, so it is not an independent cross-check.

**Why this matters more than an ordinary sign bug:** drawn un-flipped, every pitch on a
zone chart breaks the wrong way and the picture remains completely plausible - a sinker's
run and a slider's sweep simply trade places. There is no error, no null, nothing a range
test would catch. `agg_pitcher_zone_shape` does the flip once, in `break_norm_x`, whose
name states its frame, and `assert_matchup_zone_break_frame` asserts the physics so that
"fixing" the flip fails loudly. Anyone reading `pfx_x` raw for a new purpose has to redo
this decision.

**22. Bat tracking lives only in Savant's search CSV, never in feed/live and barely in
`/gf`.** Checked on game 849848 (2026-09-30). StatsAPI `feed/live`'s `hitData` has
launch/spray fields and no bat data. `/gf` has `batSpeed` alone (159 swings). The
`statcast_search/csv?game_pk=` CSV (119 columns) has the full set on 149 swings:
`bat_speed`, `swing_length`, `attack_angle`, `attack_direction`, `swing_path_tilt`,
`intercept_ball_minus_batter_pos_{x,y}_inches` (contact point vs the batter). Neither
Savant source timestamps a row (`sv_id` is blank in 2026), so how soon after a pitch it
appears has to be measured by polling against feed/live's `endTime`. The 10-swing gap
between `/gf` (159) and the CSV (149) is unexplained. The CSV's 4 extra rows over feed's
289 pitches were an intentional walk (`automatic_ball` x4), not pitch-clock pseudo-pitches.
Ingested as `savant_bat` bronze → `ods.savant_bat_pitch` (all VARCHAR, full rebuild) →
`stg_bat_tracking`, nightly only (`run_sync(bat_tracking=True)` in `reconciliation_job`)
and by `mlb-ingest backfill-bat --start --end`. Kept out of `stg_pitch` on purpose (its
cost scales with column count). DuckDB turns hive partitioning on by itself for
`game_pk=` paths, which silently replaced the CSV's text `game_pk` with a BIGINT, so the
read sets `hive_partitioning=false`.

**23. Savant's `outs` and `runnerOn*` are NOT the state a plate appearance starts in.**
Found 2026-10-03 building `agg_leverage_index`. `outs` is right except for a plate
appearance that starts with none out and ends in an out, which reads 1 - so the game's
leadoff hitter "starts" with one out in 3,413 of 4,913 Final games. `runnerOn1B..3B` on a
plate appearance's first pitch miss a runner who just reached about half the time (254 of
475 singles, 129 of 244 walks, in 60 recent games). StatsAPI's play log is the reliable
source: `count.outs` and `matchup.postOnFirst/Second/Third` after each play, now in
`ods.statsapi_feed_play_result` and lagged within the half by `stg_play_result` as
`pre_outs`/`pre_on_1b..3b`. **`dim_win_expectancy` and `fct_called_pitch.we_impact_batting`
still read the Savant fields** and carry both errors (not fixed: it changes the core
product's numbers and deserves its own change). Win probability for leverage is a smooth
model, not a table of state averages: noise in a state-average table inflated every
swing measured through it and compressed the index (a five-run 5th read 0.6, textbook
0.2); see the model's header.
---

## Conventions

- **Bronze is gzipped.** Raw JSON is ~2.5 MB/game; league-wide 2015–2026 is ~73 GB
  uncompressed and will not fit on the 81 GB free. Gzip brings it to ~7 GB. DuckDB reads
  `.json.gz` directly.
- **Bronze partitions by `game_pk`** — makes single-game re-pull cheap and avoids the 25k cap.
- **Bronze is the only thing worth backing up**; everything else is re-derivable.
- **Publication is fail-closed.** dbt tests gate the push. On failure nothing ships and the
  site serves the last verified version.
- **The transformation path is deterministic.** No LLM, no agent, no network calls in dbt.
- **Agent access is bounded by mount, not by prompt.** Triage tooling gets
  `dbt/target:ro` and no mount of the data directory. It never gates a publish.
- **Layer naming: ODS / Data Integration / Data Lake = bronze / silver / gold.** The project's
  preferred terms for the same three layers. ODS is bronze JSON migrated into DuckDB
  tables with no transformation — not a fourth layer. Lives in `warehouse.duckdb`
  (`/srv/mlb/warehouse.duckdb` on burrow), schema `ods`, built by `mlb-ingest build-ods`
  (`src/mlb_pipeline/ods.py`). Query it ad hoc with `mlb-ingest sql "<query>"`. Nested
  StatsAPI structs (`status`, `teams`, `venue`) are kept as structs rather than
  recursively flattened, since flattening `teams.home`/`teams.away` together collides
  fields like `wins` with no way to tell which side they came from — query with dot
  notation (`teams.home.team.id`). Data Integration (`di`: `stg_pitch`, `stg_official`)
  and a first Data Lake cut (`lake`: `fct_called_pitch`, `agg_team_correctness`) are live
  as of 2026-09-07 — correctness only, no win-expectancy attribution yet, no SCD-2 dims
  (needs StatsAPI `/transactions`, not yet ingested).

## Operating the pipeline

Things that bit us building the Dagster/Docker automation (phase 05, 2026-09-07) —
read before touching any of this again.

- **The manual query UI (`mlb-ingest ui`) and the Dagster jobs cannot run at the same
  time.** Both need DuckDB's single-writer lock on `warehouse.duckdb`. Leaving the UI open
  is fine between games, but a scheduled run that lands mid-session fails cleanly on a
  lock conflict (verified live) rather than corrupting anything — still, stop the UI
  before a game window if you're actively using it, and don't leave it running for days.
- **`read_json_auto` infers the *entire* JSON file, not just the columns you select.**
  `statsapi_feed`'s `gameData.players` is a map keyed by dynamic per-game player-ID
  strings; `union_by_name=true` across many games unifies it into one struct with a field
  per distinct player ever seen, which OOM'd at 3.7GB after just 3 games even though the
  query never touches `gameData`. Fixed in `ods.py` by forcing `gameData`/`liveData` to
  stay opaque `JSON` (`columns={'gameData': 'JSON', 'liveData': 'JSON'}`) and pulling out
  only what's needed with `json_extract`/`json_extract_string` instead of native struct
  access. Watch for this pattern anywhere else a bronze source has a dynamic-key map.
- **Config paths must be `.resolve()`d to absolute.** The Dagster job runs `ods.build_all()`
  from the repo root but the `dbt build` subprocess with `cwd=dbt/` — a relative
  `MLB_WAREHOUSE_PATH` resolved to two different files across that boundary ("schema ods
  does not exist"). `config.py`'s paths are absolute now; `dbt_build_op` also explicitly
  overrides the subprocess's env with the resolved path, since `subprocess.run` only
  inherits the *original* env var string, not `config.py`'s resolved value.
- **Dagster schedules default to OFF.** `ScheduleDefinition` needs
  `default_status=DefaultScheduleStatus.RUNNING` or nothing runs until someone manually
  toggles it in the UI — silent, easy to miss, defeats the entire point of automating this.
- **Starting `dagster-daemon` and `dagster-webserver` at the exact same instant on a fresh
  `DAGSTER_HOME` races.** Both try to run the initial SQLite storage migration
  simultaneously → "alembic_version has more than one head". Bring the daemon up first,
  let it finish, then start the webserver. Once storage exists this isn't an issue.
- **Files a container writes into a bind mount come out root-owned on the host** (no user
  remapping in the Dockerfile) — the deploy user can't `rm` them without sudo. Clean up via
  Docker itself instead: `docker run --rm -v /srv/mlb/dagster_home:/data alpine rm -rf
  /data/* /data/.[!.]*`.
- **burrow's docker-compose is v1.29.2** (no `docker compose` v2 plugin). The Swarm-only
  `deploy.resources.limits` block is silently ignored by a plain `docker-compose up`
  outside Swarm mode. Use compose file `version: "2.4"` with top-level `mem_limit`/`cpus`
  instead — verified enforced via `docker inspect --format '{{.HostConfig.Memory}}'`.
- **No `.dockerignore` sent 541MB of build context** (`.venv/`, `.git/`, `lake/`, the
  warehouse file) on every `docker-compose build`. Added one mirroring `.gitignore`,
  dropped to ~300KB.
- **Astro layout `<style>` blocks don't reach slotted content from a child page** —
  scoped CSS compiles to `.foo[data-astro-cid-xxxxx]`, and that attribute only gets
  attached to elements literally written in the layout's own template. A `<div>` in
  `index.astro` passed through `Base.astro`'s `<slot />` never receives the layout's
  scope attribute, so any layout style targeting it (table/th/td, `.table-scroll`, rate
  colors) silently never matches — no error, the rule just doesn't apply. Symptom looked
  like a real bug (page scrolled horizontally instead of the table container) but the
  real cause was CSS that never took effect at all. Fixed with `<style is:global>` on
  the shared layout's style block. Verified via `getComputedStyle` + `el.scrollLeft`,
  not just a screenshot — the screenshot alone looked identical before and after the
  first (wrong) fix attempt.
- **`read_json_auto`'s per-column `columns=` override doesn't fully sidestep the
  dynamic-key-map problem for every file shape** — `ods.savant_gf_pitch`'s own
  `boxscore.teams.{home,away}.players` (same dynamic per-game player-ID-keyed map as the
  `gameData.players` bug above, just in a branch not yet forced to JSON) crashed for real
  at full 2025+2026 backfill scale: 5GB+ RSS and climbing, killed by the container's
  heartbeat check after ~8 minutes. Fixed the same way (`columns={'team_home': 'JSON',
  'team_away': 'JSON'}`, `json_extract`/`->>` instead of native struct access) — but this
  time verified at the *actual* full scale (739,411 pitches, 28.7s, real 4GB limit), not
  just a handful of games. An artificially tight test memory limit (300MB) gave a false
  negative first — always retest a JSON-scaling fix against the real production memory
  limit, not an arbitrarily small one, before trusting the result either way.
- **A schedule source can carry more than one row per `game_pk`** — verified live:
  `game_pk` 776691 (2025-08-19) appeared twice, once `Postponed` once `Final`, apparently
  StatsAPI's own representation of a same-day postponement-then-completion. Joining
  `stg_pitch` straight against the raw schedule source fanned this out into ~10,500
  duplicate pitch rows — invisible at the handful-of-games scale this pipeline was
  tested against. Fixed with a dedicated `stg_game` model (one row per `game_pk`,
  preferring `Final` when duplicated) with its own `unique` test on `game_pk`, so a
  recurrence is caught at the source instead of surfacing as a downstream symptom.
- **A tiny fraction of pitches genuinely have null `plate_x`/`plate_z`** in the source
  JSON itself (141/~512k called pitches at full backfill scale, ~0.03%) — verified
  against the raw bronze directly, not an extraction bug: a real Hawk-Eye tracking
  dropout, structural like the other genuinely-missing fields data-sources.md documents.
  `fct_called_pitch` excludes these rather than carrying them through with a null
  `should_be_strike` — a pitch the fact table can't grade doesn't belong in a table whose
  whole purpose is grading.
- **`docker-compose` v1.29.2 fails to *recreate* a running container from a newly-built
  BuildKit image** (`KeyError: 'ContainerConfig'` — a known upstream compose v1/BuildKit
  metadata incompatibility). `docker-compose up -d` after a rebuild errors on existing
  containers; `docker-compose down` then `up -d` (fresh creation, not recreation) avoids
  the broken code path.
- **`stg_pitch` is a TABLE now, not a view, and a full refresh of it must run on ONE
  DuckDB thread.** Its ~60 `json_extract`s each re-parse the whole ~2.3KB `pitch`
  document independently, so peak memory scales with *extracts x threads*, not with row
  count. Measured on burrow 2026-09-12, CTAS over all 1.37M rows at the 4GB production
  limit: 1 extract 9.2s, 10 extracts 25.5s, **60 extracts OOM at 3.7 GiB in under a
  second on 2 threads**, 60 extracts fine on 1 thread (264s). `preserve_insertion_order
  = false` does NOT help — it isn't output buffering, it's the parse working set, and
  raising `memory_limit` isn't available (it's pinned below the container cap on
  purpose). Only `build_di_full` needs this; it passes `MLB_DUCKDB_THREADS=1` to that
  one dbt subprocess. The realtime incremental build touches ~7 days of games and runs
  in 4.3s on 2 threads, and `build_lake_full` reads `stg_pitch` as a table with no JSON
  left to parse, so both stay on 2 threads. **If anyone ever adds columns to
  `stg_pitch`, this gets worse, not better.**
  **The fix options are now benchmarked** (2026-09-13, 1.38M rows from real bronze, 4GB
  limit, fresh process per variant — full table and caveats in
  `docs/matchup-scorecard.md` §5.3). Current approach OOMs at 62 cols on 2 threads in
  0.9s, reproducing the failure above. The list-form `json_extract(pitch, [...])`
  suggested here previously does work (19.2s), but is NOT the best option:
  `from_json(pitch, '<declared schema>')` is 11.3s, and **typing the pitch object once in
  ODS so `stg_pitch` does no JSON work at all is 1.4s (1.6s at 98 columns, 1.87 GiB)** —
  ~165x faster than the 264s 1-thread refresh, and it removes the `MLB_DUCKDB_THREADS=1`
  special-casing entirely. All three verified byte-identical to today via two-way
  `EXCEPT ALL`. Still unimplemented, but no longer unmeasured.
  Caveat if you do the ODS-typing one: a declared schema silently drops unnamed keys, and
  **the corpus has 117 distinct pitch keys while any single game shows only 98, with just
  25 present on every pitch** — so pin the schema from a corpus-wide `json_keys` census,
  not from one game, keep the raw blob column alongside the typed ones (measured: +0.38 GB
  on a 1.57 GB table), and add a key-census test so drift fails loudly.
  Both `build_di` ops pass `MLB_DUCKDB_THREADS=1`, not just the full-refresh one:
  dbt forces a full rebuild whenever an incremental model finds an existing VIEW in its
  place (`full_refresh_mode = should_full_refresh() or existing_relation.is_view`), so
  the first tick after any deploy that turns a view into an incremental table rebuilds
  everything regardless of which op runs it — and an OOM there leaves the view in place,
  so the next tick repeats it. A failure loop, not a one-off.
- **`stg_pitch` and `fct_called_pitch` are incremental (`delete+insert` on `game_pk`,
  7-day lookback).** Per-game replacement, not merge on `(game_pk, at_bat_number,
  pitch_number)` as fact #4 describes: `fct_called_pitch` FILTERS (takes only, non-null
  location), so a pitch restated out of scope must be able to *leave* the table — a
  key-matched merge would never revisit it and would strand it there, graded, forever.
  The lookback is measured from `max(official_date)` in the target table, not wall-clock
  today, so a pipeline that's been down for a fortnight catches up instead of skipping
  the gap. `dim_win_expectancy` is `--exclude`d in-window: it's a full aggregate that
  can't go incremental without a rewrite, and rebuilding it every tick while only
  re-grading the newest games is the genuinely wrong combination (today's pitches scored
  against a dim yesterday's pitches never saw). Nightly full-refreshes both together.
  Verified live 2026-09-12: deleting two games' rows from both tables and running the
  incremental path restored them to a byte-identical row hash, not just the same count.
- **ODS rebuilds incrementally in-window and fully overnight.** `ods.build_all()` with
  no argument does what it always did — `CREATE OR REPLACE` every table from the whole
  bronze glob. `build_all(game_pks=[...])` reads only those games' partition files and
  does a transactional `DELETE`+`INSERT` for them instead. `in_window_job` passes sync's
  landed `game_pks`; `reconciliation_job` passes nothing and rebuilds in full, which is
  the incremental path's daily reset. Measured on burrow 2026-09-12 against the real
  4,668-game bronze: `build_all()` 243.5s, `build_all(game_pks=[15])` 1.7s, identical row
  counts; per-table equivalence checked with a two-way `EXCEPT ALL` antijoin, zero diff.
  This is only safe because both incremental sources pin their schema with `columns=`
  (`{'team_home': 'JSON', ...}` / `{'gameData': 'JSON', 'liveData': 'JSON'}`) — nothing is
  inferred from the files, so a 15-partition read can't produce a different shape than a
  4,668-partition one. **A builder that drops its `columns=` override must not stay
  incremental.** `statsapi_schedule_game` is always full: it partitions by date, not
  `game_pk`, and costs 0.8s anyway.
- **dbt sets its own DuckDB memory limit now** (`dbt/profiles.yml` `settings:`), which it
  never did before — it was inheriting DuckDB's default of 80% of whatever it detects.
  Measured 2026-09-12: 4.7 GiB inside the 6G container (DuckDB does see the cgroup, so
  this was over CLAUDE.md's 4GB but not unbounded), and **12.4 GiB when dbt runs from the
  bare-host `.venv`** — no container, no cap, on a 15 GB box shared with other services.
  The host case is the one that mattered.

## Win expectancy

Done 2026-09-08. `dim_win_expectancy` is an empirical win-probability lookup keyed on
pre-pitch state (half-inning, inning capped at 9, outs, base state, score differential
capped at ±5, ball-strike count) — one row per state, `batting_team_win_probability` is
the fraction of historical instances of that exact state where the batting team went on
to win, `sample_size` the count behind it. `fct_called_pitch.we_impact_batting` looks up
that table twice per taken pitch — once at the count the actual call produced, once at
the count the correct call would have produced — and the difference is the WE swing
caused by the miscall, from the batting team's perspective.

Needed a new score source that didn't exist before: `ods.statsapi_feed_play_result` /
`stg_play_result` (StatsAPI `/feed/live` play results, lagged one play to get the score
*entering* a plate appearance, not leaving it).

**Known limitations, not yet addressed:**
- `is_pa_ending_miscall` flags any miscall where the actual or correct call would have
  been ball four or strike three — `we_impact_batting` is null for those, since a
  walk/strikeout changes the base-out state, not just the count, and this table has no
  way to represent that. Fixing this needs a full base-out state transition model.
- v1's win probabilities are a raw per-cell average, not smoothed. Verified against the
  full 2025+2026 backfill: 34,338 populated cells, 29,752 of them under the 30-sample
  usability threshold (`assert_dim_win_expectancy_min_sample_size`, warn-level, fires
  routinely by design). More backfilled seasons or a shrinkage/logistic-regression
  estimate would fix this; neither attempted yet.
- For an ABS-overturned pitch, `we_impact_batting` nets to ~0 by construction (the
  recorded call is already corrected, so actual and counterfactual state converge) - this
  is deliberate (the review already neutralized the human error's effect on the game), not
  a gap, but easy to misread as one.

## Matchup scorecard

Built 2026-09-13, phases 0–2 of `docs/matchup-scorecard.md`. Projected plate-appearance
outcome distributions (K / BB / GB / AIR / HIT / HR / HBP) for a batter against a pitcher,
by convolving the batter's swing surface against the pitcher's arsenal and walking the
count forward as a twelve-state DAG. **2026 only** — the model's central object is a
location-keyed surface and fact #2 says the coordinate system changed at the ABS boundary,
so pooling seasons is corruption, not a partition.

Models, all in `lake`: `fct_plate_appearance` (incremental, the PA grain this warehouse
never had), `int_matchup_pitch`, `dim_matchup_cell`, `agg_league_pitch_rates`,
`agg_batter_swing_profile`, `agg_batter_contact`, `agg_pitcher_arsenal`,
`agg_pitcher_contact`, `fct_matchup_projection`, `agg_matchup_baseline`,
`agg_matchup_card`. Two further models, `agg_batter_zone_cell` and
`agg_pitcher_zone_shape`, feed the live card's zone PICTURE on a finer 13-cell grid and
are deliberately outside this chain - see "The card's five sections".
Shared cell definitions live in `dbt/macros/matchup.sql` — batter and
pitcher must partition pitches identically or the convolution silently joins mismatched
cells. Whole chain builds in ~12s at the production 4GB limit.

**Phase 0 needed no ODS retyping.** §5.3 of the plan benchmarks typing the pitch object in
ODS because `stg_pitch` cannot absorb more columns. Nothing here adds any — times-through-
order is derived from the PA sequence rather than read from Savant's unextracted
`pitcher_time_thru_order` — so that work stays unbuilt and still worth doing on its own
merits (it would take the DI full refresh from 264s to ~2s and remove the
`MLB_DUCKDB_THREADS=1` special-casing).

**17. `foul_tip` and `foul_bunt` are STRIKES, not fouls.** On two strikes both end the
plate appearance as a strikeout 100% of the time (2,656/2,656 and 17/17 in 2026, verified
directly). A foul tip is a pitch the catcher caught. Only a plain `foul` gets the
two-strike self-loop. The prototype in `scripts/prototypes/` classed both as fouls, which
understates strikeout rate; `matchup_swinging_strike()` has the verified list.

**18. Dense-over-the-grid is necessary but sum-to-one is not sufficient to prove it.** The
plan (§5.6) already records that components built from observed rows alone stop summing to
one. A second form of this bit during the build and the sum-to-one test could not see it:
a league state with no observations dropped a cell out of `agg_pitcher_arsenal` through an
inner join, leaving 8 of 9 cells, and the model's explicit renormalisation then
redistributed the missing cell's mass so the published mix still summed to 1.0.
`assert_matchup_components_are_dense` is the test that catches it — keep both.

**19. DuckDB resolves lateral column aliases, so an input column and an output aggregate
sharing a name is a self-reference.** `cell_rates.p_foul` alongside `sum(...) as p_foul`
compiled cleanly and produced garbage. Inputs to the projection's aggregation are prefixed
`cell_p_*` for this reason.

**20. A `select distinct` over a column that still carries a hidden dimension is a silent
fanout.** `agg_pitcher_contact` selected `p_swing_marginal` (marginal over times-through-
order, but STILL count-keyed) into a distinct meant to be one row per cell, got 12, and
fanned every downstream join twelvefold — per-pitch distributions summing to 12, a count
chain dividing by a negative number, and a 127s build that was really 12x the work. The
row counts alone looked plausible. Caught by the sum-to-one and range tests.

**Known limitations, measured, not fixed:**

- **The model is level with B2, not better than it.** Scored on held-out plate
  appearances after 2026-08-15, pooling 2025: model 1.66860 against the Log5 blend's
  1.66778 — a 0.05% gap the wrong way, and 1.51% better than league average. Every lever
  tried so far (fitting the shrinkage, pooling a season, velocity as a cell dimension)
  moved model and baseline together, which is the signature of a model reconstructing two
  season lines by a more elaborate route rather than finding an interaction on top of them.
  **Do not describe this product as beating a naive blend.**
- **The under-dispersion is fixed, and fitting it was the single largest gain.**
  `matchup_batter_shrinkage_k` is 5 and `matchup_pitcher_shrinkage_k` is 75, fitted against
  held-out log loss (`scripts/tune_matchup_shrinkage.py`), not the prototype's 150/200
  placeholders. At k=150 the league prior outvoted a player's own evidence in most cells.
  **Low-sample arms are still compressed**, which matters for a live per-at-bat push: a
  ~400-pitch reliever projects near league average regardless of his real rate (measured on
  the 2026-09-15 cards: Hagenman projected 24.8% K against an actual 12.5%). Starters are
  fine; treat a thin reliever's card as a prior, not a read.
- **`fct_matchup_score` and `agg_matchup_calibration` are empty by design.** With no
  `matchup_train_through_date` set, every game is training and there is no holdout, so both
  return zero rows. Zero rows there means "no backtest configured", never "the model scored
  nothing" — a backtest is run deliberately against a copy of the warehouse.
- Batted-ball mix carries no count or times-through-order term (the TTO effect there is
  small and mostly arrives through the arsenal shifting, which is modelled).
- Pitcher stuff — velocity, movement, release — is not modelled explicitly. It reaches the
  projection only through its observed effect on `agg_pitcher_contact`'s rates.

**Operational note: the matchup models are excluded from the in-window tick**, alongside
`dim_win_expectancy` and for the same reason — they are full aggregates with no incremental
form, and rebuilding them mid-game while re-grading that game's plate appearances is the
genuinely wrong combination. `MATCHUP_FULL_AGGREGATE_MODELS` in
`orchestration/definitions.py` lists them explicitly rather than by glob, so a new lake
model cannot silently join the tick. `fct_plate_appearance` is NOT excluded: it is
incremental like `fct_called_pitch` and keeps up with live games.

**So the first deploy must run `reconciliation_job` (or a manual full `dbt run`) before the
next in-window tick's `test_lake` will pass** — `--select lake` tests every model in the
schema, including ones the tick never builds, and they do not exist on burrow yet. This is
the same latent trap `dim_win_expectancy` has always had on a fresh warehouse; it just
hasn't been hit because that model predates the exclusion.

### The card's five sections (redesigned 2026-09-18)

`render.py` builds one card as: **season form** for both men, **tonight's lines**, the
**zone picture**, the **written read**, then **how the plate appearance projects**.
Settled facts first, the model's estimate last.

The zone picture is new data, not a rearrangement. Two 2026-only lake models feed it and
neither may ever be joined into the projection chain — they partition the plate **13 ways**
(a 3x3 in-zone grid plus a four-band ring) where the projection partitions it 3 ways, and
mixing those grains is the silent-mismatch failure `dbt/macros/matchup.sql` exists to
prevent:

- `agg_batter_zone_cell` — the hitter's surface: swing rate, whiff per swing, barrel rate
  and xBA on contact per cell, each shrunk toward the league rate for that same cell.
- `agg_pitcher_zone_shape` — per (pitcher, batter side, **pitch type**, not pitch group):
  usage, mean location, break vector, velocity, command spread.

**2026 only, where the projection's components pool 2025+2026** — a deliberate difference.
The coarse IN/SH/CH partition survives the ABS coordinate shift because a three-region
split is far wider than a few inches; a 6.6-inch display cell is not. Vertical
normalisation by each batter's own `sz_bot`/`sz_top` absorbs the zone-height change,
nothing absorbs the horizontal one.

The cost is thin cells and the model is built around it: the median 2026 batter has 847
tracked pitches, ~53 swings per cell, and the four-band ring holds 57% of all pitches so
the nine in-zone cells are thinner still. Hence `matchup_zone_display_shrinkage_k` (40,
**chosen for legibility and not fitted** — there is no held-out loss to fit a picture
against, and the projection's fitted k of 5 would leave these estimates essentially raw)
and `matchup_zone_min_cell_swings` (20), below which a cell is drawn hatched as "no read"
rather than shaded with noise.

Cells are shaded by **deviation from the league's rate in the same cell**, not by absolute
rate — absolute rate paints nearly the same picture for every hitter alive, so it says
nothing about the man at the plate. Measured across 376 readable cells: median deviation
-0.5pp, p5 -7.9, p95 +10.1, and the 10pp ramp cap saturates only 8.5% of cells.

Things learned drawing it, all of which look like taste and are not:

- **Scaling must be pixels per FOOT on both axes.** x arrives in zone half-widths (0.83 ft)
  and z in zone heights (1.5923 ft, measured, sd 0.052). One pixels-per-unit scale for both
  squashes the vertical by 1.92x and renders every break arrow at the wrong angle.
- **No command ellipses**, though the data supports them. Mean command spread is 0.904
  half-widths by 0.526 zone heights, which at honest scale is a 124x140 px ellipse in a
  290x331 px box. Command is a number in the table instead.
- **The pitch lines are parabolas, foreshortened along the approach axis only**, and it
  took two wrong versions to get there. Deflection from the no-spin line grows as the
  SQUARE of flight time and `pfx_x`/`pfx_z` are exactly that deflection at the plate, so
  the path is a quadratic Bezier and needs no sampling. Version one drew the TRUE
  catcher's-view parabola: correct and useless, because release sits ~3.5 normalised units
  out against a break of about 1, so five pitches came out as five long steep
  near-parallel lines. A real pitch does look almost straight from behind the plate; the
  curve everyone pictures is a centre-field camera's. Version two compressed the run-up to
  the break's own length, which made the hook obvious and introduced a lie - the squared
  term overtakes a short approach whenever the break opposes it, so the drawn path
  reversed into a fish-hook, every time, on riding fastballs. What works is an
  anisotropic projection: split into the approach direction and its perpendicular, scale
  ONLY the approach axis down, and EXAGGERATE the perpendicular deflection. Still a
  parabola, still that pitch's own measured break, and monotonic along the flight so it
  cannot reverse. The exaggeration is needed because the sag of this curve from its own
  chord is a QUARTER of the deflection, so the median pitch drawn true bows by about 8 px
  and reads as a straight line - which is what the first three attempts all did. Measured,
  the perpendicular part of the break splits sharply by pitch type: a sweeper's is up to
  1.80 normalised units and can be the WHOLE break, while a four-seamer's is a hundredth
  of it - its ride fights the descent rather than turning the path. So a four-seamer still
  draws nearly straight, correctly, and the card says the curve is exaggerated. Release is approximated per handedness (measured 2026: RHP x0 -1.707 ft
  sd 0.666, z0 5.619; LHP +1.879, 5.651) because x0/z0 are not extracted and adding
  `stg_pitch` columns is what fact #21's neighbours warn against. **`x0` IS in the same
  frame as `plate_x`** - a right-hander's release sits on the third-base side - unlike
  `pfx_x`. Verified, not assumed.
- **Red is where he is HOT: misses less than the league. Blue is cold.** Drawn the other
  way round until the 2026-09-22 review, and that was read backwards by exactly the
  audience the card is for - every broadcast hot/cold chart paints the hitter's strength
  red, so a red "28" up and in read as "he crushes it there" when it meant he misses 28%
  of his swings there. `zoneplot._shade` and `widecard._ramp` must stay identical, and a
  test pins both. The title "His whiff % by zone · shaded vs league" carries the unit;
  the key reads "misses less than league <-> more · hits it hard" - "damage" by the dot
  was asked about. A plain-words title and a % sign on every value were both tried and
  reverted at the account owner's request.
- **The arrow palette must survive both poles of the ramp.** The tall card's note here
  said "not blue" because contact hitters washed blue; after the flip a contact hitter
  washes RED and a whiff-prone one blue, so whichever hue a pitch group takes, some box
  will match it. The white casing under every trail is what carries it, not the hue.
- **Badges need collision separation.** Several pitches genuinely share a location; drawn at
  true positions the numbered badges stack and the lower ones disappear entirely. The
  arrowheads stay put and the labels relax apart.

### The 16:9 post card

`livecards/widecard.py`, rendered by `mlb-ingest cards post <game_pk> --batter --pitcher`.
**This is now the card the live push sends** (since 2026-09-20; `MLB_CARDS_FORMAT=tall`
reverts for a night). It began as a second format beside the tall card: a timeline reader
will not scroll, and at 928x2576 the tall card is cropped to 16:9 in the feed, so a
scrolling reader sees the status bar and two names with everything else behind a tap.

Authored at 1600x900. It keeps the zone picture (large, because it is the only thing on
the card nobody else posts), both names with their club, season line and - only when there
is one - tonight's line, the pitcher's three pitches as codes with usage and velocity,
three projected figures, and a three-part outcome strip.

**Designed for the size a phone shows it: 375px wide, 23% of authored.** Measured on
2026-09-22, only the names, the hero and the two minor figures survived that; every other
style landed at 4-7px. The 2026-09-22 review changed, in consequence:

- **The written read is not on the card.** It was 28px - 6.6px on a phone. It travels as
  the post's own text (`widecard.post_text`): the notification body, and a `.txt` beside
  the PNG from `cards post`. `build_html` no longer takes commentary at all.
- **Empty "tonight" lines are dropped** - "First plate appearance tonight" on every first
  trip was prime space saying nothing. `render.NO_PA_YET`/`NO_BF_YET` name the empty
  states; the template drops the line through a zero-or-one `sc-for`, so the expander
  still has no conditional.
- **Pitches are named in words, on the picture and under the pitcher.** Each marker is a
  tag in the pitch's group colour reading "4-Seam", "Sweeper", "Sinker"
  (`widecard.PITCH_NAMES`, falling back to Statcast's own name), and the line under the
  pitcher uses the same words with usage and velocity. The first cut put Statcast's CODES
  on the balls (FF, SI, ST) and they had to be asked about - a data-entry key is not a
  language. Tags are wider than tall, so `_trails` keeps a tag-sized box clear of the cell
  values and of each other. Marker size no longer encodes usage; the percentage does.
- **The minor figures say "season 3.5%", not "his 3.5%".** "his" did not say which of his
  rates it was, and was asked about. The label is the comparison itself, the same word the
  hero's "vs season" uses; a thin hitter's card reads "league".
- **The strip is the figures' three parts** - K / in play / on base, with home run and
  HBP inside "on base" exactly as the "reaches base" figure counts them. Seven parts was a
  second taxonomy on one card and, at phone size, seven unlabelled blocks.
- **The status bar is the game, not the model**: `watch.game_situation` builds "TOR 2 –
  BAL 1 · 1 out · runner on 2nd" from the feed the watcher already polls (outs from the
  current play's count, runners from the linescore's `offense`, which names only occupied
  bases). "Trip N through the order" is the fallback when there is no feed.
- **Each name carries its club**: abbreviation on a chip in the club colour, from the
  StatsAPI team id the bundle already carries (`widecard.TEAMS`). Colours only, never a
  logo. The chip's ink is chosen by comparing both contrast ratios, not by a luminance
  cut-off - a hard-coded 0.18 was tried and was wrong, giving Baltimore orange dark text
  at 3.9:1 where white reads at 4.2:1.
- **The brand is the account handle, @MatchupCard**, printed where "Matchup Scorecard"
  was, so a screenshot keeps its credit. The default is in `config.CARDS_HANDLE`, not in
  `cards_daily.sh`'s environment, because a watcher started any other way inherits none
  of that script's exports. `MLB_CARDS_HANDLE=` (empty) restores the wordmark.
- **"Inside" and "away" follow the batter's hand.** The zone is drawn from the catcher's
  view, so inside is screen left for a right-hander and screen right for a lefty - the
  tall card always did this (`zoneplot.svg`'s `near, far`). The approved mock hard-coded
  "inside" on the left, and the port kept it, so from 2026-09-20 every left-handed
  hitter's Zone card contradicted its own written read: "whiffs up and away" beside a 28
  drawn under the word "inside". Caught building a sample post, not by any test - the
  test that pins it now renders both hands.
- **The batter stands in the picture, as a shadow on his own side** - a silhouette
  TRACED from an image, not drawn. Three drawn versions (a stroked pictogram, a filled
  bezier outline, a figure built from a joint skeleton) were each rejected as clip art or
  a mannequin; hand-placed geometry does not produce a convincing human outline. No
  free-licence batter seen from behind the plate exists to trace - FreeSVG and
  Openclipart only have front and side views, PublicDomainVectors is behind a bot check,
  Commons photos were umpires or tiny - so the source is an image-model silhouette the
  account owner generated from this prompt (2026-09-22):

  > A solid black silhouette of a professional baseball batter in his batting stance,
  > seen from directly behind home plate at the catcher's eye level, looking out toward
  > the pitcher. Right-handed hitter; back toward the camera, head turned to the pitcher;
  > feet a little wider than shoulders, knees flexed, hands at the rear shoulder, bat
  > cocked back over his head. Realistic proportions and uniform. Pure flat black on pure
  > white; no shading, ground, plate, other people or text; whole figure in frame.

  `scripts/trace_silhouette.py` turns such an image into the outline in
  `livecards/batter_silhouette.py` (flood the background from the border, keep the
  largest component, walk its boundary, simplify at 1.2px: 3,443 px -> 239 points).
  **To change the figure, replace the image and re-run the tracer; do not hand-edit.**
  **He is aligned to the strike zone, which sets his size.** The rulebook zone is measured
  on the figure itself (`batter_silhouette.MID_TORSO_Y`/`KNEE_HOLLOW_Y`, from its
  row-by-row width: shoulders ~272, top of pants 520, legs parting 655, ankles ~975), and
  `widecard._batter_placement` scales him so mid-torso IS the zone's top edge and the
  hollow of the knee IS its bottom edge - 0.672 of the source. Across, he stands as close
  to the plate as he can without entering the 3x3. At that size his far side - hands and
  the bat cocked away from the plate - crops off the frame, as a hitter does in a real
  shot from behind the plate; the account owner OK'd the crop. An earlier version sized
  him to fit the frame whole (0.375) and the zone then ran from his belt to above his
  head: wrong about the one thing the picture is of. 18% ink, one flattened path,
  mirrored for a left-hander by the same rule as inside/away. The corner labels carry
  the cell values' halo, since they sit on him.
- **The hero's delta sits under the figure.** Beside it, a hero large enough to read on a
  phone plus its delta and two minor figures needs ~1,230px of a 924px column.

- **The hero figure is ranked on the geometric mean of the raw gap and its
  standardised size**, which is `|dev|**1.5 / sd**0.5` - not on relative lift as the
  design specified, and not on either obvious replacement. Measured over all 1,347
  card-trips in the 2026-09-20 bundle, relative lift leads with home-run rate on 58.2%
  of cards and **headlines a move smaller than one percentage point on 38.5% of them**,
  because HR has a 2.61-point mean base against a 0.99-point deviation spread - so an
  ordinary sub-point wobble is a 25-40% "lift" while a large 6-point strikeout move is
  3%. Absolute deviation inverts it (HR 3.0%, losing every real home-run spike);
  standardising by each figure's own spread balances the split but still headlines a
  sub-point move on a sixth of cards and decides close calls in the third decimal. The
  geometric mean gives 12.5 / 42.8 / 44.7 with a 4.07-point median lead and 5.9% under a
  point. `widecard.deviation_scale()` has the full table; it measures the spread from the
  bundle's own cards so it tracks the projection instead of going stale, and falls back
  to pinned constants only when a bundle is too thin to estimate from.
- **The hero's headline is its own phrasing, not the tile label plus "chance tonight".**
  That construction produced "reaches base chance tonight", which the old rule hid
  because on-base led one card in nine; under the current rule it leads nearly half of
  them.
- **Thin hitters are compared with the league, not their own line.** Below
  `MIN_PA_FOR_SEASON_BASE` (100) PA the hero and minor figures compare against the
  bundle's league line and say "vs league" / "lg". The case that set it: a 19-PA hitter
  whose 9 strikeouts made a "47.4% season rate", so his card led with "23.1% down 24.3 vs
  season" - a headline made of sampling noise, and exactly the card that gets dunked on.
  Those hitters are also left out of `deviation_scale`'s spread. The written read still
  quotes his raw rate; it says too few swings for a zone read, which is honest.
- **Up to five pitches, each thrown 10%+** (2026-09-30; `widecard.drawn_arrows`). A flat
  three hid up to 40% of a deep starter's mix (Fried vs RHB showed 62%; now 84%), and
  the read - which considers every pitch - could name one the card did not show. The bar
  is the read's own `EXPECT_MIN_SHARE`, so it never can. Past three the mph drops from
  the list under the pitcher so five fit one line.
- **Every drawn pitch is in the key, and the key carries the ball's number.** Five were
  drawn and three named, and the key had no numbers at all, so two balls matched nothing
  and pitches sharing a group colour could not be told apart. `NAMED_PITCHES` now caps
  the drawing too.
- **Strip labels go inside only when they measurably fit** (`_label_fits`). A share
  threshold alone printed "round out 19." - "Ground out 19.4" needs 210px and got 176.
  The strip is IBM Plex Mono, so a label's width is exact arithmetic (0.64em a glyph with
  the tracking), no browser needed. More labels land in the legend as a result, so
  legend entries are `nowrap` and the row wraps between them, not inside them.
- **Names are fitted in the page, and the script runs twice.** "Christian
  Encarnacion-Strand" ran off the canvas at 68px. The fit measures with a Range once
  immediately and again on `document.fonts.ready`: the faces are embedded @font-face data,
  and measured before they apply, the narrower fallback face makes an overflowing name
  look as if it fits - the first version shrank nothing for exactly that reason. The
  design size is an inline style, so it is remembered in `data-base` and restored before
  each measure; clearing it instead drops both names to the inherited body size.
- **`trim=False` is mandatory.** `to_png` crops dead space off the bottom, which is right
  for a card whose height is whatever the content came to and wrong for this one: trimming
  a 16:9 card gets it cropped by the very timeline the shape exists to satisfy.
- **It renders at scale 1.50 → 2400x1350 = 13.0 MB**, just inside the screenshot cliff.
  `screenshot_scale()` derives that; do not pin it.
- **Rendered on demand, not per plate appearance.** A night has seventy-odd at-bats and
  nobody posts seventy-odd images.

Three defects the first real render caught that the scaled HTML mock had hidden — worth
knowing because a mock at 35% will hide all of them again: the SVG drew at its native
290x331 and sat like a stamp in a 580px column (the viewBox scales, so it needed an
explicit width); `justify-content: space-between` spread four blocks across 900px of slack
and left the read floating in dead centre; and widening the zone column afterwards starved
the right one, wrapping both names onto two lines and pushing the strip clean out of the
frame. Sizes there are now measured against the longest realistic name, not guessed.

**The zone drawing changed for both cards.** Reviewed as "very sterile", and the cause was
the hairline rule around every cell rather than the crispness. Blurring the field was tried
next and was worse — the cells ARE the data, and on a hitter with two extreme bands the
bleed washed the cool middle out entirely. What carries it now, none of which touches a
number: no per-cell rule and a 2px gap doing the separating, a ramp that reaches 80% rather
than 66% over a near-white ground, home plate in perspective, the pitches as trails that
fade in and end in a ball sized by usage, and an inset edge. Damage dots are in-zone only —
on a full-width band the dot lands in a far corner detached from anything it describes.

**A regression the rewrite introduced and the render caught:** dropping `_spread_badges`
put two pitches thrown to the same spot on top of each other, and Drohan's curveball
vanished underneath his slider. The balls spread again; the trail still ends at the true
location, so only the label moves.
