"""The broadcast season line beside each name on the Zone card."""

from __future__ import annotations

from mlb_pipeline.livecards import statline


def _person(pid, group, *splits):
    return {"id": pid, "stats": [{"group": {"displayName": group},
                                  "splits": list(splits)}]}


def test_fetch_keeps_each_group_and_asks_once():
    urls = []

    def get(url):
        urls.append(url)
        return {"people": [
            _person(1, "hitting", {"stat": {"avg": ".300", "plateAppearances": 9}}),
            _person(2, "pitching", {"stat": {"era": "3.00", "battersFaced": 9}}),
        ]}

    out = statline.fetch([2, 1, 1], 2026, get=get)
    assert len(urls) == 1 and "personIds=1,2" in urls[0] and "season=2026" in urls[0]
    assert out[1]["hitting"]["avg"] == ".300"
    assert out[2]["pitching"]["era"] == "3.00"


def test_a_traded_player_shows_his_combined_season():
    def get(url):
        return {"people": [_person(
            1, "hitting",
            {"team": {"id": 110}, "stat": {"avg": ".200"}},
            {"team": {"id": 147}, "stat": {"avg": ".400"}},
            {"stat": {"avg": ".300", "plateAppearances": 400}})]}
    assert statline.fetch([1], 2026, get=get)[1]["hitting"]["avg"] == ".300"


def test_batting_cells():
    cells = statline.batting({"avg": ".237", "homeRuns": 7, "rbi": 22,
                              "ops": ".699", "plateAppearances": 170})
    assert [cells[k] for k in ("v1", "v2", "v3", "v4")] == [".237", "7", "22", ".699"]
    assert statline.batting({"plateAppearances": 0}) is None
    assert statline.batting(None) is None


def test_a_starter_shows_his_record_and_a_closer_his_saves():
    starter = statline.pitching({"era": "2.72", "wins": 18, "losses": 5, "whip": "1.15",
                                 "strikeOuts": 149, "battersFaced": 686,
                                 "gamesPitched": 29, "gamesStarted": 29, "saves": 0})
    assert (starter["v2"], starter["l2"]) == ("18-5", "W-L")
    closer = statline.pitching({"era": "1.92", "wins": 3, "losses": 2, "whip": "1.12",
                                "strikeOuts": 71, "battersFaced": 230,
                                "gamesPitched": 60, "gamesStarted": 0, "saves": 35})
    assert (closer["v2"], closer["l2"]) == ("35", "SV")
    # One stray save does not make a swingman a closer.
    swing = statline.pitching({"era": "4.33", "wins": 7, "losses": 9, "battersFaced": 500,
                               "gamesPitched": 30, "gamesStarted": 12, "saves": 1})
    assert swing["l2"] == "W-L"
