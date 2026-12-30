"""ODS layer — bronze JSON migrated into queryable DuckDB tables.

This is the raw layer as tables, not a transformation: no dropped columns,
no dedup, no typing decisions beyond what DuckDB infers from JSON. That
happens one layer up, in Data Integration (dbt staging models). ODS exists
so bronze can be `SELECT`ed from a warehouse rather than read game-by-game
with `zcat | jq`.

Nested structs (StatsAPI's `status`/`teams`/`venue`) are kept as structs
rather than recursively flattened — flattening `teams.home` and
`teams.away` together collides fields like `wins`/`losses` with no way to
tell which side they belong to. Query them with dot notation, e.g.
`teams.home.team.id`.

INCREMENTAL VS FULL
-------------------
Every builder takes `game_pks`. Pass None (the default) for a full
rebuild: read every landed partition, CREATE OR REPLACE the table. Pass a
list for an incremental one: read only those games' partition files,
DELETE their existing rows, INSERT the new ones.

This exists because the realtime Dagster tick was rebuilding the entire
warehouse from the entire bronze layer every 5 minutes. Measured on burrow
2026-09-12: 4,668 games landed, of which 15 had changed in the previous 24
hours — 0.3% of the data was new and 100% of it was being reprocessed, at
~225s per tick (savant_gf_pitch 117s, statsapi_feed_pitch 112s, the two
smaller feed tables ~30s each, all cold-cache).

Correctness rests on both incremental sources having a *pinned* schema:
`columns={'team_home': 'JSON', ...}` / `{'gameData': 'JSON', 'liveData':
'JSON'}` plus the hive-partitioned game_pk. Nothing is inferred from the
files themselves, so reading 15 partitions can't produce a different shape
than reading 4,668 — which is what would otherwise make a per-partition
read unsafe to splice into a table built from the whole glob. (That the
`columns=` overrides were already there for the OOM reasons documented on
each builder is a happy accident, not a coincidence to rely on: if a
future builder drops them, it must not be made incremental.)

The nightly reconciliation_job still does a full rebuild, so any drift the
incremental path could accumulate has a hard daily reset.
"""
from __future__ import annotations

import duckdb

from mlb_pipeline.config import (
    BRONZE_ROOT,
    DUCKDB_MEMORY_LIMIT,
    DUCKDB_THREADS,
    DUCKDB_TMP_DIR,
    WAREHOUSE_PATH,
)

SCHEMA = "ods"


def get_connection(read_only: bool = False) -> duckdb.DuckDBPyConnection:
    """Connect to the warehouse.

    read_only=True lets an ad hoc query session (mlb-ingest shell) coexist
    with itself across runs without holding the single-writer lock that
    build-ods/dbt need — but DuckDB still only allows one process to have
    the file open at all when another process holds it read-write, so a
    shell session and a build can't run at the exact same instant either
    way. Read-only just avoids the shell itself blocking a later build.
    """
    WAREHOUSE_PATH.parent.mkdir(parents=True, exist_ok=True)
    DUCKDB_TMP_DIR.mkdir(parents=True, exist_ok=True)

    con = duckdb.connect(str(WAREHOUSE_PATH), read_only=read_only)
    # CLAUDE.md host section: must sit beneath the container memory cap or
    # the kernel OOM-kills instead of DuckDB spilling to disk. dbt applies
    # the same two settings via its own profiles.yml `settings:` block —
    # it uses a separate connection and inherits nothing from here.
    con.sql(f"SET memory_limit = '{DUCKDB_MEMORY_LIMIT}'")
    con.sql(f"SET threads = {DUCKDB_THREADS}")
    con.sql(f"SET temp_directory = '{DUCKDB_TMP_DIR.as_posix()}'")
    if not read_only:
        con.sql(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}")
    return con


def _table_exists(con: duckdb.DuckDBPyConnection, table: str) -> bool:
    return (
        con.sql(
            "SELECT count(*) FROM duckdb_tables() "
            f"WHERE schema_name = '{SCHEMA}' AND table_name = '{table}'"
        ).fetchone()[0]
        > 0
    )


class _Read:
    """What to feed read_json_auto, and which game_pks it covers.

    `sql` is the literal for read_json_auto's first argument — a glob
    string for a full rebuild, a list of explicit paths for an incremental
    one. `game_pks` is None for a full rebuild, otherwise exactly the games
    whose partition files were actually found (so the DELETE never removes
    rows for a game we aren't about to re-insert).
    """

    def __init__(self, sql: str, game_pks: list[int] | None) -> None:
        self.sql = sql
        self.game_pks = game_pks


def _plan_read(
    con: duckdb.DuckDBPyConnection,
    source: str,
    table: str,
    game_pks: list[int] | None,
) -> _Read | None:
    """Decide what to read for `source`, or None if there's nothing to do.

    Falls back to a full rebuild when the target table doesn't exist yet:
    an incremental INSERT into a table that was never built would leave
    every game outside `game_pks` silently missing.

    Returns None (a no-op) when no partition file exists to read. For an
    incremental tick that's a normal, expected state, not an error: Savant
    /gf and StatsAPI feed/live are two separate fetches, so a tick can
    land games for one source and none for the other.
    """
    source_dir = BRONZE_ROOT / source

    if game_pks is not None and not _table_exists(con, table):
        game_pks = None

    if game_pks is None:
        if not source_dir.exists() or not any(source_dir.glob("game_pk=*/data.json.gz")):
            return None
        glob = (source_dir / "game_pk=*" / "data.json.gz").as_posix()
        return _Read(f"'{glob}'", None)

    # int() rather than trusting the caller: these values are interpolated
    # straight into SQL and into a filesystem path.
    wanted = sorted({int(pk) for pk in game_pks})
    found = [
        (pk, source_dir / f"game_pk={pk}" / "data.json.gz") for pk in wanted
    ]
    present = [(pk, path) for pk, path in found if path.exists()]
    if not present:
        return None

    paths = ", ".join(f"'{path.as_posix()}'" for _, path in present)
    return _Read(f"[{paths}]", [pk for pk, _ in present])


def _materialize(
    con: duckdb.DuckDBPyConnection, table: str, read: _Read, select_sql: str
) -> int:
    """CREATE OR REPLACE (full) or DELETE + INSERT (incremental), then count.

    INSERT ... BY NAME rather than positionally: the incremental SELECT and
    the SELECT that originally created the table are the same string, but
    binding by name means a future edit that reorders columns can't
    silently shift data into the wrong ones.
    """
    if read.game_pks is None:
        con.sql(f"CREATE OR REPLACE TABLE {SCHEMA}.{table} AS {select_sql}")
    else:
        pks = ", ".join(str(pk) for pk in read.game_pks)
        # One transaction, because the window between these two statements
        # is a window where those games have no rows at all. burrow kills
        # these containers mid-run for real - a deploy's docker-compose
        # down does it by design, and
        # an orphaned STARTED run has happened - so landing in that window
        # is a question of when, not whether. Rolled back, the tick just
        # fails and retries; half-applied, those games read as having zero
        # pitches until the nightly full rebuild, which is a silent wrong
        # answer rather than a loud failure.
        con.begin()
        try:
            # A column added to a builder must not break the in-game path
            # before the nightly full rebuild recreates the table with it:
            # INSERT BY NAME rejects a source column the table lacks. Add it
            # (null for games not rebuilt yet) and carry on.
            have = {r[0] for r in con.sql(f"DESCRIBE {SCHEMA}.{table}").fetchall()}
            for name, kind, *_ in con.sql(f"DESCRIBE {select_sql}").fetchall():
                if name not in have:
                    con.sql(f'ALTER TABLE {SCHEMA}.{table} ADD COLUMN "{name}" {kind}')
            con.sql(f"DELETE FROM {SCHEMA}.{table} WHERE game_pk IN ({pks})")
            con.sql(f"INSERT INTO {SCHEMA}.{table} BY NAME {select_sql}")
        except Exception:
            con.rollback()
            raise
        con.commit()

    return _row_count(con, table)


def _row_count(con: duckdb.DuckDBPyConnection, table: str) -> int:
    if not _table_exists(con, table):
        return 0
    return con.sql(f"SELECT count(*) FROM {SCHEMA}.{table}").fetchone()[0]


def build_savant_gf_pitch(
    con: duckdb.DuckDBPyConnection, game_pks: list[int] | None = None
) -> int:
    """One row per pitch from Savant /gf, team_home + team_away combined.

    game_pk + a JSON blob per pitch, not a flattened struct. Every field
    a pitch carries lives under boxscore.teams.{home,away}.players in the
    SAME file too - a map keyed by dynamic per-game player-ID strings
    (verified: 'ID665152' etc, ~26 keys/team). Auto-inferring the whole
    file's struct (even via union_by_name, even when the query only
    selects team_home/team_away) pulls that map's schema in regardless of
    what's projected, and crashed for real at full 2025+2026 backfill
    scale: 5GB+ RSS and climbing before the container's own heartbeat
    check killed it. Forcing team_home/team_away to stay opaque JSON via
    an explicit `columns=` sidesteps inferring boxscore.* at all -
    verified this way against the full ~2500-game backfill: 739,411
    pitches in 28.7s under the real 4GB limit, no crash.

    Per ods.py's own design note above: no typing decisions here, that's
    stg_pitch's job now, extracting fields from `pitch` via
    json_extract/json_extract_string instead of native struct dot-access.
    """
    read = _plan_read(con, "savant_gf", "savant_gf_pitch", game_pks)
    if read is None:
        return _row_count(con, "savant_gf_pitch")

    select_sql = f"""
        SELECT
            game_pk,
            unnest(list_concat(cast(team_home as JSON[]), cast(team_away as JSON[]))) AS pitch
        FROM read_json_auto({read.sql}, hive_partitioning=true,
            columns={{'team_home': 'JSON', 'team_away': 'JSON'}})
    """
    return _materialize(con, "savant_gf_pitch", read, select_sql)


def build_statsapi_schedule_game(con: duckdb.DuckDBPyConnection) -> int:
    """One row per scheduled game. Nested status/teams/venue kept as structs.

    Always a full rebuild, no `game_pks` parameter: this source partitions
    by *date range*, not by game_pk, so there's no per-game file to splice
    in — and it's cheap enough not to matter (0.8s against the full 4,668-
    game bronze on burrow, versus 117s for savant_gf_pitch).
    """
    source_dir = BRONZE_ROOT / "statsapi_schedule"
    if not source_dir.exists() or not any(source_dir.glob("date=*/data.json.gz")):
        return _row_count(con, "statsapi_schedule_game")

    glob = (source_dir / "date=*" / "data.json.gz").as_posix()
    con.sql(f"""
        CREATE OR REPLACE TABLE {SCHEMA}.statsapi_schedule_game AS
        SELECT DISTINCT g.*
        FROM read_json_auto('{glob}', union_by_name=true) AS src,
        UNNEST(src.dates) AS t(d),
        UNNEST(d.games) AS u(g)
    """)
    return _row_count(con, "statsapi_schedule_game")


def _feed_source(read: _Read) -> str:
    return f"""read_json_auto({read.sql}, hive_partitioning=true,
            union_by_name=true, columns={{'gameData': 'JSON', 'liveData': 'JSON'}})"""


def build_statsapi_feed_pitch(
    con: duckdb.DuckDBPyConnection, game_pks: list[int] | None = None
) -> int:
    """One row per playEvent flagged isPitch, across all landed feed/live games.

    gameData is forced to stay an opaque JSON blob rather than
    auto-inferred, and liveData is pulled out via JSON path functions
    instead of native struct access. Reason: gameData.players is a map
    keyed by dynamic per-game player-ID strings, and read_json_auto's
    union_by_name has to unify that into one struct with a field for
    every distinct player ID ever seen across every file in the glob -
    even though this query never touches gameData at all. That blew up to
    an out-of-memory error (3.7GB) after landing just 3 games locally.
    Verified the JSON-path version gives identical counts under a 300MB
    cap with the same 3 games.
    """
    read = _plan_read(con, "statsapi_feed", "statsapi_feed_pitch", game_pks)
    if read is None:
        return _row_count(con, "statsapi_feed_pitch")

    select_sql = f"""
        WITH plays AS (
            SELECT game_pk, unnest(cast(json_extract(liveData, '$.plays.allPlays') as JSON[])) AS play
            FROM {_feed_source(read)}
        ),
        events AS (
            SELECT
                game_pk,
                json_extract(play, '$.about') AS play_about,
                json_extract(play, '$.matchup') AS matchup,
                unnest(cast(json_extract(play, '$.playEvents') as JSON[])) AS event
            FROM plays
        )
        SELECT * FROM events WHERE json_extract(event, '$.isPitch')::BOOLEAN
    """
    return _materialize(con, "statsapi_feed_pitch", read, select_sql)


def build_statsapi_feed_official(
    con: duckdb.DuckDBPyConnection, game_pks: list[int] | None = None
) -> int:
    """One row per umpire assignment (all 4 positions), across all landed feed/live games.

    Source is liveData.boxscore.officials - id/fullName/officialType only,
    verified consistent across all 4 landed games. No crew-chief flag or
    tenure/experience data in this endpoint; that would need a separate
    source not yet identified in data-sources.md.

    Same gameData-must-stay-JSON fix as build_statsapi_feed_pitch above -
    officials itself is small and fixed-shape, but the file it lives in
    isn't, and read_json_auto infers the whole file regardless of what's
    selected.
    """
    read = _plan_read(con, "statsapi_feed", "statsapi_feed_official", game_pks)
    if read is None:
        return _row_count(con, "statsapi_feed_official")

    select_sql = f"""
        WITH officials AS (
            SELECT game_pk, unnest(cast(json_extract(liveData, '$.boxscore.officials') as JSON[])) AS o
            FROM {_feed_source(read)}
        )
        SELECT
            game_pk,
            json_extract(o, '$.official.id')::BIGINT AS official_id,
            json_extract_string(o, '$.official.fullName') AS official_name,
            json_extract_string(o, '$.officialType') AS official_type
        FROM officials
    """
    return _materialize(con, "statsapi_feed_official", read, select_sql)


def build_statsapi_feed_play_result(
    con: duckdb.DuckDBPyConnection, game_pks: list[int] | None = None
) -> int:
    """One row per plate appearance (`liveData.plays.allPlays`), not per pitch.

    Needed for win expectancy: `result.homeScore`/`awayScore` is the score
    *after* the play resolves, so the score a pitch is thrown into is the
    previous play's row here, not this one - stg_play_result does that
    lag(). `about.atBatIndex` is 0-indexed and, verified against
    game_pk 777655 (72 plate appearances in both sources), lines up with
    Savant's 1-indexed `ab_number` as `atBatIndex + 1`.

    Same gameData-must-stay-JSON fix as build_statsapi_feed_pitch above.
    """
    read = _plan_read(con, "statsapi_feed", "statsapi_feed_play_result", game_pks)
    if read is None:
        return _row_count(con, "statsapi_feed_play_result")

    select_sql = f"""
        WITH plays AS (
            SELECT game_pk, unnest(cast(json_extract(liveData, '$.plays.allPlays') as JSON[])) AS play
            FROM {_feed_source(read)}
        )
        SELECT
            game_pk,
            json_extract(play, '$.about.atBatIndex')::BIGINT + 1  AS at_bat_number,
            json_extract_string(play, '$.about.halfInning')       AS half_inning,
            json_extract(play, '$.about.inning')::BIGINT          AS inning,
            json_extract(play, '$.about.isComplete')::BOOLEAN     AS is_complete,
            json_extract(play, '$.result.awayScore')::BIGINT      AS away_score,
            json_extract(play, '$.result.homeScore')::BIGINT      AS home_score,
            json_extract_string(play, '$.result.event')           AS event,
            -- Outs AFTER the play. Savant's /gf `outs` cannot stand in for
            -- it: a plate appearance that starts with none out and ends in
            -- an out shows 1 there (2026-10-03), so stg_play_result lags
            -- this instead for the outs a batter walks up with.
            json_extract(play, '$.count.outs')::BIGINT            AS outs,
            -- Runners AFTER the play, for the same reason: Savant's
            -- runnerOn1B..3B on a plate appearance's first pitch miss a
            -- runner who just reached about half the time (254 of 475
            -- singles, 2026-10-03).
            json_extract(play, '$.matchup.postOnFirst.id') IS NOT NULL  AS post_on_1b,
            json_extract(play, '$.matchup.postOnSecond.id') IS NOT NULL AS post_on_2b,
            json_extract(play, '$.matchup.postOnThird.id') IS NOT NULL  AS post_on_3b
        FROM plays
    """
    return _materialize(con, "statsapi_feed_play_result", read, select_sql)


# The columns stg_bat_tracking reads. Only used to create an EMPTY table
# before any bat bronze has landed, so dbt's source exists on a fresh
# warehouse; once a file exists the table carries every CSV column.
SAVANT_BAT_COLUMNS = (
    "game_pk", "game_date", "game_type", "at_bat_number", "pitch_number",
    "batter", "pitcher", "stand", "p_throws", "pitch_type", "description",
    "plate_x", "plate_z", "bat_speed", "swing_length", "attack_angle",
    "attack_direction", "swing_path_tilt",
    "intercept_ball_minus_batter_pos_x_inches",
    "intercept_ball_minus_batter_pos_y_inches",
)


def build_savant_bat_pitch(con: duckdb.DuckDBPyConnection) -> int:
    """One row per pitch from Savant's per-game search CSV, every column text.

    The bat-tracking source (ingest/savant_bat.py). `all_varchar` is this
    table's version of the JSON builders' pinned `columns=`: nothing is
    inferred from the files, so no typing decision happens before staging
    and a type guess cannot differ between two reads. `union_by_name`
    because Savant adds CSV columns over time.

    Always a full rebuild, like the schedule table: this bronze is only
    written by the nightly reconciliation and the bat backfill, never by
    the in-window tick, so there is nothing for an incremental path to do.
    The CSV carries its own game_pk column, so hive partitioning is switched
    OFF explicitly: DuckDB turns it on by itself for `game_pk=` paths, and
    the partition's BIGINT game_pk then silently replaces the CSV's text one
    (caught by test_build_savant_bat_pitch_reads_every_column_as_text).
    """
    source_dir = BRONZE_ROOT / "savant_bat"
    if not source_dir.exists() or not any(source_dir.glob("game_pk=*/data.csv.gz")):
        if not _table_exists(con, "savant_bat_pitch"):
            cols = ", ".join(f'"{c}" VARCHAR' for c in SAVANT_BAT_COLUMNS)
            con.sql(f"CREATE TABLE {SCHEMA}.savant_bat_pitch ({cols})")
        return _row_count(con, "savant_bat_pitch")

    glob = (source_dir / "game_pk=*" / "data.csv.gz").as_posix()
    con.sql(f"""
        CREATE OR REPLACE TABLE {SCHEMA}.savant_bat_pitch AS
        SELECT * FROM read_csv('{glob}', header=true, all_varchar=true,
                               union_by_name=true, hive_partitioning=false)
    """)
    return _row_count(con, "savant_bat_pitch")


def build_all(game_pks: list[int] | None = None) -> dict[str, int]:
    """Rebuild the ODS tables; see the module docstring for incremental vs full.

    Counts are whole-table row counts either way, not the number of rows
    this call touched — they're a "where is the warehouse now" readout for
    the Dagster/CLI log, and a per-call delta would be a different and much
    less useful number on an incremental tick.
    """
    con = get_connection()
    try:
        return {
            "ods.savant_gf_pitch": build_savant_gf_pitch(con, game_pks),
            "ods.statsapi_schedule_game": build_statsapi_schedule_game(con),
            "ods.statsapi_feed_pitch": build_statsapi_feed_pitch(con, game_pks),
            "ods.statsapi_feed_official": build_statsapi_feed_official(con, game_pks),
            "ods.statsapi_feed_play_result": build_statsapi_feed_play_result(con, game_pks),
            # Full rebuilds only; an incremental tick never lands bat bronze.
            # Still created (empty) on a tick if missing, so dbt's source
            # exists on a fresh warehouse.
            "ods.savant_bat_pitch": (
                build_savant_bat_pitch(con)
                if game_pks is None or not _table_exists(con, "savant_bat_pitch")
                else _row_count(con, "savant_bat_pitch")
            ),
        }
    finally:
        con.close()
