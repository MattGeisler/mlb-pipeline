import json

from mlb_pipeline import export, ods


def test_export_all_writes_json(tmp_path, monkeypatch):
    warehouse_path = tmp_path / "warehouse.duckdb"
    monkeypatch.setattr(ods, "WAREHOUSE_PATH", warehouse_path)
    monkeypatch.setattr(ods, "DUCKDB_TMP_DIR", tmp_path / "tmp")

    con = ods.get_connection()
    con.sql("CREATE SCHEMA IF NOT EXISTS lake")
    con.sql("""
        CREATE TABLE lake.agg_team_correctness AS
        SELECT * FROM (VALUES
            (2025, 'front_plate', 110, 'Baltimore Orioles', 100, 95, 3, 2, 0.95::double)
        ) AS t(game_year, location_basis, team_fielding_id, team_name, called_pitches, correct_calls, pitches_ball_called_strike, pitches_strike_called_ball, accuracy_rate)
    """)
    con.sql("""
        CREATE TABLE lake.agg_umpire_correctness AS
        SELECT * FROM (VALUES
            (2025, 'front_plate', 123, 'Some Umpire', 1, 50, 48, 1, 1, 0.96::double)
        ) AS t(game_year, location_basis, home_plate_umpire_id, home_plate_umpire_name, games_worked, called_pitches, correct_calls, pitches_ball_called_strike, pitches_strike_called_ball, accuracy_rate)
    """)
    con.sql("""
        CREATE TABLE lake.agg_umpire_game_correctness AS
        SELECT * FROM (VALUES
            (776001, DATE '2025-08-19', 2025, 'front_plate', 123, 'Some Umpire',
             110, 'Baltimore Orioles', 147, 'New York Yankees',
             50, 48, 1, 1, 0.96::double, 10, 0.02::double, 1, 1,
             [{'plate_x': 0.95, 'norm_z': 0.5, 'miscall_type': 'ball_called_strike', 'we_impact_batting': -0.03, 'is_abs_challenge': true, 'was_overturned': true}])
        ) AS t(game_pk, official_date, game_year, location_basis, home_plate_umpire_id, home_plate_umpire_name,
               home_team_id, home_team_name, away_team_id, away_team_name,
               called_pitches, correct_calls, pitches_ball_called_strike, pitches_strike_called_ball, accuracy_rate,
               we_graded_pitches, we_impact_batting_total, challenged_pitches, overturned_pitches, notable_misses)
    """)
    # The matchup scorecard's two publication tables. export_all has
    # queried both since the scorecard landed, so a fixture without them
    # fails on a missing catalog entry rather than on anything it means to
    # assert.
    con.sql("""
        CREATE TABLE lake.agg_matchup_card AS
        SELECT * FROM (VALUES
            (624413, 'Pete Alonso', 'R', 640455, 'Sean Manaea', 'L',
             0.275::double, 0.068::double)
        ) AS t(batter, batter_name, stand, pitcher, pitcher_name, p_throws,
               p_strikeout, p_walk)
    """)
    con.sql("""
        CREATE TABLE lake.agg_matchup_game_card AS
        SELECT * FROM (VALUES
            (823574, DATE '2026-09-15', 110, 121, 624413, 'Pete Alonso',
             640455, 'Sean Manaea', 0.275::double),
            -- A game neither club is in: exercises the exporter's scoping
            -- to DEFAULT_TEAM_ID, which is the whole reason the narrowing
            -- happens on the way out rather than in the model.
            (823999, DATE '2026-09-15', 147, 111, 1, 'Someone Else',
             2, 'Some Arm', 0.200::double)
        ) AS t(game_pk, official_date, batting_team_id, fielding_team_id,
               batter, batter_name, pitcher, pitcher_name, p_strikeout)
    """)
    con.close()

    out_dir = tmp_path / "api"
    counts = export.export_all(out_dir=out_dir)

    assert counts == {
        "agg_team_correctness.json": 1,
        "agg_umpire_correctness.json": 1,
        "agg_umpire_game_correctness.json": 1,
        "agg_matchup_card.json": 1,
        "agg_matchup_game_card.json": 1,
    }

    game_card_rows = json.loads((out_dir / "agg_matchup_game_card.json").read_text())
    assert [r["game_pk"] for r in game_card_rows] == [823574]

    team_rows = json.loads((out_dir / "agg_team_correctness.json").read_text())
    assert team_rows[0]["team_name"] == "Baltimore Orioles"
    assert team_rows[0]["accuracy_rate"] == 0.95

    umpire_rows = json.loads((out_dir / "agg_umpire_correctness.json").read_text())
    assert umpire_rows[0]["home_plate_umpire_name"] == "Some Umpire"

    umpire_game_rows = json.loads((out_dir / "agg_umpire_game_correctness.json").read_text())
    assert umpire_game_rows[0]["home_plate_umpire_name"] == "Some Umpire"
    assert umpire_game_rows[0]["away_team_name"] == "New York Yankees"
    assert umpire_game_rows[0]["challenged_pitches"] == 1
    assert umpire_game_rows[0]["overturned_pitches"] == 1
    assert umpire_game_rows[0]["notable_misses"][0]["miscall_type"] == "ball_called_strike"
