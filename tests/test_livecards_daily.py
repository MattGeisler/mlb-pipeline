"""Tests for the daily entry point.

The point of this layer is that one cron line covers a whole season, so
what matters is the decisions it makes without a human: is there a game,
which game, when to start, and what to do on the days there is nothing.
All of it runs here with the schedule stubbed and no clock of its own.
"""
from __future__ import annotations

import datetime as dt

import pytest

from mlb_pipeline.livecards import daily

UTC = dt.timezone.utc


def _sched(*games):
    return {"dates": [{"games": list(games)}]}


def _game(pk, iso, gtype="R", state="Scheduled", away="Baltimore Orioles",
          home="New York Mets"):
    return {"gamePk": pk, "gameDate": iso, "gameType": gtype,
            "status": {"detailedState": state},
            "teams": {"away": {"team": {"name": away}},
                      "home": {"team": {"name": home}}}}


# --- discovery -----------------------------------------------------------

def test_find_games_parses_and_sorts():
    payload = _sched(_game(2, "2026-09-16T23:10:00Z"),
                     _game(1, "2026-09-16T17:05:00Z"))
    games = daily.find_games(110, dt.date(2026, 9, 16), fetch=lambda t, d: payload)
    assert [g.game_pk for g in games] == [1, 2]          # earliest first
    assert games[0].first_pitch == dt.datetime(2026, 9, 16, 17, 5, tzinfo=UTC)
    assert games[0].away == "Baltimore Orioles"


def test_find_games_excludes_spring_and_exhibition():
    payload = _sched(_game(1, "2026-03-01T18:00:00Z", gtype="S"),
                     _game(2, "2026-03-02T18:00:00Z", gtype="E"),
                     _game(3, "2026-04-01T18:00:00Z", gtype="R"))
    games = daily.find_games(110, dt.date(2026, 4, 1), fetch=lambda t, d: payload)
    assert [g.game_pk for g in games] == [3]


def test_find_games_keeps_postseason():
    payload = _sched(_game(9, "2026-10-08T00:08:00Z", gtype="D"))
    assert len(daily.find_games(110, dt.date(2026, 10, 7),
                                fetch=lambda t, d: payload)) == 1


def test_find_games_survives_a_game_with_no_date():
    payload = _sched({"gamePk": 5, "gameType": "R", "status": {},
                      "teams": {"away": {"team": {"name": "a"}},
                                "home": {"team": {"name": "b"}}}})
    assert daily.find_games(110, dt.date(2026, 9, 16),
                            fetch=lambda t, d: payload) == []


def test_describe_is_portable_and_reads_in_eastern():
    g = daily.Game(game_pk=823576,
                   first_pitch=dt.datetime(2026, 9, 16, 23, 10, tzinfo=UTC),
                   away="Baltimore Orioles", home="New York Mets",
                   status="Scheduled")
    # 23:10 UTC is 7:10pm EDT, and the hour must not carry a leading zero
    # (%-I is glibc-only, so it is stripped by hand).
    assert "7:10 PM ET" in g.describe()
    assert "823576" in g.describe()


# --- when to start -------------------------------------------------------

def _g(iso="2026-09-16T23:10:00Z", state="Scheduled", pk=823576):
    return daily.Game(pk, dt.datetime.fromisoformat(iso.replace("Z", "+00:00")),
                      "Baltimore Orioles", "New York Mets", state)


def test_seconds_until_start_counts_back_from_first_pitch():
    now = dt.datetime(2026, 9, 16, 14, 0, tzinfo=UTC)
    # 23:10 minus 15 minutes is 22:55, which is 8h55m after 14:00.
    assert daily.seconds_until_start(_g(), now, 15) == pytest.approx(8 * 3600 + 55 * 60)


def test_seconds_until_start_is_zero_when_already_late():
    """A late run must start now, not compute a negative sleep.

    Cron firing behind schedule, or the box rebooting into the 3rd inning,
    should still get cards for the rest of the game - the watcher primes
    from what is already on disk.
    """
    now = dt.datetime(2026, 9, 17, 1, 0, tzinfo=UTC)      # mid-game
    assert daily.seconds_until_start(_g(), now, 15) == 0.0


# --- coverage summary ----------------------------------------------------

def test_coverage_summary_when_everyone_is_covered():
    assert "Every rostered player" in daily.coverage_summary({"uncovered": {}})


def test_coverage_summary_names_players_with_their_numbers():
    bundle = {"uncovered": {
        "1_pitcher": {"name": "Luis De León", "role": "pitcher",
                      "team": 110, "pitches": 93, "last_appeared": "x"}},
        "thresholds": {"matchup_min_pitcher_pitches": 200}}
    out = daily.coverage_summary(bundle)
    assert "Luis De León" in out and "93 pitches/200" in out


def test_coverage_summary_truncates_a_long_list():
    bundle = {"uncovered": {
        f"{i}_batter": {"name": f"P{i}", "role": "batter", "team": 121,
                        "pitches": i, "last_appeared": "x"} for i in range(10)},
        "thresholds": {}}
    out = daily.coverage_summary(bundle, limit=3)
    assert "and 7 more" in out


# --- the daily flow ------------------------------------------------------

@pytest.fixture
def stubbed(monkeypatch, tmp_path):
    """Replace everything with side effects and record what was called."""
    calls = {"bundles": [], "pushes": [], "watched": [], "slept": [],
             "preflight": 0, "fonts": 0}

    from mlb_pipeline import config
    from mlb_pipeline.livecards import bundle as bundle_mod
    from mlb_pipeline.livecards import notify, render, watch

    monkeypatch.setattr(config, "CARDS_ROOT", tmp_path)
    monkeypatch.setattr(config, "CARDS_WORK_DIR", tmp_path / "work")
    monkeypatch.setattr(config, "CARDS_FONTS_PATH", tmp_path / "fonts.css")
    monkeypatch.setattr(config, "cards_bundle_path",
                        lambda pk: tmp_path / f"{pk}.json")

    def fake_build(pk, season, path, warehouse=None):
        calls["bundles"].append((pk, season))
        return {"cards": {"a_b": {}}, "uncovered": {}, "thresholds": {}}

    monkeypatch.setattr(bundle_mod, "build", fake_build)
    monkeypatch.setattr(render, "preflight",
                        lambda *a, **k: calls.__setitem__("preflight", calls["preflight"] + 1))
    monkeypatch.setattr(daily, "ensure_fonts",
                        lambda *a, **k: calls.__setitem__("fonts", calls["fonts"] + 1))
    monkeypatch.setattr(notify, "push_text",
                        lambda title, msg, topic=None, **k: calls["pushes"].append(title))

    class FakeWatcher:
        def __init__(self, **kw):
            self.kw = kw

        def run(self, max_polls=None):
            calls["watched"].append(self.kw["game_pk"])

    monkeypatch.setattr(watch, "Watcher", FakeWatcher)
    # The pregame post: recorded, never sent.
    from mlb_pipeline.livecards import pregame
    calls["pregame"] = []
    monkeypatch.setattr(pregame, "run",
                        lambda pk, *a, **k: calls["pregame"].append(pk))
    (tmp_path / "fonts.css").write_text("")
    return calls


def test_off_day_exits_quietly_and_touches_nothing(stubbed):
    code = daily.run_daily(team_id=110, on_date=dt.date(2026, 9, 18),
                           fetch=lambda t, d: _sched(),
                           now_fn=lambda: dt.datetime(2026, 9, 18, 14, tzinfo=UTC))
    assert code == 0
    assert stubbed["bundles"] == []
    assert stubbed["pushes"] == []          # no notification on a no-op day
    assert stubbed["preflight"] == 0        # no docker pull on an off-day


def test_a_finished_game_is_not_watched_again(stubbed):
    payload = _sched(_game(823576, "2026-09-16T23:10:00Z", state="Final"))
    code = daily.run_daily(team_id=110, on_date=dt.date(2026, 9, 16),
                           fetch=lambda t, d: payload,
                           now_fn=lambda: dt.datetime(2026, 9, 17, 4, tzinfo=UTC))
    assert code == 0
    assert stubbed["watched"] == []


def test_a_scheduled_game_is_prepared_then_watched(stubbed):
    payload = _sched(_game(823576, "2026-09-16T23:10:00Z"))
    code = daily.run_daily(
        team_id=110, on_date=dt.date(2026, 9, 16), topic="t",
        fetch=lambda t, d: payload,
        now_fn=lambda: dt.datetime(2026, 9, 16, 14, tzinfo=UTC),
        sleeper=lambda s: stubbed["slept"].append(s))

    assert code == 0
    assert stubbed["bundles"] == [(823576, 2026)]
    assert stubbed["preflight"] == 1 and stubbed["fonts"] == 1
    # The heartbeat: silence on a game day should mean something is wrong.
    assert stubbed["pushes"] and "Cards ready" in stubbed["pushes"][0]
    assert stubbed["slept"] == [pytest.approx(8 * 3600 + 55 * 60)]
    assert stubbed["watched"] == [823576]


def test_doubleheader_is_prepared_and_watched_in_order(stubbed):
    payload = _sched(_game(2, "2026-09-16T23:10:00Z"),
                     _game(1, "2026-09-16T17:05:00Z"))
    daily.run_daily(team_id=110, on_date=dt.date(2026, 9, 16),
                    fetch=lambda t, d: payload,
                    now_fn=lambda: dt.datetime(2026, 9, 16, 14, tzinfo=UTC),
                    sleeper=lambda s: stubbed["slept"].append(s))
    # Watched in parallel now, so order of finishing is not the point;
    # both are watched, and bundles are still built in first-pitch order.
    assert sorted(stubbed["watched"]) == [1, 2]
    assert stubbed["bundles"] == [(1, 2026), (2, 2026)]


def test_dry_run_prepares_without_pushing_watching_or_sleeping(stubbed):
    """A dry run must not serve the wait.

    Checking tomorrow's setup is exactly what this flag is for, and the
    first attempt slept for 27 hours instead of reporting the number.
    """
    payload = _sched(_game(823576, "2026-09-16T23:10:00Z"))
    daily.run_daily(team_id=110, on_date=dt.date(2026, 9, 16), dry_run=True,
                    fetch=lambda t, d: payload,
                    now_fn=lambda: dt.datetime(2026, 9, 16, 14, tzinfo=UTC),
                    sleeper=lambda s: stubbed["slept"].append(s))
    assert stubbed["bundles"] == [(823576, 2026)]
    assert stubbed["pushes"] == []
    assert stubbed["watched"] == []
    assert stubbed["slept"] == []



# --- several clubs --------------------------------------------------------

def _by_team(**schedules):
    return lambda team_id, on_date: schedules.get(str(team_id), _sched())


def test_every_clubs_games_are_gathered_once():
    """The Yankees and the Orioles play each other: one game, one watcher."""
    fetch = _by_team(**{
        "110": _sched(_game(1, "2026-09-23T22:35:00Z", away="New York Yankees",
                            home="Baltimore Orioles")),
        "147": _sched(_game(1, "2026-09-23T22:35:00Z", away="New York Yankees",
                            home="Baltimore Orioles")),
        "119": _sched(_game(3, "2026-09-24T02:10:00Z", away="San Diego Padres",
                            home="Los Angeles Dodgers")),
    })
    games = daily.gather_games([110, 147, 119], dt.date(2026, 9, 23), fetch=fetch)
    assert [g.game_pk for g in games] == [1, 3]


def test_overlapping_games_are_watched_at_the_same_time(stubbed):
    """A 6:35 and a 7:05 overlap; watched in sequence, the second would be
    picked up only after the first ended."""
    import threading
    started, release = [], threading.Event()

    from mlb_pipeline.livecards import watch

    class BlockingWatcher:
        def __init__(self, **kw):
            self.kw = kw

        def run(self, max_polls=None):
            started.append(self.kw["game_pk"])
            release.wait(timeout=5)

    import pytest as _pytest
    mp = _pytest.MonkeyPatch()
    mp.setattr(watch, "Watcher", BlockingWatcher)
    try:
        fetch = _by_team(**{
            "110": _sched(_game(1, "2026-09-23T22:35:00Z")),
            "147": _sched(_game(2, "2026-09-23T23:05:00Z")),
        })
        done = threading.Thread(target=daily.run_daily, kwargs=dict(
            team_ids=[110, 147], on_date=dt.date(2026, 9, 23), fetch=fetch,
            now_fn=lambda: dt.datetime(2026, 9, 23, 23, 30, tzinfo=UTC),
            sleeper=lambda s: None))
        done.start()
        for _ in range(100):
            if len(started) == 2:
                break
            threading.Event().wait(0.02)
        # Both running while neither has finished.
        assert sorted(started) == [1, 2]
        release.set()
        done.join(timeout=5)
        assert not done.is_alive()
    finally:
        release.set()
        mp.undo()


def test_one_watcher_failing_does_not_stop_the_others(stubbed):
    from mlb_pipeline.livecards import watch
    ran = []

    class SometimesBroken:
        def __init__(self, **kw):
            self.kw = kw

        def run(self, max_polls=None):
            if self.kw["game_pk"] == 1:
                raise RuntimeError("chromium went away")
            ran.append(self.kw["game_pk"])

    import pytest as _pytest
    mp = _pytest.MonkeyPatch()
    mp.setattr(watch, "Watcher", SometimesBroken)
    try:
        fetch = _by_team(**{"110": _sched(_game(1, "2026-09-23T22:35:00Z")),
                            "147": _sched(_game(2, "2026-09-23T23:05:00Z"))})
        code = daily.run_daily(team_ids=[110, 147], on_date=dt.date(2026, 9, 23),
                               fetch=fetch, sleeper=lambda s: None,
                               now_fn=lambda: dt.datetime(2026, 9, 23, 23, tzinfo=UTC))
    finally:
        mp.undo()
    assert code == 0 and ran == [2]
    assert any("Watcher stopped" in p for p in stubbed["pushes"])


def test_the_default_clubs_are_the_orioles_yankees_dodgers_and_phillies():
    from mlb_pipeline import config
    assert config.CARDS_TEAM_IDS == [110, 147, 119, 143]
    assert config.CARDS_TWEET_TEAM_IDS == [110, 147, 119, 143]


def test_log_labels_tell_games_apart():
    game = daily.Game(823492, dt.datetime(2026, 9, 23, 23, 5, tzinfo=UTC),
                      "Tampa Bay Rays", "New York Yankees", "Scheduled",
                      away_id=139, home_id=147)
    assert daily.short_label(game) == "TB@NYY 823492"


def test_a_posting_club_gets_a_pregame_post(stubbed, monkeypatch):
    from mlb_pipeline import config
    monkeypatch.setattr(config, "CARDS_TWEET_TEAM_IDS", [110])

    def game(pk, home_id):
        g = _game(pk, "2026-10-01T23:00:00Z", gtype="F")
        g["teams"]["away"]["team"]["id"] = 111
        g["teams"]["home"]["team"]["id"] = home_id
        return g
    payload = _sched(game(1, 110), game(2, 141))
    daily.run_daily(team_id=110, on_date=dt.date(2026, 10, 1), topic="t",
                    fetch=lambda t, d: payload,
                    now_fn=lambda: dt.datetime(2026, 10, 1, 14, tzinfo=UTC),
                    sleeper=lambda s: stubbed["slept"].append(s))
    assert stubbed["pregame"] == [1]
    assert pytest.approx(8 * 3600) in stubbed["slept"]      # an hour before 23:00


# --- postseason start times not yet announced ------------------------------

def _tbd(game):
    game["status"]["startTimeTBD"] = True
    return game


def test_a_tbd_start_waits_for_the_real_time_not_the_placeholder(stubbed):
    """NLDS games sit on the schedule at 10:33Z until the time is set. That
    placeholder is already past at the 14:00 run, so trusting it would start
    the watcher at once and MAX_WATCH_HOURS would end it before a night game."""
    reads = iter([_sched(_tbd(_game(849828, "2026-10-03T10:33:00Z", gtype="D"))),
                  _sched(_tbd(_game(849828, "2026-10-03T10:33:00Z", gtype="D"))),
                  _sched(_game(849828, "2026-10-04T00:08:00Z", gtype="D"))])
    clock = [dt.datetime(2026, 10, 3, 14, tzinfo=UTC)]

    def sleep(s):
        stubbed["slept"].append(s)
        clock[0] += dt.timedelta(seconds=s)

    daily.run_daily(team_id=119, on_date=dt.date(2026, 10, 3),
                    fetch=lambda t, d: next(reads), now_fn=lambda: clock[0],
                    sleeper=sleep)
    assert stubbed["slept"][0] == daily.TBD_RECHECK_SECONDS
    # Woke for the real 00:08Z first pitch, 15 minutes early.
    assert clock[0] == dt.datetime(2026, 10, 3, 23, 53, tzinfo=UTC)
    assert stubbed["watched"] == [849828]


def test_a_tbd_start_that_never_arrives_is_not_watched(stubbed):
    game = _tbd(_game(849828, "2026-10-03T10:33:00Z", gtype="D"))
    clock = [dt.datetime(2026, 10, 3, 14, tzinfo=UTC)]

    def sleep(s):
        clock[0] += dt.timedelta(seconds=s)

    daily.run_daily(team_id=119, on_date=dt.date(2026, 10, 3),
                    fetch=lambda t, d: _sched(dict(game)), now_fn=lambda: clock[0],
                    sleeper=sleep)
    assert stubbed["watched"] == []


def test_a_tbd_game_that_is_cancelled_while_waiting_is_not_watched(stubbed):
    """An if-necessary game 4 or 5 is cancelled once the series ends."""
    reads = iter([_sched(_tbd(_game(849819, "2026-10-06T07:33:00Z", gtype="D"))),
                  _sched(_tbd(_game(849819, "2026-10-06T07:33:00Z", gtype="D",
                                    state="Cancelled")))])
    clock = [dt.datetime(2026, 10, 6, 14, tzinfo=UTC)]

    def sleep(s):
        clock[0] += dt.timedelta(seconds=s)

    daily.run_daily(team_id=119, on_date=dt.date(2026, 10, 6),
                    fetch=lambda t, d: next(reads), now_fn=lambda: clock[0],
                    sleeper=sleep)
    assert stubbed["watched"] == []


def test_find_games_reads_the_tbd_flag():
    payload = _sched(_tbd(_game(1, "2026-10-03T10:33:00Z", gtype="D")),
                     _game(2, "2026-10-03T23:08:00Z", gtype="D"))
    games = daily.find_games(119, dt.date(2026, 10, 3), fetch=lambda t, d: payload)
    assert [(g.game_pk, g.time_tbd) for g in games] == [(1, True), (2, False)]
