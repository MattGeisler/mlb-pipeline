"""Tests for the live matchup-card push.

Everything here runs without network, without Docker and without a
warehouse: the card bundle is the seam the design was built around, so a
synthetic one exercises the whole path from a feed payload to the text that
would be pushed. ``to_png`` is the only part that genuinely needs a
container, and it is stubbed.
"""
from __future__ import annotations

import datetime as dt
import json

import pytest

from mlb_pipeline import config
from mlb_pipeline.livecards import notify, render, widecard
from mlb_pipeline.livecards.watch import Watcher, _ordinal

BATTER, PITCHER = 111, 222
OTHER_PITCHER = 333


def _line(**over):
    base = {"K": 22.0, "BB": 9.0, "GB": 21.0, "AIR": 24.0,
            "HIT": 18.0, "HR": 3.0, "HBP": 1.0}
    base.update(over)
    return base


@pytest.fixture
def bundle(tmp_path):
    """A one-matchup bundle with every field build_html reads."""
    cells = [["FB", "IN", 30.0, 16.0, 15.0], ["FB", "SH", 20.0, 29.0, 29.0],
             ["BRK", "IN", 15.0, 21.0, 17.0], ["BRK", "SH", 15.0, 44.0, 42.0],
             ["FB", "CH", 12.0, 55.0, 54.0], ["BRK", "CH", 8.0, 80.0, 79.0]]
    data = {
        "game_pk": 900001,
        "league": _line(),
        "spread": {"K": 4.5, "BB": 2.9, "GB": 3.8, "AIR": 3.7, "HIT": 5.3, "HR": 1.0},
        "batters": {str(BATTER): {
            "id": BATTER, "name": "Pete Alonso", "stand": "R", "team": 110,
            "team_name": "Baltimore Orioles", "pitches": 5496, "pa": 650,
            "line": _line(K=24.0, BB=11.0, HR=5.4)}},
        "pitchers": {
            str(PITCHER): {
                "id": PITCHER, "name": "Dedniel Núñez", "throws": "L",
                "team": 121, "team_name": "New York Mets", "pitches": 3322,
                "bf": 585, "gs": 0, "g": 14, "pen": True,
                "line": _line(K=21.5, BB=7.0, HR=3.6)},
            str(OTHER_PITCHER): {
                "id": OTHER_PITCHER, "name": "Sean Manaea", "throws": "L",
                "team": 121, "team_name": "New York Mets", "pitches": 3000,
                "bf": 500, "gs": 16, "g": 30, "pen": False,
                "line": _line()}},
        "cards": {
            f"{BATTER}_{PITCHER}": {
                "t": {"1": [27.5, 6.8, 18.1, 21.3, 19.0, 6.3, 1.0],
                      "2": [23.1, 6.5, 19.6, 22.9, 20.3, 6.7, 1.0],
                      "3": [21.8, 6.8, 20.0, 23.2, 20.5, 6.7, 0.9]},
                "h2h": 0, "ok": True},
            f"{BATTER}_{OTHER_PITCHER}": {
                "t": {"1": [25.0, 8.0, 20.0, 22.0, 19.0, 5.0, 1.0]},
                "h2h": 3, "ok": False}},
        "arsenal": {f"{PITCHER}_R": cells, f"{OTHER_PITCHER}_R": cells},
        "batcell": {str(BATTER): {"FB/IN": [18.0, 15.0], "BRK/SH": [43.0, 42.0]}},
    }
    path = tmp_path / "900001.json"
    path.write_text(json.dumps(data))
    return data, path


@pytest.fixture
def watcher(bundle, tmp_path, monkeypatch):
    _data, path = bundle
    fonts = tmp_path / "fonts.css"
    fonts.write_text("/* no fonts in tests */")
    work = tmp_path / "work"
    work.mkdir()
    # Rendering is the one step that needs a container.
    monkeypatch.setattr(render, "preflight", lambda: None)
    return Watcher(game_pk=900001, bundle_path=path, work_dir=work,
                   fonts_path=fonts, dry_run=True)


# --- tonight's lines ------------------------------------------------------

@pytest.mark.parametrize("stats,expected", [
    (None, "First plate appearance tonight"),
    ({"plateAppearances": 0}, "First plate appearance tonight"),
    ({"plateAppearances": 2, "atBats": 2, "hits": 1}, "1-for-2"),
    # A walk is not an at-bat, so this is a real state that must not read
    # as "hasn't batted yet".
    ({"plateAppearances": 1, "atBats": 0, "hits": 0, "baseOnBalls": 1},
     "0-for-0 · BB"),
    ({"plateAppearances": 4, "atBats": 4, "hits": 2, "homeRuns": 1, "rbi": 3,
      "strikeOuts": 2}, "2-for-4 · HR · 3 RBI · 2 K"),
])
def test_batter_today(stats, expected):
    assert render.batter_today(stats) == expected


@pytest.mark.parametrize("stats,expected", [
    (None, "Just in — no batters faced yet"),
    ({"battersFaced": 0}, "Just in — no batters faced yet"),
    ({"battersFaced": 7, "inningsPitched": "2.1", "hits": 1, "earnedRuns": 0,
      "baseOnBalls": 1, "strikeOuts": 3, "numberOfPitches": 34},
     "2.1 IP · 1 H · 0 ER · 1 BB · 3 K · 34 P"),
    # Pitch count is absent early in some feed states; the line still holds.
    ({"battersFaced": 1, "inningsPitched": "0.1", "hits": 0, "earnedRuns": 0,
      "baseOnBalls": 0, "strikeOuts": 1},
     "0.1 IP · 0 H · 0 ER · 0 BB · 1 K"),
])
def test_pitcher_today(stats, expected):
    assert render.pitcher_today(stats) == expected


# --- times through the order ---------------------------------------------

def _play(idx, batter, pitcher):
    return {"about": {"atBatIndex": idx},
            "matchup": {"batter": {"id": batter}, "pitcher": {"id": pitcher}}}


def test_tto_counts_only_prior_pas_against_the_same_pitcher():
    plays = [_play(0, BATTER, PITCHER),
             _play(3, BATTER, OTHER_PITCHER),   # different arm, ignored
             _play(5, 999, PITCHER),            # different batter, ignored
             _play(9, BATTER, PITCHER)]
    assert Watcher._tto(plays, BATTER, PITCHER, current_index=12) == 3
    assert Watcher._tto(plays, BATTER, PITCHER, current_index=1) == 2
    # A reliever's first batter is a first look even in the 8th.
    assert Watcher._tto(plays, BATTER, 444, current_index=20) == 1


def test_tto_caps_at_three():
    plays = [_play(i, BATTER, PITCHER) for i in range(6)]
    assert Watcher._tto(plays, BATTER, PITCHER, current_index=99) == 3


# --- box-score lookup -----------------------------------------------------

def test_game_stats_searches_both_clubs():
    feed = {"liveData": {"boxscore": {"teams": {
        "away": {"players": {f"ID{BATTER}": {"stats": {"batting": {"hits": 2}}}}},
        "home": {"players": {f"ID{PITCHER}": {"stats": {"pitching": {"strikeOuts": 5}}}}},
    }}}}
    assert Watcher._game_stats(feed, BATTER, "batting") == {"hits": 2}
    assert Watcher._game_stats(feed, PITCHER, "pitching") == {"strikeOuts": 5}
    assert Watcher._game_stats(feed, 999, "batting") is None
    # Present but with no line of that kind yet.
    assert Watcher._game_stats(feed, BATTER, "pitching") is None


# --- duplicate suppression and restart safety -----------------------------

def _feed(idx, batter=BATTER, pitcher=PITCHER, state="In Progress", inning=1):
    current = {"about": {"atBatIndex": idx, "inning": inning, "halfInning": "top"},
               "matchup": {"batter": {"id": batter, "fullName": "B"},
                           "pitcher": {"id": pitcher, "fullName": "P"}}}
    return {"gameData": {"status": {"detailedState": state}},
            "liveData": {"plays": {"currentPlay": current, "allPlays": [current]},
                         "boxscore": {"teams": {}}}}


def test_handle_fires_once_per_at_bat(watcher, monkeypatch):
    monkeypatch.setattr(render, "to_png", lambda *a, **k: watcher.work_dir / "x.png")
    assert watcher.handle(_feed(0)) is True
    assert watcher.handle(_feed(0)) is False      # same at-bat, no second card
    assert watcher.handle(_feed(1)) is True


def test_handle_ignores_a_play_with_no_matchup(watcher):
    feed = {"gameData": {"status": {"detailedState": "Pre-Game"}},
            "liveData": {"plays": {"currentPlay": {}, "allPlays": []}}}
    assert watcher.handle(feed) is False


def test_prime_from_disk_prevents_replay_after_restart(watcher):
    for idx in (0, 1, 2):
        (watcher.work_dir / f"card_900001_{idx}.png").write_bytes(b"")
    (watcher.work_dir / "card_900001_notanumber.png").write_bytes(b"")
    (watcher.work_dir / "card_999999_7.png").write_bytes(b"")   # another game
    watcher.prime_from_disk()
    assert watcher.seen == {0, 1, 2}
    assert watcher.handle(_feed(1)) is False


def test_unknown_player_sends_text_not_silence(watcher, monkeypatch):
    sent = []
    monkeypatch.setattr(watcher, "dry_run", False)
    monkeypatch.setattr(notify, "push_text",
                        lambda title, msg, topic=None: sent.append((title, msg)))
    assert watcher.handle(_feed(0, batter=404040)) is True
    assert len(sent) == 1
    assert "not on the roster snapshot" in sent[0][1]


def test_missing_player_below_threshold_is_named_with_the_number(watcher, monkeypatch):
    """The reason must come from the bundle, not from a guess.

    The first live run blamed the roster snapshot for a reliever who was on
    it and simply had too few pitches. Saying the wrong cause is worse than
    saying none, because it sends the reader after a bug that is not there.
    """
    watcher.bundle["uncovered"] = {
        "777_pitcher": {"name": "Luis De León", "role": "pitcher", "team": 110,
                        "pitches": 90, "last_appeared": "2026-09-12"}}
    watcher.bundle["thresholds"] = {"matchup_min_pitcher_pitches": 200}
    sent = []
    monkeypatch.setattr(watcher, "dry_run", False)
    monkeypatch.setattr(notify, "push_text",
                        lambda title, msg, topic=None: sent.append((title, msg)))

    assert watcher.handle(_feed(0, pitcher=777)) is True
    assert "90 tracked pitches" in sent[0][1]
    assert "200-pitch threshold" in sent[0][1]
    assert "roster snapshot" not in sent[0][1]


def test_missing_player_without_a_known_threshold_omits_the_number(watcher, monkeypatch):
    watcher.bundle["uncovered"] = {
        "777_pitcher": {"name": "Someone", "role": "pitcher", "team": 110,
                        "pitches": 90, "last_appeared": "2026-09-12"}}
    watcher.bundle["thresholds"] = {}          # PyYAML absent at bundle time
    sent = []
    monkeypatch.setattr(watcher, "dry_run", False)
    monkeypatch.setattr(notify, "push_text",
                        lambda t, m, topic=None: sent.append(m))
    watcher.handle(_feed(0, pitcher=777))
    assert "90 tracked pitches" in sent[0]
    assert "evidence threshold" in sent[0]


def test_one_notification_per_player_not_per_at_bat(watcher, monkeypatch):
    """A reliever facing six hitters produced six identical pushes."""
    sent = []
    monkeypatch.setattr(watcher, "dry_run", False)
    monkeypatch.setattr(notify, "push_text",
                        lambda t, m, topic=None: sent.append(m))
    for idx in range(6):
        watcher.handle(_feed(idx, pitcher=777))
    assert len(sent) == 1

    # A different missing player still gets his own.
    watcher.handle(_feed(99, pitcher=888))
    assert len(sent) == 2


def _pushed(watcher, monkeypatch):
    pushed = {}
    monkeypatch.setattr(watcher, "dry_run", False)
    monkeypatch.setattr(render, "to_png", lambda *a, **k: watcher.work_dir / "x.png")
    monkeypatch.setattr(notify, "push_png",
                        lambda png, title, body, topic=None: pushed.update(
                            title=title, body=body))
    watcher.handle(_feed(0))
    return pushed


def test_the_zone_push_carries_the_read_as_its_text(watcher, monkeypatch):
    """The Zone card no longer prints the written read - at a phone's 23%
    it was 6.6px - so the notification carries it instead, ready to post
    with the image. The projection is on the card itself."""
    pushed = _pushed(watcher, monkeypatch)
    assert pushed["title"] == "Pete Alonso vs Dedniel Núñez"
    # The pitcher's plan first, then what the hitter is looking for.
    assert pushed["body"].index("Núñez") < pushed["body"].index("Alonso")
    assert len(pushed["body"]) <= widecard.POST_MAX_CHARS


def test_the_tall_push_keeps_the_projection_summary(watcher, monkeypatch):
    """The tall card still prints its read, so its body stays the numbers."""
    watcher.card_format = "tall"
    pushed = _pushed(watcher, monkeypatch)
    assert "K 28%" in pushed["body"]          # 27.5 rounds to 28
    assert "trip 1" in pushed["body"]


def test_a_failed_render_does_not_end_the_game(watcher, monkeypatch):
    """The 2026-09-15 failure: one bad card killed the watcher in the 8th.

    Only fetch() was guarded, so a RuntimeError out of handle() propagated
    through run() and took the rest of the game with it.
    """
    feeds = [_feed(0), _feed(1), _feed(2, state="Final")]
    monkeypatch.setattr(watcher, "fetch", lambda: feeds.pop(0))
    monkeypatch.setattr(watcher, "poll_seconds", 0)

    calls = []

    def boom(*a, **k):
        calls.append(1)
        raise render.RenderFailed("chromium produced no PNG")

    monkeypatch.setattr(render, "to_png", boom)
    watcher.run()                      # reaches Final instead of dying at ab0
    assert calls == [1, 1]             # both at-bats attempted
    assert watcher.failures == 2


def test_repeated_failures_stop_alerting(watcher, monkeypatch):
    sent = []
    monkeypatch.setattr(watcher, "dry_run", False)
    monkeypatch.setattr(notify, "push_text", lambda t, m, topic=None: sent.append(m))
    monkeypatch.setattr(notify, "push_png", lambda *a, **k: None)
    monkeypatch.setattr(render, "to_png",
                        lambda *a, **k: (_ for _ in ()).throw(render.RenderFailed("x")))
    feeds = [_feed(i) for i in range(6)] + [_feed(99, state="Final")]
    monkeypatch.setattr(watcher, "fetch", lambda: feeds.pop(0))
    monkeypatch.setattr(watcher, "poll_seconds", 0)
    watcher.run()
    assert watcher.failures == 6
    assert len(sent) == watcher.MAX_FAILURE_ALERTS


def test_run_stops_when_the_game_is_final(watcher, monkeypatch):
    monkeypatch.setattr(watcher, "fetch", lambda: _feed(0, state="Final"))
    watcher.run()          # returns rather than looping forever
    assert watcher.seen == set()


# --- the card itself ------------------------------------------------------

def test_build_html_carries_the_numbers_and_tonight_lines(bundle):
    data, _ = bundle
    html = render.build_html(data, BATTER, PITCHER, 1, "Top 1st · trip 1", "",
                             bat_today="1-for-2", pit_today="0.1 IP · 1 K")
    assert "Pete Alonso" in html
    assert "27.5%" in html                     # projected strikeout
    assert "1-for-2" in html and "0.1 IP · 1 K" in html
    assert "Top 1st · trip 1" in html
    # Headline is chosen on the standardised scale: walk moves -4.2 against a
    # 2.9 spread (1.45 sigma), strikeout +3.5 against 4.5 (0.78), so walk wins
    # despite being the smaller absolute move.
    assert "walk —" in html
    # A bullpen arm is labelled as one rather than as a starter.
    assert "Bullpen" in html


def test_build_html_flags_a_matchup_below_the_evidence_threshold(bundle):
    data, _ = bundle
    html = render.build_html(data, BATTER, OTHER_PITCHER, 1, "s", "")
    assert "Below the evidence threshold" in html
    # And says they have met, since h2h is 3 here.
    assert "met 3 times" in html


def test_build_html_defaults_tonight_lines_when_absent(bundle):
    data, _ = bundle
    html = render.build_html(data, BATTER, PITCHER, 1, "s", "")
    assert "First plate appearance tonight" in html


# --- notification transport ----------------------------------------------

def _decode_rfc2047(value: str) -> str:
    import base64
    if value.startswith("=?UTF-8?B?") and value.endswith("?="):
        return base64.b64decode(value[10:-2]).decode("utf-8")
    return value


def test_push_png_keeps_accents_in_the_headers(tmp_path, monkeypatch):
    """A header crosses the wire as latin-1: raw, "Núñez" is a
    UnicodeEncodeError; folded to ASCII, as this once did, it is "N??ez" -
    in the body that is now the post's own text, ready to copy. So
    non-ASCII goes as an RFC 2047 encoded-word, which ntfy decodes."""
    png = tmp_path / "c.png"
    png.write_bytes(b"\x89PNG")
    captured = {}

    def fake(url, data, headers, timeout=45):
        for value in headers.values():
            value.encode("latin-1")                  # must not raise
        captured.update(headers=headers, url=url)
        return 200, b"ok"

    monkeypatch.setattr(notify, "_request", fake)
    notify.push_png(png, "Pete Alonso vs Dedniel Núñez",
                    "José Soriano throws it 44% of the time.", topic="t")
    assert _decode_rfc2047(captured["headers"]["Title"]) == "Pete Alonso vs Dedniel Núñez"
    assert _decode_rfc2047(captured["headers"]["Message"]) == \
        "José Soriano throws it 44% of the time."
    assert captured["url"].endswith("/t")


def test_plain_ascii_headers_go_as_they_are():
    assert notify._header("Gunnar Henderson vs Dylan Cease") == \
        "Gunnar Henderson vs Dylan Cease"


# ---- a game moved off tonight ends the watch --------------------------------

def _preview_feed(first_pitch_iso, abstract="Preview", detailed="Scheduled"):
    return {"gameData": {"status": {"abstractGameState": abstract,
                                    "detailedState": detailed},
                         "datetime": {"dateTime": first_pitch_iso}},
            "liveData": {"plays": {}}}


def test_a_rained_out_game_that_says_scheduled_is_recognised():
    """824785, 2026-09-22: postponed for rain, and its own feed went back
    to "Scheduled" with the next day's first pitch."""
    from mlb_pipeline.livecards.watch import rescheduled_to
    now = dt.datetime(2026, 9, 22, 23, 0, tzinfo=dt.timezone.utc).timestamp()
    assert rescheduled_to(_preview_feed("2026-09-23T17:35:00Z"), now) == "2026-09-23T17:35:00Z"
    # Tonight's game still an hour out is just a game.
    assert rescheduled_to(_preview_feed("2026-09-23T00:05:00Z"), now) is None
    # A game already under way past midnight is late, not moved.
    assert rescheduled_to(_preview_feed("2026-09-23T17:35:00Z", abstract="Live",
                                        detailed="In Progress"), now) is None


def test_the_watcher_leaves_a_rescheduled_game(watcher, monkeypatch):
    monkeypatch.setattr(watcher, "fetch", lambda: _preview_feed("2026-09-23T17:35:00Z"))
    handled = []
    monkeypatch.setattr(watcher, "handle", lambda feed: handled.append(1))
    now = dt.datetime(2026, 9, 22, 23, 0, tzinfo=dt.timezone.utc).timestamp()
    watcher.run(max_polls=5, clock=lambda: now)
    assert handled == []                          # returned on the first poll


def test_the_watcher_leaves_a_game_cancelled_with_a_reason(watcher, monkeypatch):
    # 823490, 2026-09-27: the feed said "Cancelled: Rain" and the watcher
    # polled it for ten hours.
    feed = {"gameData": {"status": {"abstractGameState": "Final",
                                    "detailedState": "Cancelled: Rain"}}}
    monkeypatch.setattr(watcher, "fetch", lambda: feed)
    handled = []
    monkeypatch.setattr(watcher, "handle", lambda feed: handled.append(1))
    watcher.run(max_polls=5)
    assert handled == []


def test_the_watcher_gives_up_after_its_ceiling(watcher, monkeypatch):
    from mlb_pipeline.livecards import watch
    ticks = iter([0, watch.MAX_WATCH_HOURS * 3600 + 1])
    monkeypatch.setattr(watcher, "fetch", lambda: (_ for _ in ()).throw(AssertionError))
    watcher.run(max_polls=5, clock=lambda: next(ticks))   # no fetch attempted


def test_log_lines_carry_the_game_label(watcher, capsys):
    watcher.label = "TB@NYY 823492"
    watcher._log("[card] ab1")
    assert capsys.readouterr().out.strip() == "[TB@NYY 823492] [card] ab1"


# --- the preflight coverage report ---------------------------------------

def _coverage_bundle(tmp_path, data, uncovered):
    data = dict(data)
    data["uncovered"] = uncovered
    data["thresholds"] = {"matchup_min_batter_pitches": 300,
                          "matchup_min_pitcher_pitches": 200}
    root = tmp_path / "cards"
    root.mkdir(exist_ok=True)
    (root / "900001.json").write_text(json.dumps(data))
    return root


def _run_coverage(root, monkeypatch, lineup_feed):
    """Invoke `cards coverage` with the lineup fetch stubbed."""
    import urllib.request
    from click.testing import CliRunner

    import mlb_pipeline.config as cfg
    monkeypatch.setattr(cfg, "CARDS_ROOT", root)
    monkeypatch.setattr(cfg, "cards_bundle_path",
                        lambda pk: root / f"{pk}.json")

    class _Resp:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return json.dumps(lineup_feed).encode()

    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: _Resp())
    from mlb_pipeline.cli import cli
    return CliRunner().invoke(cli, ["cards", "coverage", "900001"])


def _feed_with_lineup(order):
    return {"liveData": {"boxscore": {"teams": {
        "away": {"team": {"name": "Baltimore Orioles"},
                 "battingOrder": order,
                 "players": {f"ID{p}": {"person": {"fullName": f"P{p}"}} for p in order}},
        "home": {"team": {"name": "New York Mets"}, "battingOrder": [],
                 "players": {}},
    }}}}


def test_coverage_names_the_gap_with_its_number(bundle, tmp_path, monkeypatch):
    data, _ = bundle
    root = _coverage_bundle(tmp_path, data, {
        "801725_pitcher": {"name": "Luis De León", "role": "pitcher",
                           "team": 110, "pitches": 93,
                           "last_appeared": "2026-09-12"}})
    result = _run_coverage(root, monkeypatch, _feed_with_lineup([BATTER]))
    assert "Luis De León" in result.output
    assert "93 pitches (needs 200)" in result.output
    # The rostered batter IS in the bundle, so the lineup is clean.
    assert "1/1 of the posted lineup have cards" in result.output
    assert result.exit_code == 0


def test_coverage_fails_when_a_STARTER_has_no_card(bundle, tmp_path, monkeypatch):
    """The whole point of the preflight.

    A bench arm without a card is a footnote; a man in the batting order
    without one is a gap you want to see before first pitch, not as a
    notification in the seventh. So it exits non-zero.
    """
    data, _ = bundle
    root = _coverage_bundle(tmp_path, data, {})
    result = _run_coverage(root, monkeypatch, _feed_with_lineup([BATTER, 404040]))
    assert "NO CARD: P404040" in result.output
    assert "1/2 of the posted lineup have cards" in result.output
    assert result.exit_code == 1


def test_coverage_is_clean_when_everyone_is_projected(bundle, tmp_path, monkeypatch):
    data, _ = bundle
    root = _coverage_bundle(tmp_path, data, {})
    result = _run_coverage(root, monkeypatch, _feed_with_lineup([BATTER]))
    assert "Every rostered player on both clubs has a projection." in result.output
    assert result.exit_code == 0


def test_ordinal():
    assert [_ordinal(n) for n in (1, 2, 3, 4, 11, 12, 13, 21)] == \
        ["1st", "2nd", "3rd", "4th", "11th", "12th", "13th", "21st"]


# ---- which card the live push actually sends ----------------------------
# The Zone card is the approved design, so "zone" is the default and a
# silent revert to the tall card is the failure worth pinning: both paths
# render a PNG and push it, so nothing downstream would notice.

def _captured_html(watcher, monkeypatch):
    seen = {}

    def fake_to_png(html_text, work_dir, name, **kw):
        seen["html"] = html_text
        seen["kw"] = kw
        return work_dir / "x.png"

    monkeypatch.setattr(render, "to_png", fake_to_png)
    assert watcher.handle(_feed(0)) is True
    return seen


def test_the_live_push_sends_the_zone_card_by_default(watcher, monkeypatch):
    seen = _captured_html(watcher, monkeypatch)
    # The design's own artwork, not the five-section card: its viewBox and
    # the 16:9 geometry only the Zone template carries.
    assert 'viewBox="0 0 580 662"' in seen["html"]     # the design's zone svg
    assert "width:1600px;height:900px" in seen["html"]
    assert seen["kw"]["width"] == 1600 and seen["kw"]["height"] == 900
    # 16:9 is the whole point; a trim would crop it back off.
    assert seen["kw"]["trim"] is False


def test_the_tall_card_is_still_reachable_for_one_night(watcher, monkeypatch):
    watcher.card_format = "tall"
    seen = _captured_html(watcher, monkeypatch)
    assert 'viewBox="0 0 580 662"' not in seen["html"]
    assert "width" not in seen["kw"]


def test_an_unset_format_falls_back_to_config_not_to_tall(watcher, monkeypatch):
    monkeypatch.setattr(config, "CARDS_FORMAT", "")
    watcher.card_format = ""
    seen = _captured_html(watcher, monkeypatch)
    assert 'viewBox="0 0 580 662"' in seen["html"]     # the design's zone svg
    assert "width:1600px;height:900px" in seen["html"]


# ---- the status bar's live situation ------------------------------------

def _situation_feed(away=2, home=1, outs=1, offense=None):
    return {"gameData": {"teams": {"away": {"abbreviation": "TOR"},
                                   "home": {"abbreviation": "BAL"}}},
            "liveData": {"linescore": {"teams": {"away": {"runs": away},
                                                 "home": {"runs": home}},
                                       "offense": offense or {}},
                         "plays": {"currentPlay": {"count": {"outs": outs}}}}}


@pytest.mark.parametrize("outs,offense,expected", [
    (0, {}, "TOR 2 – BAL 1 · no outs · bases empty"),
    (1, {"second": {"id": 1}}, "TOR 2 – BAL 1 · 1 out · runner on 2nd"),
    (2, {"first": {"id": 1}, "third": {"id": 2}},
     "TOR 2 – BAL 1 · 2 outs · runners on 1st & 3rd"),
    (1, {"first": {"id": 1}, "second": {"id": 2}, "third": {"id": 3}},
     "TOR 2 – BAL 1 · 1 out · bases loaded"),
])
def test_game_situation_reads_like_a_broadcast(outs, offense, expected):
    from mlb_pipeline.livecards.watch import game_situation
    assert game_situation(_situation_feed(outs=outs, offense=offense)) == expected


def test_game_situation_is_none_before_there_is_a_linescore():
    """The card then falls back to the trip through the order."""
    from mlb_pipeline.livecards.watch import game_situation
    assert game_situation({"gameData": {}, "liveData": {}}) is None


# --- posting to X ------------------------------------------------------------

def _x_feed(idx=0, away=110, home=147, pitcher=PITCHER):
    feed = _feed(idx, pitcher=pitcher)
    feed["gameData"]["teams"] = {"away": {"id": away, "abbreviation": "BAL"},
                                 "home": {"id": home, "abbreviation": "NYY"}}
    feed["liveData"]["linescore"] = {"teams": {"away": {"runs": 2}, "home": {"runs": 1}},
                                     "offense": {"second": {"id": 1}}}
    return feed


@pytest.fixture
def x_watcher(watcher, monkeypatch):
    from mlb_pipeline.livecards import xpost
    posts, alerts = [], []
    monkeypatch.setattr(watcher, "dry_run", False)
    monkeypatch.setattr(config, "CARDS_TWEET_TEAM_IDS", [110])
    monkeypatch.setattr(config, "CARDS_HANDLE", "@MatchupCard")
    monkeypatch.setattr(render, "to_png", lambda *a, **k: watcher.work_dir / "x.png")
    monkeypatch.setattr(notify, "push_png", lambda *a, **k: None)
    monkeypatch.setattr(notify, "push_text", lambda t, m, topic=None: alerts.append(t))
    monkeypatch.setattr(xpost, "whoami", lambda: "MatchupCard")
    # Card posts land in `posts`; the thread's opening post (no card) in
    # watcher.openers. Every call's keyword arguments in watcher.post_kw.
    from mlb_pipeline.livecards import xthread
    ids = iter(range(1000, 10 ** 6))
    watcher.openers, watcher.post_kw = [], []

    def fake_post(text, png=None, *a, **k):
        (posts if png else watcher.openers).append(text)
        watcher.post_kw.append(k)
        return "https://x.com/MatchupCard/status/%d" % next(ids)
    monkeypatch.setattr(xpost, "post", fake_post)
    monkeypatch.setattr(config, "CARDS_ROOT", watcher.work_dir.parent)
    monkeypatch.setattr(xthread, "_schedule", lambda pk: {"dates": []})
    # Stills in these tests; the video path is tested on its own.
    monkeypatch.setattr(config, "CARDS_X_VIDEO", False)
    # The fixture bundle is a thin hitter; these tests are about posting,
    # not about which cards clear the bar (tested on its own below).
    monkeypatch.setattr(widecard, "thin_reason", lambda *a: None)
    # ...and its matchup has no edge either side, which holds a post too.
    from mlb_pipeline.livecards import comment
    monkeypatch.setattr(comment, "advice_is_empty", lambda *a: False)
    return watcher, posts, alerts


def test_a_card_with_nothing_to_say_goes_to_the_phone_not_x(x_watcher, monkeypatch, capsys):
    from mlb_pipeline.livecards import comment
    watcher, posts, _ = x_watcher
    monkeypatch.setattr(comment, "advice_is_empty", lambda *a: True)
    watcher.handle(_x_feed(0))
    assert posts == []
    assert "no edge on either side" in capsys.readouterr().out


def test_a_thin_card_goes_to_ntfy_but_not_to_x(x_watcher, monkeypatch):
    watcher, posts, _ = x_watcher
    pushed = []
    monkeypatch.setattr(notify, "push_png", lambda *a, **k: pushed.append(1))
    monkeypatch.setattr(widecard, "thin_reason", lambda *a: "Nate Eaton has 60 PA")
    watcher.handle(_x_feed(0))
    assert pushed == [1] and posts == []


def test_an_orioles_game_posts_every_at_bat_with_its_situation(x_watcher):
    watcher, posts, _ = x_watcher
    watcher.handle(_x_feed(0))
    watcher.handle(_x_feed(0))                 # same at-bat: no second post
    watcher.handle(_x_feed(1))
    assert len(posts) == 2
    # Scoreboard first (a routine at-bat has no stakes line), the advice,
    # then the question with the club's tag.
    assert posts[0].startswith("Top 1st · BAL 2 – NYY 1 · no outs · runner on 2nd\n\n")
    assert posts[0].endswith("#Orioles")
    assert len(posts[0]) <= widecard.POST_MAX_CHARS


def test_a_game_without_a_posting_club_stays_on_ntfy(x_watcher):
    watcher, posts, _ = x_watcher
    watcher.handle(_x_feed(0, away=119, home=147))
    assert posts == []


def test_no_tweet_and_dry_run_never_post(x_watcher):
    watcher, posts, _ = x_watcher
    watcher.tweet = False
    watcher.handle(_x_feed(0))
    watcher.tweet, watcher.dry_run = True, True
    watcher.handle(_x_feed(1))
    assert posts == []


def test_a_token_for_the_wrong_account_turns_posting_off(x_watcher, monkeypatch):
    from mlb_pipeline.livecards import xpost
    watcher, posts, alerts = x_watcher
    monkeypatch.setattr(xpost, "whoami", lambda: "SomeoneElse")
    watcher.handle(_x_feed(0))
    watcher.handle(_x_feed(1))
    assert posts == [] and alerts == ["X posting off"]


def test_post_failures_never_drop_the_card_and_stop_after_a_run(x_watcher, monkeypatch):
    from mlb_pipeline.livecards import xpost
    watcher, _, alerts = x_watcher
    calls = []

    def boom(text, png=None, **k):
        calls.append(text)
        raise xpost.XError("HTTP 503")
    monkeypatch.setattr(xpost, "post", boom)
    for idx in range(Watcher.MAX_TWEET_FAILURES + 3):
        assert watcher.handle(_x_feed(idx)) is True
    assert len(calls) == Watcher.MAX_TWEET_FAILURES
    assert alerts == ["X posting off"]


def test_ntfy_refusing_a_card_does_not_stop_the_post(x_watcher, monkeypatch):
    watcher, posts, _ = x_watcher

    def refused(*a, **k):
        raise RuntimeError("HTTP Error 429")
    monkeypatch.setattr(notify, "push_png", refused)
    with pytest.raises(RuntimeError):
        watcher.handle(_x_feed(0))
    assert len(posts) == 1


def test_tweet_text_shortens_the_read_not_the_situation():
    context = "Bot 9th · BAL 10 – NYY 9 · 2 outs · bases loaded"
    text = widecard.tweet_text("word " * 100, context)
    assert text.endswith("\n\n" + context)
    assert len(text) <= widecard.POST_MAX_CHARS
    assert widecard.tweet_text("A read.", None) == "A read."


def test_meetings_are_this_hitter_against_this_arm_before_now():
    def play(i, b, p, ev):
        return {"about": {"atBatIndex": i}, "matchup": {"batter": {"id": b},
                "pitcher": {"id": p}}, "result": {"eventType": ev}}
    plays = [play(9, 1, 2, "single"), play(0, 1, 2, "strikeout"),
             play(4, 1, 3, "walk"),            # another arm
             play(5, 7, 2, "home_run"),        # another hitter
             play(12, 1, 2, "field_out")]      # now, or later
    assert Watcher._meetings(plays, 1, 2, 12) == ["K", "1B"]


def test_a_pitching_change_mid_at_bat_sends_a_card_for_the_new_matchup(watcher, monkeypatch):
    # 849848 ab37, 2026-09-30: Bellinger vs Gray went out, Gray was pulled
    # inside the at-bat, and keyed on the index alone Miller never got one.
    monkeypatch.setattr(watcher, "dry_run", True)
    names = []
    monkeypatch.setattr(render, "to_png",
                        lambda html, d, name, **k: names.append(name) or d / (name + ".png"))
    assert watcher.handle(_feed(0)) is True
    assert watcher.handle(_feed(0)) is False               # same matchup: nothing
    assert watcher.handle(_feed(0, pitcher=PITCHER + 1)) is True
    assert watcher.handle(_feed(0, pitcher=PITCHER + 1)) is False
    assert watcher.sent == {(0, PITCHER), (0, PITCHER + 1)}
    assert names[0] == "card_900001_0_p%d" % PITCHER
    assert watcher.seen == {0}


def test_restart_reads_the_pitcher_back_off_the_png_names(watcher):
    (watcher.work_dir / "card_900001_5_p42.png").write_bytes(b"")
    (watcher.work_dir / "card_900001_3.png").write_bytes(b"")      # older name
    watcher.prime_from_disk()
    assert watcher.seen == {3, 5}
    assert (5, 42) in watcher.sent and watcher.legacy == {3}


def test_the_starter_is_whoever_opened_for_that_side():
    def play(i, half, pitcher):
        return {"about": {"atBatIndex": i, "halfInning": half},
                "matchup": {"pitcher": {"id": pitcher}}}
    plays = [play(3, "bottom", 20), play(0, "top", 10), play(9, "top", 11)]
    assert Watcher._starter(plays, "top") == 10
    assert Watcher._starter(plays, "bottom") == 20
    assert Watcher._starter([], "top") is None


def test_cards_go_out_as_one_thread_under_an_opening_post(x_watcher, monkeypatch):
    from mlb_pipeline.livecards import xthread
    monkeypatch.setattr(config, "CARDS_X_THREAD", True)
    monkeypatch.setattr(config, "CARDS_X_FEATURE", False)
    watcher, posts, _ = x_watcher
    watcher.handle(_x_feed(0))
    watcher.handle(_x_feed(1))
    assert len(watcher.openers) == 1 and watcher.openers[0].startswith("🔴 Live: BAL @ NYY")
    # opener 1000, first card 1001 replying to it, second card replying to 1001
    assert watcher.post_kw[1]["reply_to"] == "1000"
    assert watcher.post_kw[2]["reply_to"] == "1001"
    state = xthread.load(watcher.game_pk)
    assert state["root"] == "1000" and state["last"] == "1002"
    assert [p["idx"] for p in state["posts"]] == [0, 1]


def test_a_restarted_watcher_carries_on_the_same_thread(x_watcher, monkeypatch):
    from mlb_pipeline.livecards import xthread
    monkeypatch.setattr(config, "CARDS_X_THREAD", True)
    monkeypatch.setattr(config, "CARDS_X_FEATURE", False)
    watcher, posts, _ = x_watcher
    xthread.save(watcher.game_pk, {"root": "77", "last": "88", "posts": [{"idx": 0}]})
    watcher.handle(_x_feed(1))
    assert watcher.openers == []
    assert watcher.post_kw[0]["reply_to"] == "88"


def test_an_at_bat_with_no_reason_stays_off_x_when_selecting(x_watcher, monkeypatch):
    monkeypatch.setattr(config, "CARDS_X_SELECT", "key")
    watcher, posts, _ = x_watcher
    feed = _x_feed(5)
    feed["liveData"]["linescore"]["offense"] = {}       # bases empty
    watcher.handle(feed)
    assert posts == []


def test_the_post_budget_holds_back_the_early_innings(x_watcher, monkeypatch):
    from mlb_pipeline.livecards import xthread
    monkeypatch.setattr(xthread, "MAX_POSTS_PER_GAME", 15)
    watcher, posts, _ = x_watcher
    xthread.save(watcher.game_pk, {"root": "1", "last": "2",
                                   "posts": [{"idx": i} for i in range(xthread.budget(1))]})
    watcher.handle(_x_feed(9))
    assert posts == []


def test_budget_and_reasons(monkeypatch):
    from mlb_pipeline.livecards import xthread
    assert xthread.budget(9) >= 10 ** 6                      # no cap by default
    monkeypatch.setattr(xthread, "MAX_POSTS_PER_GAME", 15)
    assert xthread.budget(1) == 3 and xthread.budget(5) == 10 and xthread.budget(9) == 15
    # The late innings keep a share (2026-10-04): with 12, 3 / 8 / 11 / 12.
    monkeypatch.setattr(xthread, "MAX_POSTS_PER_GAME", 12)
    assert [xthread.budget(i) for i in (1, 5, 7, 8, 9, 11)] == [3, 8, 11, 12, 12, 12]
    feed = {"liveData": {"linescore": {"teams": {"away": {"runs": 2}, "home": {"runs": 3}},
                                       "offense": {}},
                         "plays": {"currentPlay": {"about": {"inning": 8}}}}}
    assert xthread.reasons(feed, idx=40, tto=1, starter=False, plan_edge=None) == ["late and close"]
    assert "3rd look at the starter" in xthread.reasons(feed, idx=40, tto=3, starter=True, plan_edge=None)
    assert "big plan edge" in xthread.reasons(feed, idx=40, tto=1, starter=False, plan_edge=9.0)
    feed["liveData"]["plays"]["currentPlay"]["about"]["inning"] = 3
    assert xthread.reasons(feed, idx=12, tto=1, starter=True, plan_edge=2.0) == []


def test_series_label_reads_the_schedule():
    from mlb_pipeline.livecards import xthread
    sched = {"dates": [{"games": [{"seriesDescription": "Wild Card", "seriesGameNumber": 3}]}]}
    assert xthread.series_label(1, "F", get=lambda pk: sched) == "Wild Card · Game 3"
    assert xthread.series_label(1, "F", get=lambda pk: {}) == "Wild Card Series"
    assert xthread.series_label(1, "R", get=lambda pk: {}) == ""


def test_can_post_reads_the_lock_off_how_x_refuses_an_empty_post(monkeypatch):
    from mlb_pipeline.livecards import xpost
    monkeypatch.setattr(xpost, "_bearer", lambda path=None: {})

    def refuse(code, body):
        def call(*a, **k):
            raise xpost.XError("POST https://api.x.com/2/tweets -> HTTP %d: %s" % (code, body))
        return call
    monkeypatch.setattr(xpost, "_call", refuse(400, '{"title":"Invalid Request"}'))
    assert xpost.can_post()[0] is True
    monkeypatch.setattr(xpost, "_call", refuse(403, '{"detail":"Your account is not permitted"}'))
    assert xpost.can_post() == (False, '{"detail":"Your account is not permitted"}')
    monkeypatch.setattr(xpost, "_call", refuse(503, "down"))
    assert xpost.can_post()[0] is None

# ---- video, recap ------------------------------------------------------------

def test_a_video_card_posts_its_media_and_a_failed_one_falls_back(x_watcher, monkeypatch):
    from mlb_pipeline.livecards import video, xpost
    monkeypatch.setattr(config, "CARDS_X_FEATURE", False)
    monkeypatch.setattr(config, "CARDS_X_THREAD", False)      # about video, not the thread
    watcher, posts, _ = x_watcher
    monkeypatch.setattr(config, "CARDS_X_VIDEO", True)
    monkeypatch.setattr(video, "build", lambda *a, **k: watcher.work_dir / "v.mp4")
    monkeypatch.setattr(xpost, "upload_video", lambda mp4: "m42")
    watcher.handle(_x_feed(0))
    assert watcher.post_kw[-1]["media_ids"] == ["m42"]

    def broken(mp4):
        raise xpost.XError("HTTP 400: bad video")
    monkeypatch.setattr(xpost, "upload_video", broken)
    watcher.handle(_x_feed(1))
    assert "media_ids" not in watcher.post_kw[-1]          # the still went instead
    assert len(posts) == 1 and len(watcher.post_kw) == 2    # video card, still card


def _pitch_event(code, call, px, pz, top=3.4, bot=1.6):
    return {"isPitch": True, "details": {"type": {"code": code}, "code": call},
            "pitchData": {"coordinates": {"pX": px, "pZ": pz},
                          "strikeZoneTop": top, "strikeZoneBottom": bot}}


def test_a_plan_plays_out_on_a_strikeout_or_a_whiff_in_its_spot():
    from mlb_pipeline.livecards import recap, zones
    entry = {"idx": 3, "pitcher": 9, "plan": {"type": "FC", "cell": zones.cell_at(0.9, 0.1),
                                              "pitch": "Cutter", "location": "low and away"}}
    in_spot = _pitch_event("FC", "S", 0.9 * 0.83, 1.6 + 0.1 * 1.8)
    elsewhere = _pitch_event("FC", "S", -0.9 * 0.83, 1.6 + 0.9 * 1.8)

    def play(events, result="field_out"):
        return {"about": {"atBatIndex": 3, "inning": 5}, "playEvents": events,
                "result": {"eventType": result},
                "matchup": {"pitcher": {"id": 9, "fullName": "Max Fried"},
                            "batter": {"id": 1, "fullName": "Trevor Story"}}}
    assert recap.judge(entry, play([in_spot])) == "whiff"
    assert recap.judge(entry, play([elsewhere])) is None
    assert recap.judge(entry, play([elsewhere], "strikeout")) == "K"
    assert recap.judge(entry, play([_pitch_event("FF", "C", 0, 2.5)], "strikeout")) is None


def test_the_recap_counts_misses_and_quotes_the_best_call():
    from mlb_pipeline.livecards import recap, zones
    plan = {"type": "FC", "cell": "Z00", "pitch": "Cutter", "location": "low and away"}
    state = {"posts": [{"idx": 1, "id": "11", "pitcher": 9, "plan": plan},
                       {"idx": 2, "id": "22", "pitcher": 9, "plan": plan},
                       {"idx": 3, "id": "33", "pitcher": 9, "plan": None},
                       {"idx": 4, "id": "44", "pitcher": 9, "plan": plan}]}

    def play(i, result, events, pitcher=9):
        return {"about": {"atBatIndex": i, "inning": i}, "playEvents": events,
                "result": {"eventType": result},
                "matchup": {"pitcher": {"id": pitcher, "fullName": "Max Fried"},
                            "batter": {"id": 1, "fullName": "Trevor Story"}}}
    feed = {"liveData": {"plays": {"allPlays": [
        play(1, "strikeout", [_pitch_event("FC", "S", 0, 2.5)]),
        play(2, "single", [_pitch_event("SI", "X", 0, 2.5)]),
        play(3, "walk", []),
        play(4, "strikeout", [_pitch_event("FC", "S", 0, 2.5)], pitcher=8),  # relieved: moot
    ]}}}
    s = recap.summarise(state, feed)
    assert (s["plans"], s["played"]) == (2, 1) and s["best"][0]["id"] == "11"
    assert recap.recap_text(s) == ("Pitch plans tonight: 1 of 2 played out.\n\n"
                                   "Called it: Fried struck out Story with the cutter.")


def test_the_watcher_posts_the_recap_once_at_the_final_out(x_watcher, monkeypatch):
    from mlb_pipeline.livecards import recap, xthread
    watcher, posts, _ = x_watcher
    watcher.x_ready = True
    xthread.save(watcher.game_pk, {"root": "1", "last": "5", "posts": [{"idx": 0, "id": "5"}]})
    watcher._recap({})                                   # off by default: nothing
    assert watcher.post_kw == []
    monkeypatch.setattr(config, "CARDS_X_RECAP", True)
    monkeypatch.setattr(recap, "summarise", lambda state, feed: {
        "plans": 1, "played": 1, "best": ({"id": "5"}, {}, "K")})
    monkeypatch.setattr(recap, "recap_text", lambda s: "Pitch plans tonight: 1 of 1 played out.")
    watcher._recap({})
    watcher._recap({})
    assert watcher.openers == ["Pitch plans tonight: 1 of 1 played out."]
    assert watcher.post_kw[-1] == {"quote_of": "5"}


def test_upload_video_runs_the_chunked_flow(monkeypatch, tmp_path):
    from mlb_pipeline.livecards import xpost
    mp4 = tmp_path / "c.mp4"
    mp4.write_bytes(b"x" * 10)
    monkeypatch.setattr(xpost, "_bearer", lambda path=None: {})
    seen = []

    def call(method, url, **k):
        seen.append((method, url.split("api.x.com")[-1]))
        if url.endswith("/initialize"):
            return {"data": {"id": "77"}}
        if url.endswith("/finalize"):
            return {"data": {"processing_info": {"state": "pending", "check_after_secs": 1}}}
        if "STATUS" in url:
            return {"data": {"processing_info": {"state": "succeeded"}}}
        return {}
    monkeypatch.setattr(xpost, "_call", call)
    assert xpost.upload_video(mp4, sleep=lambda s: None) == "77"
    assert [u for _, u in seen] == ["/2/media/upload/initialize", "/2/media/upload/77/append",
                                    "/2/media/upload/77/finalize",
                                    "/2/media/upload?command=STATUS&media_id=77"]


def test_encode_makes_an_mp4(tmp_path):
    pytest.importorskip("imageio_ffmpeg")
    import struct, zlib
    from mlb_pipeline.livecards import video

    def png(path, shade):
        raw = b"".join(b"\x00" + bytes([shade, 40, 90]) * 16 for _ in range(9))
        def chunk(t, d):
            return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
        path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 16, 9, 8, 2, 0, 0, 0))
                         + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
        return path
    frames = [png(tmp_path / ("f%d.png" % i), 60 * i) for i in range(3)]
    out = video.encode([(f, 0.5) for f in frames], tmp_path / "card.mp4")
    assert out and out.stat().st_size > 0


def test_the_video_traces_every_pitch_over_a_second_and_a_half():
    from mlb_pipeline.livecards import video
    tl = video.timeline()
    assert tl[0] == (0.0, 0.0, video.FIRST_HOLD)               # the bare zone
    trace = [f for f in tl if 0 < f[0] < 1 or (f[0] == 1 and f[1] == 0)]
    assert len(trace) == round(video.TRACE_SECONDS * video.FPS)
    assert [f[0] for f in trace] == sorted(f[0] for f in trace)   # only ever forward
    assert tl[-1] == (1.0, 1.0, video.LAST_HOLD)                # tags in, held
    assert abs(sum(f[2] for f in tl) - (video.FIRST_HOLD + video.TRACE_SECONDS
                                         + video.TAG_SECONDS - 1 / video.FPS
                                         + video.LAST_HOLD)) < 0.01


def test_with_the_feature_off_every_at_bat_is_its_own_post(x_watcher, monkeypatch):
    """The 2026-10-01 layout, still one switch away: no thread, every card
    standalone - only the no-story rule applies."""
    monkeypatch.setattr(config, "CARDS_X_THREAD", False)
    watcher, posts, _ = x_watcher
    quiet = _x_feed(5)
    quiet["liveData"]["linescore"]["offense"] = {}            # nothing going on
    watcher.handle(_x_feed(0))
    watcher.handle(quiet)
    assert len(posts) == 2 and watcher.openers == []
    assert all(not k.get("reply_to") for k in watcher.post_kw)


def test_by_default_every_at_bat_goes_in_the_thread_and_a_few_also_go_out_on_top(x_watcher):
    """2026-10-03: the thread is the record, featured quotes are the reach."""
    watcher, posts, _ = x_watcher
    quiet = _x_feed(5)
    quiet["liveData"]["linescore"]["offense"] = {}            # nothing going on
    watcher.handle(_x_feed(0))                                # runner on 2nd, 2-1 game
    watcher.handle(quiet)
    cards = [k for k in watcher.post_kw if k.get("reply_to")]
    quotes = [k for k in watcher.post_kw if k.get("quote_of")]
    assert len(cards) == 2                                    # both in the thread
    assert len(quotes) == 1                                   # only the one with a reason
    assert any(" · runners in scoring position\n" in t for t in watcher.openers)


def test_a_multi_line_read_survives_the_notification_header(tmp_path, monkeypatch):
    """THE LOOK is several lines; a raw newline in a header is refused by
    urllib ("Invalid header value") and dropped nine cards on 2026-10-01."""
    import base64
    sent = {}
    monkeypatch.setattr(notify, "_request", lambda url, data, headers, timeout=45:
                        sent.update(headers) or (200, b""))
    png = tmp_path / "card.png"
    png.write_bytes(b"x")
    read = "Holmes: cutter for strikes\nMarsh wants: the ball low over the middle"
    notify.push_png(png, "Marsh vs Holmes", read, topic="t")
    header = sent["Message"]
    assert "\n" not in header and header.startswith("=?UTF-8?B?")
    assert base64.b64decode(header[10:-2]).decode("utf-8") == read


def test_the_watcher_posts_the_writers_text_and_falls_back_to_the_advice(watcher, monkeypatch):
    from mlb_pipeline.livecards import writer
    monkeypatch.setattr(config, "CARDS_WRITER", "claude")
    monkeypatch.setattr(writer, "write_advice", lambda *a, **k: ("Written by Claude.", "claude"))
    assert _pushed(watcher, monkeypatch)["body"] == "Written by Claude."

    monkeypatch.setattr(writer, "write_advice", lambda *a, **k: (None, "fallback:no_key"))
    watcher.sent.clear(); watcher.seen.clear(); watcher.recent_posts.clear()
    body = _pushed(watcher, monkeypatch)["body"]
    assert body and body != "Written by Claude."          # the derived advice went out instead



# --- featured posts (2026-10-03) ---------------------------------------------

def _score(away, home):
    return {"liveData": {"linescore": {"teams": {"away": {"runs": away}, "home": {"runs": home}}}}}


def test_featured_takes_the_most_telling_reason():
    from mlb_pipeline.livecards import xthread
    why = ["runners in scoring position", "late and close"]
    assert xthread.featured(_score(2, 1), why, 40, 8, {}) == "late and close"


def test_scoring_position_in_a_rout_is_not_featured():
    from mlb_pipeline.livecards import xthread
    assert xthread.featured(_score(9, 1), ["runners in scoring position"], 20, 5, {}) is None
    assert xthread.featured(_score(3, 1), ["runners in scoring position"], 20, 5, {}) ==         "runners in scoring position"


def test_featured_is_paced_by_inning_spaced_and_capped():
    from mlb_pipeline.livecards import xthread
    why = ["big plan edge"]
    two_in_the_1st = {"featured": [{"idx": 0}, {"idx": 4}]}
    assert xthread.featured(_score(0, 0), why, 9, 1, two_in_the_1st) is None     # pace
    assert xthread.featured(_score(0, 0), why, 6, 5, {"featured": [{"idx": 5}]}) is None  # gap
    assert xthread.featured(_score(0, 0), ["late and close"], 6, 8,
                            {"featured": [{"idx": 5}]}) == "late and close"   # gap waived
    full = {"featured": [{"idx": i * 5} for i in range(xthread.MAX_FEATURED_PER_GAME)]}
    assert xthread.featured(_score(0, 0), ["late and close"], 99, 9, full) is None


def test_feature_text_leads_with_the_names_and_carries_the_club_tag():
    from mlb_pipeline.livecards import xthread
    read = "Holmes: cutter for strikes, slider below the zone to chase\nHarper wants: the cutter"
    text = xthread.feature_text("late and close", "Harper", "Holmes", read, "#Phillies")
    assert text.splitlines() == ["Harper vs Holmes · late and close",
                                 "Holmes: cutter for strikes, slider below the zone to chase",
                                 "#Phillies"]
    assert text != read


def test_the_tag_is_a_posting_clubs_own():
    from mlb_pipeline.livecards import xthread
    assert xthread.team_tag(144, 119) == "#Dodgers"          # Braves hitter, Dodgers arm
    assert xthread.team_tag(144, 999) == ""                    # no posting club involved


def test_called_it_names_only_what_the_card_said_and_what_happened():
    from mlb_pipeline.livecards import xthread
    posted = ("Bot 6th · ...\n\nHolmes: make him chase the slider below the zone.\n"
              "Harper: lay off it.")
    text = xthread.called_text("Harper", "Holmes",
                               {"pitch": "Slider", "location": "below the zone"}, "#Yankees",
                               posted=posted)
    assert text == ("Called it. The card had Holmes chasing with the slider below the zone.\n"
                    "Harper struck out on the slider.\n#Yankees")
    # 2026-10-08: a Called It for a pitch the post never named.
    assert xthread.called_text("Hays", "Megill",
                               {"pitch": "Knuckle Curve", "location": "below the zone"},
                               posted="Megill: work the 4-seam middle-middle.") is None


def _finished(idx, pitcher, last_code, event="strikeout"):
    return {"about": {"atBatIndex": idx, "isComplete": True},
            "matchup": {"pitcher": {"id": pitcher}},
            "result": {"eventType": event},
            "playEvents": [{"isPitch": True, "details": {"type": {"code": last_code}, "code": "S"},
                            "pitchData": {}}]}


def test_a_strikeout_on_the_named_chase_pitch_is_called_once(x_watcher, monkeypatch):
    from mlb_pipeline.livecards import xpost, xthread
    watcher, posts, _ = x_watcher
    watcher.x_ready = True             # set live by the first post's account check
    xthread.save(watcher.game_pk, {"root": "1", "last": "5", "posts": [
        {"idx": 3, "id": "50", "batter": BATTER, "pitcher": PITCHER,
         "text": "Núñez: make him chase the slider below the zone.",
         "chase": {"pitch": "Slider", "type": "SL", "cell": "DN", "location": "below the zone"}},
        {"idx": 4, "id": "51", "batter": BATTER, "pitcher": PITCHER,
         "text": "Núñez: make him chase the slider below the zone.",
         "chase": {"pitch": "Slider", "type": "SL", "cell": "DN", "location": "below the zone"}}]})
    feed = {"liveData": {"plays": {"allPlays": [_finished(3, PITCHER, "SL"),        # K on the slider
                                                _finished(4, PITCHER, "FF")]}}}     # K on a fastball
    watcher._called_it(feed)
    watcher._called_it(feed)                                   # judged once, not twice
    quotes = [k for k in watcher.post_kw if k.get("quote_of")]
    assert [q["quote_of"] for q in quotes] == ["50"]
    assert xthread.load(watcher.game_pk)["judged"] == [3, 4]


def test_latency_reads_the_feeds_own_clock():
    import datetime as dt
    from mlb_pipeline.livecards import watch
    start = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=30)).isoformat()
    feed = {"liveData": {"plays": {"currentPlay": {"about": {"startTime": start}}}}}
    assert watch._latency(feed) in (" +29s", " +30s", " +31s")
    assert watch._latency({}) == ""



def test_a_plan_edge_feature_says_what_the_edge_is():
    from mlb_pipeline.livecards import xthread
    plan = {"pitch": "Cutter", "location": "low and away",
            "batter_there": {"his_whiff_pct_per_swing": 34.2, "league_whiff_pct_per_swing": 21.8}}
    text = xthread.feature_text("big plan edge", "Muncy", "Dodd", "Dodd: sinker up\nMuncy wants",
                                "#Dodgers", plan=plan)
    assert text.splitlines() == ["Muncy vs Dodd \u00b7 the matchup to watch",
                                 "Dodd's cutter low and away: Muncy whiffs 34% there (lg 22%)",
                                 "#Dodgers"]
    assert "plan edge" not in text


def test_the_third_look_is_said_in_plain_words():
    from mlb_pipeline.livecards import xthread
    text = xthread.feature_text("3rd look at the starter", "Olson", "Skubal", "Skubal: x")
    assert text.startswith("Olson vs Skubal \u00b7 3rd time facing Skubal\n")



# --- big moments (2026-10-03) ----------------------------------------------------

def _hr_play(idx, pitcher, code="FC", desc="Cutter", rbi=2, away=0, home=2, half="bottom",
             event="home_run", event_name="Home Run"):
    return {"about": {"atBatIndex": idx, "isComplete": True, "halfInning": half},
            "matchup": {"pitcher": {"id": pitcher}},
            "result": {"eventType": event, "event": event_name, "rbi": rbi,
                       "awayScore": away, "homeScore": home},
            "playEvents": [{"isPitch": True, "details": {"type": {"code": code, "description": desc}}}]}


def test_moment_kinds():
    from mlb_pipeline.livecards import xthread
    assert xthread.moment(_hr_play(1, 9), (0, 0)) == "homer"
    single = _hr_play(1, 9, event="single", event_name="Single", away=0, home=1)
    assert xthread.moment(single, (0, 0)) == "go-ahead"
    tie = _hr_play(1, 9, event="double", event_name="Double", away=2, home=2)
    assert xthread.moment(tie, (2, 1)) == "tie"
    padding = _hr_play(1, 9, event="single", event_name="Single", away=0, home=5)
    assert xthread.moment(padding, (0, 4)) is None                 # already ahead


def test_moment_text_ties_the_result_to_what_the_post_said():
    from mlb_pipeline.livecards import xthread
    entry = {"look": {"pitch": "Cutter", "type": "FC", "location": "thigh-high away"},
             "text": "Mederos: work the slider low.\nHernández: hunt the cutter thigh-high away."}
    text = xthread.moment_text("homer", _hr_play(26, 9), entry, "Hernández", "Mederos",
                               "ATL", "LAD", "#Dodgers")
    assert text.splitlines() == [
        "Hernández hits a 2-run homer off Mederos. ATL 0 – LAD 2.",
        "The card had him hunting the cutter thigh-high away. That's the pitch he hit.",
        "#Dodgers"]
    other = xthread.moment_text("homer", _hr_play(26, 9, code="SL", desc="Slider"), entry,
                                "Hernández", "Mederos", "ATL", "LAD")
    assert other.splitlines()[1] == "It came on a slider."
    # The pitch matched, but the post never told him to hunt it: no claim.
    unsaid = dict(entry, text="Hernández: lay off pitches above the zone.")
    assert "card" not in xthread.moment_text("homer", _hr_play(26, 9), unsaid, "Hernández",
                                             "Mederos", "ATL", "LAD")


def test_a_go_ahead_hit_is_quoted_only_when_the_post_had_it():
    from mlb_pipeline.livecards import xthread
    entry = {"look": {"pitch": "Sinker", "type": "SI", "location": "middle-middle"},
             "text": "Lowe: hunt the sinker middle-middle (.404 xBA, lg .353)."}
    fc = _hr_play(3, 9, code="SI", desc="Sinker", event="fielders_choice",
                  event_name="Fielders Choice", away=0, home=2)
    # A fielder's choice is not a ball he "hit" to plan; and it was "fielded" once.
    assert xthread.moment_text("go-ahead", fc, entry, "Lowe", "Newcomb", "CWS", "CLE") is None
    single = _hr_play(3, 9, code="SI", desc="Sinker", event="single", event_name="Single",
                      away=0, home=2)
    text = xthread.moment_text("go-ahead", single, entry, "Lowe", "Newcomb", "CWS", "CLE")
    assert text.splitlines()[0] == "Lowe singles off Newcomb and CLE takes the lead. CWS 0 – CLE 2."
    walk = _hr_play(3, 9, code="SI", event="walk", event_name="Walk", half="top", away=1, home=0)
    walk["about"]["inning"] = 3
    assert xthread.moment_text("go-ahead", walk, entry, "Murakami", "Messick", "CWS", "CLE") is None
    assert xthread.EVENT_VERBS["walk"] == "walks"     # never "walked off" for a walk in the 3rd
    off = _hr_play(3, 9, code="SI", desc="Sinker", event="single", event_name="Single",
                   away=2, home=3)
    off["about"]["inning"] = 9
    assert "walks it off" in xthread.moment_text("go-ahead", off, entry, "Lowe", "Hader",
                                                 "CWS", "CLE")


def test_a_homer_on_a_posted_card_is_quoted_once(x_watcher):
    from mlb_pipeline.livecards import xthread
    watcher, posts, _ = x_watcher
    watcher.x_ready = True
    xthread.save(watcher.game_pk, {"root": "1", "last": "5", "posts": [
        {"idx": 26, "id": "60", "batter": BATTER, "pitcher": PITCHER,
         "look": {"pitch": "Cutter", "type": "FC", "location": "thigh-high away"}}]})
    feed = {"gameData": {"teams": {"away": {"abbreviation": "ATL"}, "home": {"abbreviation": "LAD"}}},
            "liveData": {"plays": {"allPlays": [_hr_play(26, PITCHER)]}}}
    watcher._big_moments(feed)
    watcher._big_moments(feed)
    quotes = [k for k in watcher.post_kw if k.get("quote_of")]
    assert [q["quote_of"] for q in quotes] == ["60"]
    assert xthread.load(watcher.game_pk)["moments"][0]["kind"] == "homer"


# --- on time (2026-10-03) ------------------------------------------------------

def test_thread_cards_post_the_still_and_the_video_rides_on_the_feature(x_watcher, monkeypatch):
    """The video took ~16s; no thread card waits for it. A featured at-bat's
    video goes on its quote, after the still is already up."""
    from mlb_pipeline.livecards import video, xpost
    watcher, posts, _ = x_watcher
    monkeypatch.setattr(config, "CARDS_X_VIDEO", True)
    built = []
    monkeypatch.setattr(video, "build", lambda *a, **k: built.append(1) or watcher.work_dir / "v.mp4")
    monkeypatch.setattr(xpost, "upload_video", lambda mp4: "m42")
    quiet = _x_feed(5)
    quiet["liveData"]["linescore"]["offense"] = {}            # nothing going on: not featured
    watcher.handle(quiet)
    card = [k for k in watcher.post_kw if k.get("reply_to")][-1]
    assert "media_ids" not in card and built == []            # the still, at once
    watcher.handle(_x_feed(9))                                # runner on 2nd, 2-1: featured
    card = [k for k in watcher.post_kw if k.get("reply_to")][-1]
    quote = [k for k in watcher.post_kw if k.get("quote_of")][-1]
    assert "media_ids" not in card                            # still the still
    assert quote.get("media_ids") == ["m42"] and built == [1]


def test_a_feature_quote_refused_with_video_goes_out_without_it(x_watcher, monkeypatch):
    from mlb_pipeline.livecards import video, xpost
    watcher, posts, _ = x_watcher
    monkeypatch.setattr(config, "CARDS_X_VIDEO", True)
    monkeypatch.setattr(video, "build", lambda *a, **k: watcher.work_dir / "v.mp4")
    monkeypatch.setattr(xpost, "upload_video", lambda mp4: "m42")
    real = xpost.post

    def picky(text, png=None, *a, **k):
        if k.get("quote_of") and k.get("media_ids"):
            raise xpost.XError("media not allowed on a quote")
        return real(text, png, *a, **k)
    monkeypatch.setattr(xpost, "post", picky)
    watcher.handle(_x_feed(9))
    quote = [k for k in watcher.post_kw if k.get("quote_of")][-1]
    assert not quote.get("media_ids")


def test_the_watcher_polls_every_three_seconds():
    from mlb_pipeline.livecards import watch
    assert watch.POLL_SECONDS == 3


# --- up next: the card for the next at-bat, built when this one ends -----------

def _person(pid, name="X"):
    return {"id": pid, "fullName": name}


def _in_progress(idx, outs=1, batter=BATTER, pitcher=OTHER_PITCHER,
                 on_deck=BATTER, due_pitcher=PITCHER, half="top", inning=3,
                 bases=None):
    feed = _x_feed(idx)
    cur = feed["liveData"]["plays"]["currentPlay"]
    cur["matchup"] = {"batter": _person(batter), "pitcher": _person(pitcher)}
    cur["about"].update({"halfInning": half, "inning": inning, "isComplete": False,
                         "startTime": "2026-10-04T23:00:00Z"})
    cur["count"] = {"outs": outs}
    feed["liveData"]["linescore"]["offense"] = dict(
        bases or {}, onDeck=_person(on_deck), pitcher=_person(PITCHER, "Their arm"))
    feed["liveData"]["linescore"]["defense"] = {
        "pitcher": _person(due_pitcher), "batter": _person(BATTER, "Their leadoff")}
    return feed


def _completed(feed, outs, runners=(), away=2, home=1):
    import copy
    done = copy.deepcopy(feed)
    cur = done["liveData"]["plays"]["currentPlay"]
    cur["about"].update({"isComplete": True, "endTime": "2026-10-04T23:02:00Z"})
    cur["count"] = {"outs": outs}
    cur["result"] = {"awayScore": away, "homeScore": home}
    cur["runners"] = list(runners)
    done["liveData"]["plays"]["allPlays"] = [cur]
    return done


def _move(rid, start, end, out=False):
    return {"details": {"runner": {"id": rid}},
            "movement": {"start": start, "end": end, "isOut": out}}


def test_next_at_bat_mid_inning_moves_the_runners_and_keeps_the_half():
    from mlb_pipeline.livecards.watch import game_situation, next_at_bat
    feed = _in_progress(4, bases={"second": _person(7)})
    upnext = {"after": 4, "same": (_person(BATTER), _person(PITCHER)),
              "next": (_person(5), _person(6)), "bases": {"second": _person(7)}}
    # A single: the batter to 1st, the runner from 2nd to 3rd, a run in.
    v = next_at_bat(_completed(feed, 1, [_move(OTHER_PITCHER, None, "1B"),
                                         _move(7, "2B", "3B")], away=3), upnext)
    cur = v["liveData"]["plays"]["currentPlay"]
    assert cur["about"]["atBatIndex"] == 5 and cur["about"]["halfInning"] == "top"
    assert cur["about"]["startTime"] == "2026-10-04T23:02:00Z"   # latency from the last end
    assert cur["matchup"]["batter"]["id"] == BATTER and cur["count"]["outs"] == 1
    assert game_situation(v) == "BAL 3 – NYY 1 · 1 out · runners on 1st & 3rd"


def test_a_runner_thrown_out_leaves_the_bases():
    from mlb_pipeline.livecards.watch import game_situation, next_at_bat
    feed = _in_progress(4, bases={"first": _person(7)})
    upnext = {"after": 4, "same": (_person(BATTER), _person(PITCHER)),
              "next": (_person(5), _person(6)), "bases": {"first": _person(7)}}
    # Fielder's choice: the runner out at 2nd, the batter safe at 1st.
    v = next_at_bat(_completed(feed, 2, [_move(7, "1B", None, out=True),
                                         _move(OTHER_PITCHER, None, "1B")]), upnext)
    assert game_situation(v).endswith("2 outs · runner on 1st")


def test_next_at_bat_after_a_third_out_turns_the_half_over():
    from mlb_pipeline.livecards.watch import game_situation, next_at_bat
    feed = _in_progress(4, outs=2, bases={"first": _person(7)})
    upnext = {"after": 4, "same": (_person(1), _person(2)),
              "next": (_person(BATTER), _person(PITCHER)), "bases": {"first": _person(7)}}
    v = next_at_bat(_completed(feed, 3), upnext)
    cur = v["liveData"]["plays"]["currentPlay"]
    assert (cur["about"]["halfInning"], cur["about"]["inning"]) == ("bottom", 3)
    assert cur["matchup"]["batter"]["id"] == BATTER
    assert game_situation(v) == "BAL 2 – NYY 1 · no outs · bases empty"
    bottom = _in_progress(4, outs=2, half="bottom", inning=3)
    about = next_at_bat(_completed(bottom, 3), upnext)["liveData"]["plays"]["currentPlay"]["about"]
    assert (about["halfInning"], about["inning"]) == ("top", 4)


@pytest.mark.parametrize("half,inning,outs,away,home", [
    ("bottom", 9, 1, 2, 3),     # walk-off
    ("top", 9, 3, 1, 2),        # the home club leads after the top of the 9th
    ("bottom", 10, 3, 4, 3),    # the visitors hold on in extras
])
def test_no_next_at_bat_when_the_game_is_over(half, inning, outs, away, home):
    from mlb_pipeline.livecards.watch import next_at_bat
    feed = _in_progress(60, outs=min(outs, 2), half=half, inning=inning)
    upnext = {"after": 60, "same": (_person(1), _person(2)), "next": (_person(3), _person(4))}
    assert next_at_bat(_completed(feed, outs, away=away, home=home), upnext) is None


def _first_card(watcher, outs=1):
    live = _in_progress(4, outs=outs)
    watcher.handle(live)                                      # ab4's own card
    watcher._up_next(live)                                    # due-up read during it
    return live


def test_up_next_posts_when_the_at_bat_ends_and_not_again_when_it_begins(x_watcher):
    watcher, posts, _ = x_watcher
    live = _first_card(watcher)
    assert len(posts) == 1
    watcher._up_next(_completed(live, 1))                     # ab4 ends: ab5's card now
    assert len(posts) == 2 and watcher.batter_of[5] == BATTER
    assert watcher.handle(_in_progress(5, pitcher=PITCHER)) is False   # already out
    watcher._up_next(_completed(live, 1))                     # a second sighting: nothing
    assert len(posts) == 2


def test_up_next_card_is_corrected_when_a_reliever_comes_in(x_watcher):
    watcher, posts, _ = x_watcher
    live = _first_card(watcher)
    watcher._up_next(_completed(live, 1))
    assert watcher.handle(_in_progress(5, pitcher=OTHER_PITCHER)) is True
    assert len(posts) == 3


def test_up_next_card_is_corrected_for_a_pinch_hitter(x_watcher):
    watcher, posts, _ = x_watcher
    live = _first_card(watcher)
    watcher._up_next(_completed(live, 1))
    watcher.batter_of[5] = 999                                # as if built for someone else
    assert watcher.handle(_in_progress(5, pitcher=PITCHER)) is True
    assert len(posts) == 3


def test_a_third_out_card_is_held_until_the_half_confirms_it(x_watcher):
    watcher, posts, _ = x_watcher
    live = _first_card(watcher, outs=2)
    watcher._up_next(_completed(live, 3))
    assert len(posts) == 1 and 5 in watcher.held             # built, not posted
    begins = _in_progress(5, pitcher=PITCHER, half="bottom")
    assert watcher.handle(begins) is True and len(posts) == 2
    assert watcher.handle(begins) is False and len(posts) == 2


def test_a_held_card_is_dropped_when_a_new_arm_starts_the_half(x_watcher):
    watcher, posts, _ = x_watcher
    live = _first_card(watcher, outs=2)
    watcher._up_next(_completed(live, 3))
    begins = _in_progress(5, pitcher=OTHER_PITCHER, half="bottom")
    assert watcher.handle(begins) is True
    assert len(posts) == 2 and not watcher.held               # only the right card went out


def test_up_next_can_be_turned_off(x_watcher, monkeypatch):
    watcher, posts, _ = x_watcher
    monkeypatch.setattr(config, "CARDS_UP_NEXT", False)
    live = _first_card(watcher)
    watcher._up_next(_completed(live, 1))
    assert len(posts) == 1


def test_latency_also_reads_from_the_previous_at_bats_end():
    import datetime as dt
    from mlb_pipeline.livecards import watch
    now = dt.datetime.now(dt.timezone.utc)
    feed = {"liveData": {"plays": {
        "currentPlay": {"about": {"atBatIndex": 5,
                                  "startTime": (now - dt.timedelta(seconds=3)).isoformat()}},
        "allPlays": [{"about": {"atBatIndex": 4,
                                "endTime": (now - dt.timedelta(seconds=15)).isoformat()}}]}}}
    text = watch._latency(feed)
    assert text.startswith(" +") and "(prev end +1" in text



# --- the post around the advice (2026-10-03) ----------------------------------

def test_the_hook_names_the_stakes_only_when_the_state_has_them():
    head = widecard.post_head({"outs": 2, "bases": ["1B"], "lead": -2, "inning": 8},
                              "bottom", 8, "NYY 3 \u2013 TB 4 \u00b7 2 outs \u00b7 runner on 1st")
    assert head == ("\U0001F6A8 Tying run at the plate \u00b7 Bot 8th \u00b7 "
                    "NYY 3 \u2013 TB 4 \u00b7 2 outs \u00b7 runner on 1st")
    quiet = widecard.post_head({"outs": 0, "bases": [], "lead": 3, "inning": 2},
                               "top", 2, "NYY 3 \u2013 TB 0 \u00b7 no outs \u00b7 bases empty")
    assert quiet.startswith("Top 2nd \u00b7 ")
    loaded = widecard.post_head({"outs": 1, "bases": ["1B", "2B", "3B"], "lead": 0, "inning": 3},
                                "top", 3, "A 1 \u2013 B 1 \u00b7 1 out \u00b7 bases loaded")
    assert loaded.count("oaded") == 1


def test_the_post_ends_with_the_tag_and_no_question():
    head = "Bot 2nd \u00b7 NYY 3 \u2013 TB 0 \u00b7 no outs \u00b7 bases empty"
    read = "Cole: go for the strikeout with the slider.\nJudge: lay off the slider below the zone."
    text = widecard.advice_post(head, read, "#Yankees")
    assert text.endswith(read + "\n\n#Yankees") and "?" not in text
    assert widecard.advice_post(head, read, "").endswith(read)


def test_the_post_fits_and_drops_tonight_first():
    head = ("\U0001F525 Runner 90 feet away \u00b7 Bot 8th \u00b7 NYY 3 \u2013 TB 4 "
            "\u00b7 1 out \u00b7 runner on 3rd")
    ask = "#Yankees"
    read = "x" * widecard.advice_room(head, ask)
    text = widecard.advice_post(head, read, ask, "Tonight vs Cole: K, 1B")
    assert len(text) <= widecard.POST_MAX_CHARS and "Tonight" not in text
    short = widecard.advice_post(head, "Cole: go.\nJudge: wait.", ask, "Tonight vs Cole: K, 1B")
    assert short.splitlines()[1] == "Tonight vs Cole: K, 1B"



# --- replace a card the game made wrong (2026-10-04) ---------------------------

def test_a_reliever_replaces_the_posted_card_and_the_cap_counts_it_once(x_watcher, monkeypatch):
    from mlb_pipeline.livecards import xpost, xthread
    watcher, posts, _ = x_watcher
    monkeypatch.setattr(config, "CARDS_X_THREAD", False)
    deleted = []
    monkeypatch.setattr(xpost, "delete", lambda pid: deleted.append(pid))
    watcher.handle(_x_feed(5))
    first = xthread.load(watcher.game_pk)["posts"][0]["id"]
    watcher.handle(_x_feed(5, pitcher=OTHER_PITCHER))     # a reliever, same at-bat
    state = xthread.load(watcher.game_pk)
    assert deleted == [first] and len(posts) == 2
    assert [p["pitcher"] for p in state["posts"]] == [OTHER_PITCHER]
    assert state["replaced"][0]["id"] == first


def test_a_failed_delete_still_posts_the_right_card(x_watcher, monkeypatch):
    from mlb_pipeline.livecards import xpost, xthread
    watcher, posts, _ = x_watcher
    monkeypatch.setattr(config, "CARDS_X_THREAD", False)

    def refuse(pid):
        raise xpost.XError("HTTP 403")
    monkeypatch.setattr(xpost, "delete", refuse)
    watcher.handle(_x_feed(5))
    watcher.handle(_x_feed(5, pitcher=OTHER_PITCHER))
    assert len(posts) == 2 and len(xthread.load(watcher.game_pk)["posts"]) == 2


def test_delete_reports_an_unconfirmed_delete(monkeypatch):
    from mlb_pipeline.livecards import xpost
    calls = []
    monkeypatch.setattr(xpost, "_bearer", lambda path=None: {"Authorization": "Bearer x"})
    monkeypatch.setattr(xpost, "_call", lambda m, u, **k: calls.append((m, u)) or {"data": {"deleted": True}})
    xpost.delete("123")
    assert calls == [("DELETE", xpost.API + "/2/tweets/123")]
    monkeypatch.setattr(xpost, "_call", lambda m, u, **k: {"data": {"deleted": False}})
    with pytest.raises(xpost.XError):
        xpost.delete("123")


def test_since_reads_a_feed_timestamp():
    import datetime as dt
    from mlb_pipeline.livecards.watch import _since
    then = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=20)).isoformat()
    assert _since(then) in ("+19s", "+20s", "+21s")
    assert _since(None) == "?" and _since("nonsense") == "?"


def test_no_ntfy_topic_skips_the_push_rather_than_failing(tmp_path, monkeypatch):
    """The topic is a secret kept outside the repo. Unconfigured, a push is
    skipped and says so - it never raises, and never falls back to a name
    baked into the code (the repo is public)."""
    called = []
    monkeypatch.setattr(notify, "_request", lambda *a, **k: called.append(a) or (200, b""))
    monkeypatch.setattr(config, "NTFY_CARD_TOPIC", "")
    png = tmp_path / "card.png"
    png.write_bytes(b"x")
    assert notify.push_png(png, "t", "m") == notify.NO_TOPIC
    assert notify.push_text("t", "m") == notify.NO_TOPIC
    assert called == []


def test_the_ntfy_topic_file_is_read_trimmed_and_a_missing_one_is_empty(tmp_path):
    secret = tmp_path / "ntfy_topic"
    secret.write_text("a-random-name\n", encoding="utf-8")
    assert config._read_secret(secret) == "a-random-name"
    assert config._read_secret(tmp_path / "absent") == ""
