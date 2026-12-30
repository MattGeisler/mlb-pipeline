"""DUE UP: the post in the break between half-innings (2026-10-06)."""
import pytest

from mlb_pipeline import config
from mlb_pipeline.livecards import comment, dueup, widecard, xthread

from test_livecards import BATTER, PITCHER, OTHER_PITCHER, watcher, bundle, x_watcher  # noqa: F401


# ---- the arithmetic -----------------------------------------------------------

@pytest.mark.parametrize("k,deficit,inning,expected", [
    (1, 1, 7, "tying run"),         # down one: the leadoff man ties it
    (2, 1, 7, "go-ahead run"),      # ...and the next man would lead
    (1, 0, 8, "go-ahead run"),      # tied: the leadoff man is the lead run
    (3, 3, 9, "tying run"),
    (1, 2, 7, None),                # down two, the leadoff man is neither
    (1, 1, 6, None),                # before the 7th, no stakes
    (1, -2, 9, None),               # leading
])
def test_stakes(k, deficit, inning, expected):
    assert dueup.stakes(k, deficit, inning) == expected


def test_only_the_7th_on_of_a_close_game_gets_a_post():
    assert dueup.skip_reason("bottom", 9, 2, 5) == "game over"
    assert dueup.skip_reason("bottom", 9, 6, 2).startswith("not close")
    assert dueup.skip_reason("bottom", 9, 4, 2) is None          # home must bat
    assert dueup.skip_reason("top", 8, 9, 1).startswith("not close")
    assert dueup.skip_reason("top", 6, 2, 1) == "before the 7th"
    assert dueup.skip_reason("top", 8, 4, 1) is None
    assert dueup.next_half("top", 7) == ("bottom", 7)
    assert dueup.next_half("bottom", 7) == ("top", 8)


def _plan(whiff, lg, pitch="Slider", loc="low and away"):
    return {"pitch": pitch, "location": loc, "batter_there": {
        "his_whiff_pct_per_swing": whiff, "league_whiff_pct_per_swing": lg}}


def _look(xba, lg, pitch="4-Seam Fastball", loc="up over the middle"):
    return {"pitch": pitch, "location": loc, "batter_there": {
        "his_xba_on_contact": xba, "league_xba_on_contact": lg}}


def test_the_one_thing_is_the_larger_edge_relative_to_league(bundle, monkeypatch):
    data, _ = bundle
    monkeypatch.setattr(widecard, "thin_reason", lambda *a: None)
    # 41 against 30 is +37%; .412 against .330 is +25%: the plan wins.
    monkeypatch.setattr(comment, "pick", lambda payload: (_plan(41.2, 30.0), _look(.412, .330)))
    fact = dueup.key_fact(data, BATTER, PITCHER, 1)
    assert fact["kind"] == "plan"
    assert fact["text"] == "whiffs 41.2% on the slider low and away (lg 30.0%)"
    # A bigger xBA edge (+45%) wins over a small whiff edge (+10%).
    monkeypatch.setattr(comment, "pick", lambda payload: (_plan(35.0, 30.0), _look(.480, .330)))
    fact = dueup.key_fact(data, BATTER, PITCHER, 1)
    assert fact["text"] == ".480 xBA on the 4-seam up over the middle (lg .330)"
    # Under the advice's bars (4 whiff points, .030 of xBA) it is noise.
    monkeypatch.setattr(comment, "pick", lambda payload: (_plan(13.6, 11.3), _look(.349, .327)))
    assert dueup.key_fact(data, BATTER, PITCHER, 1) is None
    monkeypatch.setattr(comment, "pick", lambda payload: (None, None))
    assert dueup.key_fact(data, BATTER, PITCHER, 1) is None


def test_a_thin_matchup_or_no_card_says_nothing(bundle, monkeypatch):
    data, _ = bundle
    monkeypatch.setattr(widecard, "thin_reason", lambda *a: "Ray Kerr has 79 BF")
    assert dueup.key_fact(data, BATTER, PITCHER, 1) is None
    monkeypatch.setattr(widecard, "thin_reason", lambda *a: None)
    assert dueup.key_fact(data, BATTER, OTHER_PITCHER, 1) is None    # no card


def _facts(monkeypatch, by_batter):
    monkeypatch.setattr(dueup, "key_fact", lambda b, batter, p, t: by_batter.get(batter))


def test_lines_name_every_hitter_and_mark_the_biggest_edge(bundle, monkeypatch):
    data, _ = bundle
    _facts(monkeypatch, {BATTER: {"lift": .2, "text": "a"}, 902: {"lift": .5, "text": "b"}})
    entries, watch = dueup.lines_for(data, [BATTER, 901, 902], PITCHER, {}, 1, 8,
                                     names={901: "Colson Montgomery",
                                            902: "Benyamin Montgomery"})
    assert [e["name"] for e in entries] == ["Alonso", "C. Montgomery", "B. Montgomery"]
    assert [e["stakes"] for e in entries] == ["tying run", "go-ahead run", None]
    assert watch == 2
    _facts(monkeypatch, {})
    assert dueup.lines_for(data, [BATTER, 901, 902], PITCHER, {}, 0, 3)[1] is None


def test_a_line_already_posted_is_not_repeated_and_a_leadoff_card_is_not_watched(
        bundle, monkeypatch):
    data, _ = bundle
    _facts(monkeypatch, {BATTER: {"lift": .5, "text": "a"}, 901: {"lift": .3, "text": "b"},
                         902: {"lift": .2, "text": "c"}})
    entries, watch = dueup.lines_for(data, [BATTER, 901, 902], PITCHER, {}, 1, 8,
                                     posted={"b"}, not_watch=[BATTER])
    assert [bool(e["fact"]) for e in entries] == [True, False, True]
    assert watch == 2


def _entries():
    long = "whiffs 41.2% on the knuckle curve below the zone (lg 30.1%)"
    return [{"name": "Alonso", "stakes": "tying run", "fact": {"text": long}},
            {"name": "Soto", "stakes": None, "fact": {"text": long}},
            {"name": "Lindor", "stakes": None, "fact": {"text": long}}]


def test_the_post_reads_as_designed():
    text = dueup.compose(_entries(), 1, "Chris Sale", "bottom", 7, "ATL", 2, "NYM", 1,
                         "#Mets")
    assert text.splitlines()[0] == "Due up vs Sale · Bot 7th · ATL 2 – NYM 1"
    assert "• Alonso, tying run: whiffs 41.2%" in text
    assert "👀 Soto: whiffs" in text
    assert text.endswith("\n\n#Mets")
    assert len(text) <= widecard.POST_MAX_CHARS


def test_too_long_drops_league_figures_then_the_furthest_hitters_watched_last():
    lines = lambda n: dueup.compose(_entries(), 0, "Sale", "top", 3, "ATL", 0, "NYM", 0,
                                    max_chars=n).splitlines()[2:5]
    full = lines(1000)
    assert all("(lg " in line for line in full)
    no_league = lines(len("\n".join(full)) + 40)
    assert not any("(lg " in line for line in no_league) and all(":" in l for l in no_league)
    # Tighter: Lindor (in the hole) goes first, then Soto, the watched
    # Alonso last of all - though he leads off.
    tight = lines(150)
    assert tight[2] == "• Lindor" and tight[0].startswith("👀 Alonso, tying run: ")
    assert dueup.compose(_entries(), 2, "Sale", "top", 3, "ATL", 0, "NYM", 0,
                         max_chars=150).splitlines()[4].startswith("👀 Lindor: ")


# ---- the watcher ----------------------------------------------------------------

DUE = [{"id": BATTER, "fullName": "Pete Alonso"},
       {"id": 901, "fullName": "Juan Soto"},
       {"id": 902, "fullName": "Francisco Lindor"}]


def _third_out(idx=20, inning=7, away_runs=1, home_runs=2, game_type="D", pitcher=PITCHER):
    """The feed as the top of ``inning`` ends: BAL batting at NYY."""
    return {
        "gameData": {"game": {"type": game_type},
                     "teams": {"away": {"id": 110, "abbreviation": "BAL"},
                               "home": {"id": 147, "abbreviation": "NYY"}}},
        "liveData": {
            "linescore": {},
            "plays": {"allPlays": [], "currentPlay": {
                "about": {"atBatIndex": idx, "inning": inning, "halfInning": "top",
                          "isComplete": True},
                "count": {"outs": 3},
                "result": {"awayScore": away_runs, "homeScore": home_runs},
                "matchup": {"batter": {"id": 5}, "pitcher": {"id": 6}}}}}}


def _first_pitch(idx=21, inning=7, pitcher=PITCHER):
    feed = _third_out(idx, inning)
    feed["liveData"]["plays"]["currentPlay"] = {
        "about": {"atBatIndex": idx, "inning": inning, "halfInning": "bottom",
                  "isComplete": False},
        "count": {"outs": 0}, "result": {},
        "matchup": {"batter": {"id": BATTER}, "pitcher": {"id": pitcher}}}
    return feed


@pytest.fixture
def due_watcher(x_watcher, monkeypatch):
    watcher, posts, alerts = x_watcher
    monkeypatch.setattr(config, "CARDS_X_DUE_UP", True)
    monkeypatch.setattr(config, "CARDS_ALL_GAMES", True)      # production's default
    monkeypatch.setattr(widecard, "build_html", lambda *a, **k: "<html></html>")
    _facts(monkeypatch, {BATTER: {"lift": .3, "text": "whiffs 30.0% on the slider low (lg 20.0%)"},
                         902: {"lift": .1, "text": ".400 xBA on the sinker in (lg .350)"}})
    watcher.upnext = {"after": 20, "next": ({"id": BATTER}, {"id": PITCHER}), "due": DUE}
    # A leadoff state below the posting bar: his own card will not go out.
    from mlb_pipeline.livecards import leverage
    monkeypatch.setattr(config, "CARDS_X_SELECT", "leverage")
    monkeypatch.setattr(leverage, "index", lambda *a: 1.0)
    return watcher, posts


def test_a_third_out_posts_the_next_half_once(due_watcher):
    watcher, posts = due_watcher
    watcher._due_up(_third_out())
    watcher._due_up(_third_out())                   # the next poll: no second post
    assert len(posts) == 1
    assert posts[0].splitlines()[0] == "Due up vs Núñez · Bot 7th · BAL 1 – NYY 2"
    assert "👀 Alonso: whiffs 30.0%" in posts[0] and "• Soto" in posts[0]
    assert posts[0].endswith("#Yankees")            # the batting club
    rec = xthread.load(watcher.game_pk)["due_up"][0]
    assert rec["key"] == "bottom|7" and rec["first_idx"] == 21 and rec["watch"] == BATTER
    assert rec["facts"] == ["whiffs 30.0% on the slider low (lg 20.0%)",
                            ".400 xBA on the sinker in (lg .350)"]


def test_the_next_half_leaves_off_lines_already_posted(due_watcher):
    watcher, posts = due_watcher
    watcher._due_up(_third_out())
    watcher.upnext = dict(watcher.upnext, after=30)
    feed = _third_out(idx=30, inning=8)
    watcher._due_up(feed)
    assert len(posts) == 1          # the same two lines again: nothing new to say
    assert xthread.load(watcher.game_pk)["due_up"][-1]["skipped"] == "no matchup with a story"


def test_a_leadoff_man_whose_card_will_post_is_not_the_one_attached(due_watcher, monkeypatch):
    from mlb_pipeline.livecards import leverage
    watcher, posts = due_watcher
    monkeypatch.setattr(leverage, "index", lambda *a: 2.5)
    watcher._due_up(_third_out())
    assert "👀 Lindor" in posts[0] and "• Alonso: whiffs" in posts[0]


def test_a_restart_does_not_post_the_half_again(due_watcher):
    watcher, posts = due_watcher
    watcher._due_up(_third_out())
    watcher.due_done.clear()                        # a new process
    watcher._due_up(_third_out())
    assert len(posts) == 1


def test_a_new_arm_over_the_break_replaces_the_post(due_watcher, monkeypatch):
    from mlb_pipeline.livecards import xpost
    watcher, posts = due_watcher
    deleted = []
    monkeypatch.setattr(xpost, "delete", lambda pid: deleted.append(pid))
    watcher._due_up(_third_out())
    first = xthread.load(watcher.game_pk)["due_up"][0]["id"]
    watcher._due_up(_first_pitch(pitcher=OTHER_PITCHER))
    watcher._due_up(_first_pitch(pitcher=OTHER_PITCHER))
    assert deleted == [first]
    assert len(posts) == 2 and posts[1].startswith("Due up vs Manaea")
    recs = xthread.load(watcher.game_pk)["due_up"]
    assert len(recs) == 1 and recs[0]["pitcher"] == OTHER_PITCHER


def test_a_new_arm_with_no_story_still_takes_the_old_post_down(due_watcher, monkeypatch):
    from mlb_pipeline.livecards import xpost
    watcher, posts = due_watcher
    deleted = []
    monkeypatch.setattr(xpost, "delete", lambda pid: deleted.append(pid))
    watcher._due_up(_third_out())
    _facts(monkeypatch, {})
    watcher._due_up(_first_pitch(pitcher=OTHER_PITCHER))
    assert len(deleted) == 1 and len(posts) == 1
    assert xthread.load(watcher.game_pk)["due_up"][0]["skipped"] == "no matchup with a story"


def test_the_same_arm_leaves_the_post_alone(due_watcher, monkeypatch):
    from mlb_pipeline.livecards import xpost
    watcher, posts = due_watcher
    monkeypatch.setattr(xpost, "delete", lambda pid: pytest.fail("deleted"))
    watcher._due_up(_third_out())
    watcher._due_up(_first_pitch(pitcher=PITCHER))
    assert len(posts) == 1


@pytest.mark.parametrize("feed,why", [
    (_third_out(inning=8, away_runs=9, home_runs=1), "not close"),
    (_third_out(inning=5), "before the 7th"),
    (_third_out(inning=9, away_runs=1, home_runs=4), "game over"),
])
def test_skipped_halves_are_recorded_not_posted(due_watcher, feed, why):
    watcher, posts = due_watcher
    watcher._due_up(feed)
    assert posts == []
    assert xthread.load(watcher.game_pk)["due_up"][0]["skipped"].startswith(why)


def test_a_regular_season_game_of_an_unlisted_club_gets_none(due_watcher, monkeypatch):
    watcher, posts = due_watcher
    monkeypatch.setattr(config, "CARDS_TEAM_IDS", [119])
    watcher._due_up(_third_out(game_type="R"))
    assert posts == []
    monkeypatch.setattr(config, "CARDS_TEAM_IDS", [110])     # a listed club: posts
    watcher.due_done.clear()
    watcher._due_up(_third_out(game_type="R"))
    assert len(posts) == 1


def test_off_switch_and_no_story(due_watcher, monkeypatch):
    watcher, posts = due_watcher
    monkeypatch.setattr(config, "CARDS_X_DUE_UP", False)
    watcher._due_up(_third_out())
    assert posts == []
    monkeypatch.setattr(config, "CARDS_X_DUE_UP", True)
    _facts(monkeypatch, {})
    watcher._due_up(_third_out())
    assert posts == []
    assert xthread.load(watcher.game_pk)["due_up"][0]["skipped"] == "no matchup with a story"


def test_the_due_up_hitters_are_read_during_the_at_bat(watcher, monkeypatch):
    monkeypatch.setattr(config, "CARDS_UP_NEXT", True)
    feed = _first_pitch(idx=19)
    feed["liveData"]["linescore"] = {
        "offense": {"pitcher": {"id": PITCHER}},
        "defense": {"batter": DUE[0], "onDeck": DUE[1], "inHole": DUE[2]}}
    watcher._up_next(feed)
    assert watcher.upnext["due"] == DUE
