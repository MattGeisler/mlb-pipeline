"""Leverage-chosen posting across all of MLB (2026-10-03)."""
import datetime as dt

import pytest

from mlb_pipeline import config
from mlb_pipeline.livecards import daily, leverage, render, widecard, xthread

from test_livecards import BATTER, PITCHER, _x_feed, watcher, bundle, x_watcher  # noqa: F401


def test_key_matches_the_warehouse_table():
    state = {"outs": 2, "bases": ["1B", "3B"], "lead": -7, "inning": 11}
    assert leverage.key(state, "bottom") == "bottom|9|2|5|-5"
    assert leverage.key({"outs": 0, "bases": [], "lead": 0, "inning": 1}, "top") == "top|1|0|0|0"
    assert leverage.key({}, "top") is None


def test_index_reads_the_bundle_and_says_none_without_one():
    b = {"leverage": {"top|8|1|1|-1": 2.4}}
    assert leverage.index(b, {"outs": 1, "bases": ["3B"], "lead": -1, "inning": 8}, "top") == 2.4
    assert leverage.index(b, {"outs": 0, "bases": [], "lead": 0, "inning": 1}, "top") is None
    assert leverage.index({}, {"outs": 0, "bases": [], "lead": 0, "inning": 1}, "top") is None


def _stranger_game(idx, li, x_watcher):
    """A game between two clubs nobody lists, with this at-bat's leverage."""
    watcher, posts, _ = x_watcher
    feed = _x_feed(idx, away=136, home=117)
    watcher.bundle["leverage"] = {leverage.key(watch_state(feed), "top"): li}
    return watcher, posts, feed


def watch_state(feed):
    from mlb_pipeline.livecards.watch import game_state
    return game_state(feed)


@pytest.fixture
def all_mlb(monkeypatch):
    monkeypatch.setattr(config, "CARDS_ALL_GAMES", True)
    monkeypatch.setattr(config, "CARDS_X_SELECT", "leverage")
    monkeypatch.setattr(config, "CARDS_X_THREAD", False)
    monkeypatch.setattr(config, "CARDS_X_MIN_LEVERAGE", 1.5)


def test_a_low_leverage_at_bat_in_a_stranger_game_is_not_even_rendered(all_mlb, x_watcher,
                                                                         monkeypatch):
    rendered = []
    monkeypatch.setattr(render, "to_png", lambda *a, **k: rendered.append(1))
    watcher, posts, feed = _stranger_game(0, 0.6, x_watcher)
    assert watcher.handle(feed) is False
    assert rendered == [] and posts == []


def test_a_high_leverage_at_bat_in_a_stranger_game_posts_but_skips_the_phone(all_mlb, x_watcher,
                                                                           monkeypatch):
    from mlb_pipeline.livecards import notify
    phone = []
    monkeypatch.setattr(notify, "push_png", lambda *a, **k: phone.append(1))
    watcher, posts, feed = _stranger_game(0, 2.3, x_watcher)
    assert watcher.handle(feed) is True
    assert len(posts) == 1 and phone == []
    assert posts[0].endswith("#Orioles")          # the batter's club (the fixture bundle's)


def test_a_followed_club_gets_every_card_on_the_phone_but_only_leverage_on_x(all_mlb, x_watcher,
                                                                           monkeypatch):
    from mlb_pipeline.livecards import notify
    phone = []
    monkeypatch.setattr(notify, "push_png", lambda *a, **k: phone.append(1))
    monkeypatch.setattr(config, "CARDS_TEAM_IDS", [110])
    watcher, posts, _ = x_watcher
    feed = _x_feed(0)                               # BAL @ NYY
    watcher.bundle["leverage"] = {leverage.key(watch_state(feed), "top"): 0.7}
    assert watcher.handle(feed) is True
    assert phone == [1] and posts == []


def test_the_hourly_cap_holds_posts_account_wide(monkeypatch):
    monkeypatch.setattr(config, "CARDS_X_MAX_PER_HOUR", 2)
    xthread._hour_posts.clear()
    assert xthread.hourly_slot(now=0) and xthread.hourly_slot(now=10)
    assert not xthread.hourly_slot(now=20)
    assert xthread.hourly_slot(now=3611)            # the first one aged out


def test_the_whole_league_schedule_is_one_request(monkeypatch):
    asked = []
    monkeypatch.setattr(config, "CARDS_ALL_GAMES", True)
    games = daily.gather_games([None], dt.date(2026, 10, 4),
                               fetch=lambda t, d: asked.append(t) or {"dates": []})
    assert asked == [None] and games == []
    url = daily.SCHEDULE_URL.replace("&teamId=%d", "") % "2026-10-04"
    assert "teamId" not in url and "date=2026-10-04" in url


def test_every_club_is_tagged_with_its_plain_nickname(monkeypatch):
    monkeypatch.setattr(config, "CARDS_ALL_GAMES", True)
    assert xthread.team_tag(136, 117) == "#Mariners"
    assert xthread.team_tag(119, 136) == "#Dodgers"
    assert xthread.team_tag(144, 147) == "#Braves"
    monkeypatch.setattr(config, "CARDS_ALL_GAMES", False)
    monkeypatch.setattr(config, "CARDS_TWEET_TEAM_IDS", [119])
    assert xthread.team_tag(136, 117) == ""
