import pytest
from click.testing import CliRunner

from mlb_pipeline import bronze
from mlb_pipeline.cli import cli
from mlb_pipeline.ingest import feed_live, savant_gf, schedule


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


def _schedule_game(game_pk, game_type, official_date="2025-06-01"):
    return {
        "gamePk": game_pk,
        "gameType": game_type,
        "officialDate": official_date,
        "gameDate": f"{official_date}T23:05:00Z",
        "status": {"detailedState": "Final", "abstractGameState": "Final"},
        "teams": {
            "home": {"team": {"id": 110}},
            "away": {"team": {"id": 147}},
        },
    }


def _savant_payload(pitch_count, game_pk):
    pitches = [
        {"type": "pitch", "pitch_number": i + 1, "game_pk": str(game_pk)}
        for i in range(pitch_count)
    ]
    half = len(pitches) // 2
    return {"team_home": pitches[:half], "team_away": pitches[half:]}


def _feed_payload(pitch_count):
    events = [{"isPitch": True} for _ in range(pitch_count)]
    return {"liveData": {"plays": {"allPlays": [{"playEvents": events}]}}}


@pytest.fixture
def stubbed(tmp_path, monkeypatch):
    bronze_root = tmp_path / "bronze"
    monkeypatch.setattr(bronze, "BRONZE_ROOT", bronze_root)

    schedule_payload = {"dates": [{"games": []}]}
    call_log = []

    def fake_schedule_get(url, params=None, **kwargs):
        call_log.append(("schedule", params))
        return FakeResponse(schedule_payload)

    monkeypatch.setattr(schedule, "get", fake_schedule_get)

    def fake_savant_get(url, params=None, **kwargs):
        game_pk = params["game_pk"]
        call_log.append(("savant", game_pk))
        return FakeResponse(_savant_payload(10, game_pk))

    def fake_feed_get(url, **kwargs):
        game_pk = int(url.rsplit("/game/", 1)[1].split("/")[0])
        call_log.append(("feed", game_pk))
        return FakeResponse(_feed_payload(10))

    monkeypatch.setattr(savant_gf, "get", fake_savant_get)
    monkeypatch.setattr(feed_live, "get", fake_feed_get)

    def set_games(games: list[dict]):
        schedule_payload["dates"] = [{"games": games}]

    return set_games, call_log


def test_backfill_omits_teamid_param_with_all_teams(stubbed):
    set_games, call_log = stubbed
    set_games([_schedule_game(1, "R")])

    result = CliRunner().invoke(
        cli, ["backfill", "--start", "2025-06-01", "--end", "2025-06-01", "--all-teams"]
    )

    assert result.exit_code == 0, result.output
    schedule_calls = [c for c in call_log if c[0] == "schedule"]
    assert len(schedule_calls) == 1
    assert "teamId" not in schedule_calls[0][1]


def test_backfill_skips_spring_and_exhibition_by_default(stubbed):
    set_games, call_log = stubbed
    set_games([_schedule_game(1, "R"), _schedule_game(2, "S"), _schedule_game(3, "E")])

    result = CliRunner().invoke(
        cli, ["backfill", "--start", "2025-06-01", "--end", "2025-06-01", "--all-teams"]
    )

    assert result.exit_code == 0, result.output
    fetched_game_pks = {pk for kind, pk in call_log if kind == "savant"}
    assert fetched_game_pks == {1}


def test_backfill_skip_existing_avoids_refetch(stubbed):
    set_games, call_log = stubbed
    set_games([_schedule_game(1, "R")])

    r1 = CliRunner().invoke(
        cli, ["backfill", "--start", "2025-06-01", "--end", "2025-06-01", "--all-teams"]
    )
    assert r1.exit_code == 0, r1.output
    assert len([c for c in call_log if c[0] == "savant"]) == 1

    r2 = CliRunner().invoke(
        cli, ["backfill", "--start", "2025-06-01", "--end", "2025-06-01", "--all-teams"]
    )
    assert r2.exit_code == 0, r2.output
    # No new savant call on the second run - skip-existing kicked in.
    assert len([c for c in call_log if c[0] == "savant"]) == 1
    assert "already present, skipped" in r2.output


def test_backfill_skip_existing_requires_both_bronze_artifacts(stubbed, tmp_path):
    # Regression test: found live 2026-09-07 when a SIGKILL mid-backfill
    # left an empty statsapi_feed directory for one game_pk while its
    # savant_gf file had already landed successfully. skip_existing must
    # not treat that game as done - it needs both artifacts present.
    set_games, call_log = stubbed
    set_games([_schedule_game(1, "R")])

    from mlb_pipeline import bronze as bronze_module

    bronze_root = bronze_module.BRONZE_ROOT
    (bronze_root / "savant_gf" / "game_pk=1").mkdir(parents=True)
    (bronze_root / "savant_gf" / "game_pk=1" / "data.json.gz").write_bytes(b"")
    (bronze_root / "statsapi_feed" / "game_pk=1").mkdir(parents=True)
    # statsapi_feed directory exists but the file inside it doesn't -
    # exactly the state a killed mid-write process left behind.

    result = CliRunner().invoke(
        cli, ["backfill", "--start", "2025-06-01", "--end", "2025-06-01", "--all-teams"]
    )

    assert result.exit_code == 0, result.output
    assert len([c for c in call_log if c[0] == "savant"]) == 1
    assert len([c for c in call_log if c[0] == "feed"]) == 1
    assert "0 already present, skipped" in result.output
