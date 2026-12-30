import duckdb
import pytest

from mlb_pipeline import bronze, ods


@pytest.fixture
def warehouse(tmp_path, monkeypatch):
    bronze_root = tmp_path / "bronze"
    monkeypatch.setattr(ods, "BRONZE_ROOT", bronze_root)
    monkeypatch.setattr(ods, "WAREHOUSE_PATH", tmp_path / "warehouse.duckdb")
    monkeypatch.setattr(ods, "DUCKDB_TMP_DIR", tmp_path / "tmp")
    monkeypatch.setattr(bronze, "BRONZE_ROOT", bronze_root)
    return bronze_root


def _write_savant_gf(bronze_root, game_pk: int, pitches: list[dict]) -> None:
    directory = bronze_root / "savant_gf" / f"game_pk={game_pk}"
    payload = {"team_home": pitches, "team_away": []}
    bronze.write_json_gz(directory, payload)


def _write_schedule(bronze_root, key: str, game_pks: list[int]) -> None:
    directory = bronze_root / "statsapi_schedule" / f"date={key}"
    payload = {
        "dates": [
            {
                "games": [
                    {
                        "gamePk": pk,
                        "gameType": "R",
                        "officialDate": "2025-06-01",
                        "status": {"detailedState": "Final"},
                        "teams": {
                            "home": {"team": {"id": 110}},
                            "away": {"team": {"id": 147}},
                        },
                    }
                    for pk in game_pks
                ]
            }
        ]
    }
    bronze.write_json_gz(directory, payload)


def test_build_savant_gf_pitch(warehouse):
    _write_savant_gf(
        warehouse,
        111,
        [{"type": "pitch", "pitch_number": 1, "game_pk": "111", "pitch_type": "FF"}],
    )
    _write_savant_gf(
        warehouse,
        222,
        [{"type": "pitch", "pitch_number": 1, "game_pk": "222", "pitch_type": "SL"}],
    )

    con = ods.get_connection()
    try:
        n = ods.build_savant_gf_pitch(con)
        assert n == 2

        rows = con.sql(
            "SELECT game_pk, pitch ->> '$.game_pk', pitch ->> '$.pitch_type' "
            "FROM ods.savant_gf_pitch ORDER BY game_pk"
        ).fetchall()
        assert rows == [(111, "111", "FF"), (222, "222", "SL")]
    finally:
        con.close()


def test_build_savant_gf_pitch_no_data_returns_zero(warehouse):
    con = ods.get_connection()
    try:
        assert ods.build_savant_gf_pitch(con) == 0
    finally:
        con.close()


def _write_feed(bronze_root, game_pk: int, officials: list[dict], pitch_events: list[dict] | None = None) -> None:
    directory = bronze_root / "statsapi_feed" / f"game_pk={game_pk}"
    payload = {
        "liveData": {
            "boxscore": {"officials": officials},
            "plays": {"allPlays": [{"playEvents": pitch_events or []}]},
        }
    }
    bronze.write_json_gz(directory, payload)


def test_build_statsapi_feed_official(warehouse):
    _write_feed(
        warehouse,
        111,
        [
            {"official": {"id": 503077, "fullName": "Adam Hamari"}, "officialType": "Home Plate"},
            {"official": {"id": 598411, "fullName": "Nestor Ceja"}, "officialType": "First Base"},
        ],
    )

    con = ods.get_connection()
    try:
        n = ods.build_statsapi_feed_official(con)
        assert n == 2

        rows = con.sql(
            "SELECT game_pk, official_id, official_name, official_type "
            "FROM ods.statsapi_feed_official ORDER BY official_id"
        ).fetchall()
        assert rows == [
            (111, 503077, "Adam Hamari", "Home Plate"),
            (111, 598411, "Nestor Ceja", "First Base"),
        ]
    finally:
        con.close()


def test_build_statsapi_schedule_game(warehouse):
    _write_schedule(warehouse, "2025-06-01_2025-06-01_team110", [111, 222])

    con = ods.get_connection()
    try:
        n = ods.build_statsapi_schedule_game(con)
        assert n == 2

        rows = con.sql(
            "SELECT gamePk, status.detailedState, teams.home.team.id "
            "FROM ods.statsapi_schedule_game ORDER BY gamePk"
        ).fetchall()
        assert rows == [(111, "Final", 110), (222, "Final", 110)]
    finally:
        con.close()


def test_incremental_rebuilds_only_the_named_game(warehouse):
    _write_savant_gf(warehouse, 111, [{"pitch_number": 1, "pitch_type": "FF"}])
    _write_savant_gf(warehouse, 222, [{"pitch_number": 1, "pitch_type": "SL"}])

    con = ods.get_connection()
    try:
        assert ods.build_savant_gf_pitch(con) == 2

        # Game 222 gets restated upstream (CLAUDE.md fact #4) and game 111
        # is untouched. An incremental rebuild scoped to 222 must pick up
        # the new pitch count and leave 111 exactly as it was - not drop
        # it, and not duplicate it.
        _write_savant_gf(
            warehouse,
            222,
            [{"pitch_number": 1, "pitch_type": "CH"}, {"pitch_number": 2, "pitch_type": "SL"}],
        )

        assert ods.build_savant_gf_pitch(con, game_pks=[222]) == 3

        rows = con.sql(
            "SELECT game_pk, pitch ->> '$.pitch_type' FROM ods.savant_gf_pitch "
            "ORDER BY game_pk, pitch ->> '$.pitch_number'"
        ).fetchall()
        assert rows == [(111, "FF"), (222, "CH"), (222, "SL")]
    finally:
        con.close()


def test_incremental_does_not_touch_games_outside_the_list(warehouse):
    _write_savant_gf(warehouse, 111, [{"pitch_number": 1, "pitch_type": "FF"}])

    con = ods.get_connection()
    try:
        ods.build_savant_gf_pitch(con)

        # Bronze for 111 changes but isn't named - the whole point of the
        # incremental path is that it doesn't go looking.
        _write_savant_gf(warehouse, 111, [{"pitch_number": 1, "pitch_type": "XX"}])
        _write_savant_gf(warehouse, 222, [{"pitch_number": 1, "pitch_type": "SL"}])

        ods.build_savant_gf_pitch(con, game_pks=[222])

        rows = con.sql(
            "SELECT game_pk, pitch ->> '$.pitch_type' FROM ods.savant_gf_pitch ORDER BY game_pk"
        ).fetchall()
        assert rows == [(111, "FF"), (222, "SL")]
    finally:
        con.close()


def test_incremental_falls_back_to_full_when_table_missing(warehouse):
    # First ever build, but sync only landed one of the two games present
    # in bronze. Inserting just that one would leave the other silently
    # missing until the nightly reconciliation, so this must build both.
    _write_savant_gf(warehouse, 111, [{"pitch_number": 1, "pitch_type": "FF"}])
    _write_savant_gf(warehouse, 222, [{"pitch_number": 1, "pitch_type": "SL"}])

    con = ods.get_connection()
    try:
        assert ods.build_savant_gf_pitch(con, game_pks=[222]) == 2
    finally:
        con.close()


def test_incremental_with_no_matching_bronze_is_a_no_op(warehouse):
    # savant_gf and statsapi_feed are two separate fetches, so a tick can
    # land a game for one source and not the other. The source that has
    # nothing to read must leave its table alone, not empty it.
    _write_savant_gf(warehouse, 111, [{"pitch_number": 1, "pitch_type": "FF"}])

    con = ods.get_connection()
    try:
        ods.build_savant_gf_pitch(con)
        assert ods.build_savant_gf_pitch(con, game_pks=[999]) == 1
    finally:
        con.close()


def test_incremental_feed_tables(warehouse):
    _write_feed(
        warehouse,
        111,
        [{"official": {"id": 1, "fullName": "A"}, "officialType": "Home Plate"}],
    )
    _write_feed(
        warehouse,
        222,
        [{"official": {"id": 2, "fullName": "B"}, "officialType": "Home Plate"}],
    )

    con = ods.get_connection()
    try:
        assert ods.build_statsapi_feed_official(con) == 2

        _write_feed(
            warehouse,
            222,
            [
                {"official": {"id": 3, "fullName": "C"}, "officialType": "Home Plate"},
                {"official": {"id": 4, "fullName": "D"}, "officialType": "First Base"},
            ],
        )
        assert ods.build_statsapi_feed_official(con, game_pks=[222]) == 3

        rows = con.sql(
            "SELECT game_pk, official_id FROM ods.statsapi_feed_official ORDER BY official_id"
        ).fetchall()
        assert rows == [(111, 1), (222, 3), (222, 4)]
    finally:
        con.close()


def test_build_all_incremental_leaves_schedule_full(warehouse):
    # statsapi_schedule_game partitions by date, not game_pk - it has no
    # per-game file to splice in, so it rebuilds fully on every call
    # regardless of game_pks. Cheap enough that this is fine (0.8s against
    # the full bronze on burrow).
    _write_savant_gf(warehouse, 111, [{"pitch_number": 1}])
    _write_schedule(warehouse, "2025-06-01_2025-06-01_team110", [111, 222])

    counts = ods.build_all(game_pks=[111])

    assert counts["ods.statsapi_schedule_game"] == 2
    assert counts["ods.savant_gf_pitch"] == 1


def test_incremental_failure_leaves_the_table_intact(warehouse):
    # The DELETE and the INSERT are one transaction. If the INSERT blows
    # up (or the process dies) between them, the game must still have its
    # old rows - a half-applied splice reads as "this game had no pitches",
    # which is a silent wrong answer rather than a loud failure.
    _write_savant_gf(warehouse, 111, [{"pitch_number": 1, "pitch_type": "FF"}])
    _write_savant_gf(warehouse, 222, [{"pitch_number": 1, "pitch_type": "SL"}])

    class ExplodesOnInsert:
        """Delegates to a real connection but refuses to run the INSERT."""

        def __init__(self, con):
            self._con = con

        def sql(self, query, *args, **kwargs):
            if query.lstrip().upper().startswith("INSERT"):
                raise duckdb.Error("simulated crash mid-splice")
            return self._con.sql(query, *args, **kwargs)

        def __getattr__(self, name):
            return getattr(self._con, name)

    con = ods.get_connection()
    try:
        ods.build_savant_gf_pitch(con)

        with pytest.raises(duckdb.Error):
            ods.build_savant_gf_pitch(ExplodesOnInsert(con), game_pks=[222])

        rows = con.sql(
            "SELECT game_pk, pitch ->> '$.pitch_type' FROM ods.savant_gf_pitch ORDER BY game_pk"
        ).fetchall()
        assert rows == [(111, "FF"), (222, "SL")]
    finally:
        con.close()


def _write_savant_bat(bronze_root, game_pk: int, rows: list[str]) -> None:
    header = "game_pk,game_type,at_bat_number,pitch_number,bat_speed,attack_angle"
    body = "\n".join([header] + rows) + "\n"
    bronze.write_bytes_gz(
        bronze_root / "savant_bat" / f"game_pk={game_pk}", body.encode(), "data.csv.gz"
    )


def test_build_savant_bat_pitch_reads_every_column_as_text(warehouse):
    _write_savant_bat(warehouse, 111, ["111,R,1,1,74.3,15.1", "111,R,1,2,,"])
    _write_savant_bat(warehouse, 222, ["222,R,5,3,80.0,9.9"])
    con = ods.get_connection()
    try:
        assert ods.build_savant_bat_pitch(con) == 3
        types = {r[0] for r in con.sql(
            "SELECT data_type FROM information_schema.columns "
            "WHERE table_schema='ods' AND table_name='savant_bat_pitch'").fetchall()}
        assert types == {"VARCHAR"}
        assert con.sql("SELECT bat_speed FROM ods.savant_bat_pitch "
                       "WHERE game_pk='222'").fetchone()[0] == "80.0"
    finally:
        con.close()


def test_build_savant_bat_pitch_creates_an_empty_table_without_bronze(warehouse):
    con = ods.get_connection()
    try:
        assert ods.build_savant_bat_pitch(con) == 0
        cols = [r[0] for r in con.sql("DESCRIBE ods.savant_bat_pitch").fetchall()]
        assert "attack_angle" in cols and "game_pk" in cols
    finally:
        con.close()


def test_incremental_build_all_leaves_bat_table_alone(warehouse):
    _write_savant_bat(warehouse, 111, ["111,R,1,1,74.3,15.1"])
    ods.build_all()
    # New bat bronze arrives, but an incremental tick must not reread it.
    _write_savant_bat(warehouse, 222, ["222,R,5,3,80.0,9.9"])
    assert ods.build_all(game_pks=[999])["ods.savant_bat_pitch"] == 1
    assert ods.build_all()["ods.savant_bat_pitch"] == 2
