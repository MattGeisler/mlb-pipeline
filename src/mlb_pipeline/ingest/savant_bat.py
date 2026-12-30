"""Savant statcast_search CSV, per game_pk - the bat-tracking bronze source.

Why a second Savant source: /gf carries `batSpeed` and nothing else about
the swing, while the search CSV carries the whole set - bat_speed,
swing_length, attack_angle, attack_direction, swing_path_tilt and the
contact point relative to the batter
(intercept_ball_minus_batter_pos_{x,y}_inches). StatsAPI feed/live has
none of them. Verified on game_pk 849848 (2026-09-30): 293 CSV rows, 149
with bat tracking; feed/live 0.

Safe from the 25,000-row truncation (CLAUDE.md fact #1) only because it
is fetched one game at a time - a game is ~300 rows. Never widen this to a
date range.

The CSV is landed byte-for-byte (gzipped). ods.build_savant_bat_pitch
reads it with every column as text, so no typing decision happens before
staging.
"""
from __future__ import annotations

import csv
import io

from mlb_pipeline.bronze import partition_dir, write_bytes_gz
from mlb_pipeline.config import SAVANT_SEARCH_CSV_URL
from mlb_pipeline.http import get

SOURCE = "savant_bat"
FILENAME = "data.csv.gz"


def fetch_game(game_pk: int) -> int:
    """Fetch and land one game's search CSV. Returns its data-row count.

    A game Savant has not processed yet returns a header with no rows (or
    an empty body). Nothing is landed then: a header-only file would read
    as "this game has no swings" instead of "not here yet", and the next
    reconciliation picks the game up again.
    """
    response = get(
        SAVANT_SEARCH_CSV_URL,
        params={"all": "true", "type": "details", "game_pk": game_pk},
    )
    body = response.content
    rows = row_count(body)
    if rows:
        write_bytes_gz(partition_dir(SOURCE, game_pk=str(game_pk)), body, FILENAME)
    return rows


def row_count(body: bytes) -> int:
    """Data rows in a CSV body (parsed, so a quoted newline is not a row)."""
    text = body.decode("utf-8-sig", errors="replace")
    return sum(1 for row in csv.DictReader(io.StringIO(text)) if any(row.values()))
