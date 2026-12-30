"""StatsAPI `/feed/live` — used here only as an independent pitch-count
witness for the completeness guard (docs/data-sources.md highest-value test
#1). Full ingestion of this source (weather, ABS challenges, etc.) is a
later phase per docs/architecture.md delivery plan.
"""
from __future__ import annotations

from mlb_pipeline.bronze import partition_dir, write_json_gz
from mlb_pipeline.config import STATSAPI_BASE
from mlb_pipeline.http import get


def fetch_game_feed(game_pk: int) -> dict:
    url = f"{STATSAPI_BASE}/v1.1/game/{game_pk}/feed/live"
    response = get(url)
    payload = response.json()

    directory = partition_dir("statsapi_feed", game_pk=str(game_pk))
    write_json_gz(directory, payload)
    return payload


def pitch_count(payload: dict) -> int:
    """Count playEvents flagged isPitch across all plays."""
    plays = payload.get("liveData", {}).get("plays", {}).get("allPlays", [])
    return sum(
        1
        for play in plays
        for event in play.get("playEvents", [])
        if event.get("isPitch")
    )
