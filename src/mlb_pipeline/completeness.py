"""Per-game completeness guard.

docs/data-sources.md ranks this the single highest-value test: it's what
catches both the statcast_search 25k truncation (by construction, since we
never use that endpoint for bronze) and any other partial pull of a game,
by cross-checking the Savant pitch count against an independent StatsAPI
count for the same game_pk.
"""
from __future__ import annotations

from dataclasses import dataclass

from mlb_pipeline.config import TRUNCATION_ROW_COUNT
from mlb_pipeline.ingest import feed_live, savant_gf


class CompletenessError(Exception):
    pass


@dataclass(frozen=True)
class CompletenessResult:
    game_pk: int
    savant_pitch_count: int
    statsapi_pitch_count: int

    @property
    def ok(self) -> bool:
        return self.savant_pitch_count == self.statsapi_pitch_count


def check_game(game_pk: int, savant_payload: dict, feed_payload: dict) -> CompletenessResult:
    savant_count = savant_gf.pitch_count(savant_payload)
    statsapi_count = feed_live.pitch_count(feed_payload)

    if savant_count == TRUNCATION_ROW_COUNT:
        raise CompletenessError(
            f"game_pk={game_pk}: pitch count is exactly {TRUNCATION_ROW_COUNT} — "
            "this is the signature of the statcast_search 25k truncation bug "
            "(docs/data-sources.md); the /gf payload itself looks truncated."
        )

    return CompletenessResult(
        game_pk=game_pk,
        savant_pitch_count=savant_count,
        statsapi_pitch_count=statsapi_count,
    )


def assert_complete(result: CompletenessResult) -> None:
    if not result.ok:
        raise CompletenessError(
            f"game_pk={result.game_pk}: pitch count mismatch — "
            f"savant_gf={result.savant_pitch_count} statsapi_feed_live={result.statsapi_pitch_count}"
        )
