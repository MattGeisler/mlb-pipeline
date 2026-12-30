import datetime as dt

import pytest
import requests

from mlb_pipeline import bronze, sync
from mlb_pipeline.ingest import feed_live, savant_gf, schedule


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


def _schedule_game(
    game_pk,
    abstract_game_state,
    detailed_state,
    official_date="2026-06-01",
    game_date="2026-06-01T23:05:00Z",
):
    return {
        "gamePk": game_pk,
        "gameType": "R",
        "officialDate": official_date,
        "gameDate": game_date,
        "status": {"detailedState": detailed_state, "abstractGameState": abstract_game_state},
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
    monkeypatch.setattr(bronze, "BRONZE_ROOT", tmp_path / "bronze")

    schedule_payload = {"dates": [{"games": []}]}

    def fake_schedule_get(url, **kwargs):
        return FakeResponse(schedule_payload)

    monkeypatch.setattr(schedule, "get", fake_schedule_get)

    game_data: dict[int, tuple[int, int]] = {}  # game_pk -> (savant_count, feed_count)

    def fake_savant_get(url, params=None, **kwargs):
        game_pk = params["game_pk"]
        savant_count, _ = game_data[game_pk]
        return FakeResponse(_savant_payload(savant_count, game_pk))

    def fake_feed_get(url, **kwargs):
        game_pk = int(url.rsplit("/game/", 1)[1].split("/")[0])
        _, feed_count = game_data[game_pk]
        return FakeResponse(_feed_payload(feed_count))

    monkeypatch.setattr(savant_gf, "get", fake_savant_get)
    monkeypatch.setattr(feed_live, "get", fake_feed_get)

    def set_games(games: list[dict], counts: dict[int, tuple[int, int]]):
        schedule_payload["dates"] = [{"games": games}]
        game_data.clear()
        game_data.update(counts)

    return set_games


def test_excludes_preview_games(stubbed):
    stubbed([_schedule_game(1, "Preview", "Scheduled")], {})

    result = sync.run_sync(lookback_days=1, require_final=False, today=dt.date(2026, 6, 1))

    assert result.games_considered == 0
    assert result.games_landed == 0


def test_live_game_lands_without_strict_check(stubbed):
    stubbed(
        [_schedule_game(2, "Live", "In Progress")],
        {2: (50, 80)},  # deliberately mismatched - expected mid-game
    )

    result = sync.run_sync(lookback_days=1, require_final=False, today=dt.date(2026, 6, 1))

    assert result.games_considered == 1
    assert result.games_landed == 1
    assert result.games_failed == []


def test_final_game_with_matching_counts_passes_strict_check(stubbed):
    stubbed([_schedule_game(3, "Final", "Final")], {3: (100, 100)})

    result = sync.run_sync(lookback_days=7, require_final=True, today=dt.date(2026, 6, 1))

    assert result.games_landed == 1
    assert result.games_failed == []


def test_final_game_with_mismatched_counts_fails_strict_check(stubbed):
    stubbed([_schedule_game(4, "Final", "Final")], {4: (100, 95)})

    result = sync.run_sync(lookback_days=7, require_final=True, today=dt.date(2026, 6, 1))

    assert result.games_landed == 0
    assert result.games_failed == [4]


def test_one_games_transient_fetch_error_does_not_abort_the_others(stubbed, monkeypatch):
    stubbed(
        [
            _schedule_game(5, "Live", "In Progress"),
            _schedule_game(6, "Live", "In Progress"),
        ],
        {5: (10, 10), 6: (10, 10)},
    )

    real_fetch_game = savant_gf.fetch_game

    def flaky_fetch_game(game_pk):
        if game_pk == 5:
            raise requests.exceptions.ConnectionError("read timed out")
        return real_fetch_game(game_pk)

    monkeypatch.setattr(savant_gf, "fetch_game", flaky_fetch_game)

    result = sync.run_sync(lookback_days=1, require_final=False, today=dt.date(2026, 6, 1))

    assert result.games_considered == 2
    assert result.games_landed == 1
    assert result.games_failed == []
    assert result.games_transient_error == [5]


def test_landed_game_pks_are_reported_not_just_counted(stubbed):
    # build_ods consumes this list to scope an incremental rebuild, so a
    # game that didn't land cleanly must not appear in it - it still has
    # stale bronze and gets picked up by a later tick instead.
    stubbed(
        [
            _schedule_game(20, "Final", "Final"),
            _schedule_game(21, "Final", "Final"),
            _schedule_game(22, "Final", "Final"),
        ],
        {20: (100, 100), 21: (100, 95), 22: (100, 100)},
    )

    result = sync.run_sync(lookback_days=7, require_final=True, today=dt.date(2026, 6, 1))

    assert result.game_pks_landed == [20, 22]
    assert result.games_landed == 3 - 1
    assert result.games_failed == [21]


def test_should_run_in_window_true_when_game_live(stubbed):
    stubbed([_schedule_game(7, "Live", "In Progress")], {})

    now = dt.datetime(2026, 6, 1, 23, 30, tzinfo=dt.timezone.utc)
    assert sync.should_run_in_window(now=now) is True


def test_should_run_in_window_false_when_preview_far_from_start(stubbed):
    stubbed(
        [_schedule_game(8, "Preview", "Scheduled", game_date="2026-06-01T23:05:00Z")], {}
    )

    now = dt.datetime(2026, 6, 1, 12, 0, tzinfo=dt.timezone.utc)
    assert sync.should_run_in_window(now=now) is False


def test_should_run_in_window_true_within_pre_game_buffer(stubbed):
    stubbed(
        [_schedule_game(9, "Preview", "Scheduled", game_date="2026-06-01T23:05:00Z")], {}
    )

    now = dt.datetime(2026, 6, 1, 22, 55, tzinfo=dt.timezone.utc)  # 10 min before first pitch
    assert sync.should_run_in_window(now=now) is True


def test_should_run_in_window_true_shortly_after_final(stubbed):
    stubbed(
        [_schedule_game(10, "Final", "Final", game_date="2026-06-01T23:05:00Z")], {}
    )

    now = dt.datetime(2026, 6, 2, 1, 30, tzinfo=dt.timezone.utc)  # ~2h20m after first pitch
    assert sync.should_run_in_window(now=now) is True


def test_should_run_in_window_false_long_after_final(stubbed):
    stubbed(
        [_schedule_game(11, "Final", "Final", game_date="2026-06-01T23:05:00Z")], {}
    )

    now = dt.datetime(2026, 6, 2, 6, 0, tzinfo=dt.timezone.utc)  # well past the post-game buffer
    assert sync.should_run_in_window(now=now) is False


def test_should_run_in_window_false_when_no_games(stubbed):
    stubbed([], {})

    now = dt.datetime(2026, 6, 1, 20, 0, tzinfo=dt.timezone.utc)
    assert sync.should_run_in_window(now=now) is False


def test_run_sync_defaults_to_whole_league(tmp_path, monkeypatch):
    # The ongoing Dagster jobs call run_sync()/should_run_in_window() with
    # no team_id - both must default to league-wide (no teamId filter),
    # not the Orioles. Regression test for the bug where every team but
    # the Orioles silently stopped getting fresh data.
    monkeypatch.setattr(bronze, "BRONZE_ROOT", tmp_path / "bronze")
    captured_params = []

    def fake_schedule_get(url, params=None, **kwargs):
        captured_params.append(params)
        return FakeResponse({"dates": [{"games": []}]})

    monkeypatch.setattr(schedule, "get", fake_schedule_get)

    sync.run_sync(lookback_days=1, require_final=False, today=dt.date(2026, 6, 1))
    sync.should_run_in_window(now=dt.datetime(2026, 6, 1, 20, 0, tzinfo=dt.timezone.utc))

    assert len(captured_params) == 2
    assert all("teamId" not in params for params in captured_params)


class FakeCsvResponse:
    def __init__(self, body: bytes):
        self.content = body


def test_bat_tracking_lands_only_when_asked_and_only_final_games(stubbed, monkeypatch):
    from mlb_pipeline.ingest import savant_bat

    asked = []

    def fake_csv_get(url, params=None, **kwargs):
        asked.append(params["game_pk"])
        return FakeCsvResponse(b"game_pk,bat_speed\n%d,74.3\n" % params["game_pk"])

    monkeypatch.setattr(savant_bat, "get", fake_csv_get)
    stubbed(
        [_schedule_game(5, "Final", "Final"), _schedule_game(6, "Live", "In Progress")],
        {5: (10, 10), 6: (4, 4)},
    )

    plain = sync.run_sync(lookback_days=7, require_final=True, today=dt.date(2026, 6, 1))
    assert asked == [] and plain.bat_games_landed == 0

    result = sync.run_sync(lookback_days=7, require_final=True,
                           today=dt.date(2026, 6, 1), bat_tracking=True)
    assert asked == [5]
    assert result.bat_games_landed == 1
    assert bronze.partition_exists("savant_bat", filename="data.csv.gz", game_pk="5")


def test_bat_tracking_failure_never_fails_the_game(stubbed, monkeypatch):
    from mlb_pipeline.ingest import savant_bat

    def empty_then_broken(url, params=None, **kwargs):
        if params["game_pk"] == 7:
            return FakeCsvResponse(b"game_pk,bat_speed\n")   # not processed yet
        raise requests.exceptions.ConnectionError("savant down")

    monkeypatch.setattr(savant_bat, "get", empty_then_broken)
    stubbed(
        [_schedule_game(7, "Final", "Final"), _schedule_game(8, "Final", "Final")],
        {7: (10, 10), 8: (10, 10)},
    )

    result = sync.run_sync(lookback_days=7, require_final=True,
                           today=dt.date(2026, 6, 1), bat_tracking=True)
    assert sorted(result.game_pks_landed) == [7, 8]
    assert result.games_failed == []
    assert sorted(result.bat_games_missing) == [7, 8]
    # A header-only body is "not here yet": nothing lands, so it is retried.
    assert not bronze.partition_exists("savant_bat", filename="data.csv.gz", game_pk="7")
