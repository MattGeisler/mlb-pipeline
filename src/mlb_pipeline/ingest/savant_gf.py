"""Savant `/gf?game_pk=` — the preferred per-game pitch bronze source.

docs/data-sources.md ยง1b: naturally partitioned by game_pk, sidesteps the
statcast_search 25k truncation entirely, gives a stable play_id for merge
keys. Land the raw JSON unmodified; parsing happens in staging so a schema
change in this undocumented endpoint never breaks ingest.
"""
from __future__ import annotations

from mlb_pipeline.bronze import partition_dir, write_json_gz
from mlb_pipeline.config import SAVANT_GF_URL
from mlb_pipeline.http import get


def fetch_game(game_pk: int) -> dict:
    """Fetch and land the raw /gf payload for one game_pk."""
    response = get(SAVANT_GF_URL, params={"game_pk": game_pk})
    payload = response.json()

    directory = partition_dir("savant_gf", game_pk=str(game_pk))
    write_json_gz(directory, payload)
    return payload


def pitch_count(payload: dict) -> int:
    """Total *physical* pitches in a /gf payload (team_home + team_away).

    Pitch-timer violations (call codes "VP" automatic ball, "AC" automatic
    strike) are landed as pseudo-pitch entries with no pitch_number and no
    location data — no ball was actually thrown. StatsAPI's feed/live
    correctly excludes these from isPitch, so they must be excluded here
    too or every game with a clock violation trips the completeness guard.
    Verified against game_pk 777655 (VP) and 777645 (AC), both 2025-06.
    """
    entries = payload.get("team_home", []) + payload.get("team_away", [])
    return sum(1 for p in entries if p.get("pitch_number") is not None)
