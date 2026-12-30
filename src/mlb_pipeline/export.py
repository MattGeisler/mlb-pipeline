"""Export gold tables to the static JSON the site reads at runtime.

docs/architecture.md §5.2: "Aggregate views ship as pre-computed JSON."
Appendix A.3/A.4: these land at /srv/mlb/api/*.json locally, and get
rclone'd to r2:mlb-gold/api for the live site once Cloudflare credentials
exist (still an open item). Until then, the site's dev build copies these
same files into its own public/data/ for local preview - same files,
same shape, just not yet pushed anywhere public.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import duckdb

from mlb_pipeline.config import DEFAULT_TEAM_ID, LAKE_ROOT
from mlb_pipeline.ods import get_connection

API_ROOT = Path(os.environ.get("MLB_API_ROOT", str(LAKE_ROOT.parent / "api"))).resolve()

_EXPORTS = {
    "agg_team_correctness.json": "select * from lake.agg_team_correctness order by accuracy_rate desc",
    "agg_umpire_correctness.json": "select * from lake.agg_umpire_correctness order by accuracy_rate desc",
    "agg_umpire_game_correctness.json": "select * from lake.agg_umpire_game_correctness order by official_date desc",
    # The matchup scorecard's publication table. Already scoped to the
    # published club by the model itself (roughly 2,100 rows against the
    # 95,000 league-wide projections behind them), so this is a plain
    # select rather than a filter - narrowing for publication is a
    # modelling decision and belongs in the model, not in the exporter.
    "agg_matchup_card.json": "select * from lake.agg_matchup_card order by pitcher_name, p_strikeout desc",
    # Pregame scorecards for upcoming games. Scoped to the published club
    # on the way out rather than in the model - unlike agg_matchup_card,
    # this table is deliberately league-wide so it can serve every game
    # later without a rebuild, and the narrowing is a publication choice.
    "agg_matchup_game_card.json": (
        "select * from lake.agg_matchup_game_card"
        " where batting_team_id = {team} or fielding_team_id = {team}"
        " order by official_date, game_pk, p_strikeout desc"
    ).format(team=DEFAULT_TEAM_ID),
}


def _rows_as_dicts(con: duckdb.DuckDBPyConnection, query: str) -> list[dict]:
    result = con.sql(query)
    columns = result.columns
    return [dict(zip(columns, row)) for row in result.fetchall()]


def export_all(out_dir: Path | None = None) -> dict[str, int]:
    out_dir = out_dir or API_ROOT
    out_dir.mkdir(parents=True, exist_ok=True)

    con = get_connection(read_only=True)
    counts: dict[str, int] = {}
    try:
        for filename, query in _EXPORTS.items():
            rows = _rows_as_dicts(con, query)
            path = out_dir / filename
            path.write_text(json.dumps(rows, indent=2, default=str))
            counts[filename] = len(rows)
    finally:
        con.close()
    return counts
