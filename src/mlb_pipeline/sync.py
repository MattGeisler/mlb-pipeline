"""Realtime and reconciliation ingestion sync.

Two modes, one function:

- Realtime (lookback_days=1, require_final=False): every ~5 min during a
  game window, pull whatever's Live or Final in [today - 1, today + 1].
  A Live game's pitch count is naturally partial and growing - no
  completeness assertion, just land what's there so far.
- Reconciliation (lookback_days=7, require_final=True): nightly, re-pull
  the last 7 days and assert completeness strictly (CLAUDE.md fact #4 -
  Statcast restates "final" data for days after the game).

Both default to team_id=None - league-wide, every team's games, not just
the Orioles. That's a deliberate correction: the site's team/umpire
leaderboards are meant to be league-wide (see CLAUDE.md), but until this
change the *ongoing* Dagster jobs only ever ingested Orioles games -
every other team's data was frozen at whatever the one-time historical
`backfill --all-teams` run happened to cover. Pass an explicit team_id
only for an Orioles-specific manual pull.

The +1 day forward buffer exists because burrow runs in UTC (confirmed
2026-09-07) while StatsAPI's officialDate follows US game dates - an
evening ET game can still be "today" locally while already past midnight
UTC.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field

import requests

from mlb_pipeline.completeness import CompletenessError, assert_complete, check_game
from mlb_pipeline.ingest import feed_live, savant_bat, savant_gf
from mlb_pipeline.ingest.schedule import fetch_schedule


@dataclass
class SyncResult:
    """What one sync tick did.

    `game_pks_landed` is the list, not just the count: build_ods consumes
    it to rebuild only those games' ODS rows instead of re-reading the
    whole bronze layer (see ods.py's "INCREMENTAL VS FULL"). A game that
    failed its completeness check or hit a transient fetch error is
    deliberately absent — it stays Live/Final, so the next tick picks it
    up and rebuilds it then.
    """

    lookback_days: int
    require_final: bool
    games_considered: int = 0
    game_pks_landed: list[int] = field(default_factory=list)
    games_failed: list[int] = field(default_factory=list)
    games_transient_error: list[int] = field(default_factory=list)
    # Bat tracking (savant_bat) is fetched for Final games on the nightly
    # run only, and never fails or holds back a game: it is an add-on to
    # the pitch data, not part of what "landed cleanly" means.
    bat_games_landed: int = 0
    bat_games_missing: list[int] = field(default_factory=list)

    @property
    def games_landed(self) -> int:
        return len(self.game_pks_landed)

    def __str__(self) -> str:
        return (
            f"sync(lookback_days={self.lookback_days}, require_final={self.require_final}): "
            f"{self.games_landed}/{self.games_considered} landed cleanly"
            + (f", failed={self.games_failed}" if self.games_failed else "")
            + (
                f", transient_errors={self.games_transient_error}"
                if self.games_transient_error
                else ""
            )
            + (
                f", bat tracking {self.bat_games_landed} landed"
                + (f" / missing {self.bat_games_missing}" if self.bat_games_missing else "")
                if self.bat_games_landed or self.bat_games_missing
                else ""
            )
        )


def run_sync(
    lookback_days: int,
    require_final: bool,
    team_id: int | None = None,
    today: dt.date | None = None,
    bat_tracking: bool = False,
) -> SyncResult:
    today = today or dt.date.today()
    start = today - dt.timedelta(days=lookback_days)
    end = today + dt.timedelta(days=1)

    games = fetch_schedule(team_id, start.isoformat(), end.isoformat())
    targets = [g for g in games if g.is_live_or_final]

    result = SyncResult(lookback_days=lookback_days, require_final=require_final)
    result.games_considered = len(targets)

    for g in targets:
        try:
            savant_payload = savant_gf.fetch_game(g.game_pk)
            feed_payload = feed_live.fetch_game_feed(g.game_pk)

            if require_final and g.is_final:
                completeness = check_game(g.game_pk, savant_payload, feed_payload)
                assert_complete(completeness)
            # A Live game (or require_final=False) lands data without the
            # strict assertion - the pitch count is expected to be partial.

            result.game_pks_landed.append(g.game_pk)
        except CompletenessError:
            result.games_failed.append(g.game_pk)
            continue
        except requests.exceptions.RequestException:
            # A single game_pk's fetch failing (e.g. Savant /gf hanging
            # mid-transfer, verified live - http.get already retries this
            # a few times before giving up) shouldn't abort the whole sync
            # tick and, with it, every other game's ODS/DI/Lake rebuild.
            # This game is still Live/Final, so it stays in scope and gets
            # picked up again on the next tick.
            result.games_transient_error.append(g.game_pk)
            continue

        if bat_tracking and g.is_final:
            # One extra request per Final game, nightly only. The search CSV
            # is a heavier endpoint than /gf, and its timing relative to the
            # pitch is not yet measured, so the 2-minute tick stays off it.
            try:
                if savant_bat.fetch_game(g.game_pk):
                    result.bat_games_landed += 1
                else:
                    result.bat_games_missing.append(g.game_pk)
            except requests.exceptions.RequestException:
                result.bat_games_missing.append(g.game_pk)

    return result


# How long before first pitch to start polling (catches pre-game warmup
# lineup/status changes) and how long after first pitch to keep polling a
# game that's gone Final (covers a Live->Final transition landing between
# checks, without needing StatsAPI's actual end time - not exposed by the
# schedule endpoint). 5 hours comfortably covers a normal 9-inning game plus
# extras or a rain delay; anything longer is caught by the next day's
# reconciliation_job regardless.
PRE_GAME_BUFFER = dt.timedelta(minutes=15)
POST_GAME_BUFFER = dt.timedelta(hours=5)


def should_run_in_window(
    team_id: int | None = None, now: dt.datetime | None = None
) -> bool:
    """True if there's a game worth polling frequently for right now.

    Drives the in_window_job schedule's cadence: every 5 min while this is
    True, otherwise skipped - so the DuckDB write lock and CPU on burrow
    (shared with other services) don't get burned every 5
    minutes across the offseason or a genuine league-wide gap (there's
    still a real overnight stretch with no MLB game anywhere). league-wide
    scope (team_id=None) means this returns True far more of the in-season
    day than the old Orioles-only version did - most days, some team's
    game is live or within the pre/post-game buffer almost around the
    clock - which is the point: every team's games need picking up, not
    just the Orioles'.
    """
    now = now or dt.datetime.now(dt.timezone.utc)
    today = now.date()
    games = fetch_schedule(
        team_id,
        (today - dt.timedelta(days=1)).isoformat(),
        (today + dt.timedelta(days=1)).isoformat(),
    )
    for g in games:
        if g.abstract_game_state == "Live":
            return True
        if g.abstract_game_state == "Preview" and now >= g.start_time - PRE_GAME_BUFFER:
            return True
        if g.abstract_game_state == "Final" and now <= g.start_time + POST_GAME_BUFFER:
            return True
    return False
