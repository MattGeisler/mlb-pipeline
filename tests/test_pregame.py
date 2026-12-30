"""The pregame post's words (2026-10-04)."""
from mlb_pipeline import config
from mlb_pipeline.livecards import pregame


def _bundle_and_picks(n=3, name_len=8):
    batters, pitchers, picks = {}, {"9": {"name": "Blake Snell"}}, []
    for i in range(n):
        bid = str(100 + i)
        batters[bid] = {"name": "Hitter %s" % ("X" * name_len + str(i))}
        picks.append({"batter": int(bid), "pitcher": 9, "plan": {
            "pitch": "Curveball", "location": "below the zone",
            "batter_there": {"his_whiff_pct_per_swing": 40.0 + i,
                             "league_whiff_pct_per_swing": 30.0}}})
    return {"batters": batters, "pitchers": pitchers}, picks


FEED = {"gameData": {"teams": {"away": {"abbreviation": "ATL"},
                               "home": {"abbreviation": "LAD"}}}}


def test_the_closing_line_matches_how_cards_are_posted(monkeypatch):
    monkeypatch.setattr(config, "CARDS_X_THREAD", False)
    monkeypatch.setattr(config, "CARDS_X_SELECT", "leverage")
    assert "high-leverage" in pregame.closing_line()
    monkeypatch.setattr(config, "CARDS_X_SELECT", "all")
    assert "every at-bat" in pregame.closing_line()
    monkeypatch.setattr(config, "CARDS_X_THREAD", True)
    assert "thread" in pregame.closing_line()


def test_the_header_counts_the_matchups_the_text_names(monkeypatch):
    monkeypatch.setattr(config, "CARDS_X_THREAD", False)
    monkeypatch.setattr(config, "CARDS_X_SELECT", "leverage")
    bundle, picks = _bundle_and_picks(3, name_len=40)      # too long for all three
    text, kept = pregame.post_text(bundle, FEED, picks, "NL Division Series · Game 2")
    assert len(text) <= 280
    assert text.startswith("%d matchup" % len(kept))
    assert text.count("•") == len(kept) < 3
    bundle, picks = _bundle_and_picks(3)
    text, kept = pregame.post_text(bundle, FEED, picks, "")
    assert text.startswith("3 matchups to watch") and len(kept) == 3
