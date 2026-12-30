"""StatsAPI schedule — the ingest control table.

docs/architecture.md ยง Delivery plan, phase 01: "schedule endpoint as the
control table". This tells us which game_pks exist for a date range, which
are Final, and which need re-pulling (postponed / doubleheader games get
distinct game_pks sharing a date — never key on date alone, per CLAUDE.md).
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from mlb_pipeline.bronze import partition_dir, write_json_gz
from mlb_pipeline.config import STATSAPI_BASE
from mlb_pipeline.http import get


@dataclass(frozen=True)
class ScheduledGame:
    game_pk: int
    game_type: str
    official_date: str
    status: str
    abstract_game_state: str
    home_team_id: int
    away_team_id: int
    game_date: str  # StatsAPI "gameDate" - ISO8601 UTC first-pitch time

    @property
    def is_final(self) -> bool:
        return self.status == "Final"

    @property
    def is_live_or_final(self) -> bool:
        # abstractGameState collapses StatsAPI's many detailedState strings
        # (In Progress, Manager Challenge, Delayed, Suspended, ...) into
        # just Preview / Live / Final - the reliable thing to filter on for
        # "does this game have pitches worth pulling yet".
        return self.abstract_game_state in ("Live", "Final")

    @property
    def start_time(self) -> dt.datetime:
        return dt.datetime.fromisoformat(self.game_date.replace("Z", "+00:00"))


def fetch_schedule_raw(team_id: int | None, start_date: str, end_date: str) -> dict:
    """Fetch and land the raw schedule payload for [start_date, end_date] (inclusive, YYYY-MM-DD).

    team_id=None omits the StatsAPI teamId filter entirely, returning every
    game league-wide for the range (verified: /schedule?sportId=1&startDate=...
    with no teamId returns all 15 games for a full slate day).
    """
    url = f"{STATSAPI_BASE}/v1/schedule"
    params = {
        "sportId": 1,
        "startDate": start_date,
        "endDate": end_date,
    }
    if team_id is not None:
        params["teamId"] = team_id
    response = get(url, params=params)
    payload = response.json()

    team_part = f"team{team_id}" if team_id is not None else "allteams"
    directory = partition_dir(
        "statsapi_schedule", date=f"{start_date}_{end_date}_{team_part}"
    )
    write_json_gz(directory, payload)
    return payload


def parse_games(payload: dict) -> list[ScheduledGame]:
    games: list[ScheduledGame] = []
    for date_entry in payload.get("dates", []):
        for game in date_entry.get("games", []):
            games.append(
                ScheduledGame(
                    game_pk=game["gamePk"],
                    game_type=game["gameType"],
                    official_date=game["officialDate"],
                    status=game["status"]["detailedState"],
                    abstract_game_state=game["status"]["abstractGameState"],
                    home_team_id=game["teams"]["home"]["team"]["id"],
                    away_team_id=game["teams"]["away"]["team"]["id"],
                    game_date=game["gameDate"],
                )
            )
    return games


def fetch_schedule(team_id: int | None, start_date: str, end_date: str) -> list[ScheduledGame]:
    payload = fetch_schedule_raw(team_id, start_date, end_date)
    return parse_games(payload)
