"""THE LOOK's placement form for a pitcher who leans on one pitch group."""
from mlb_pipeline.livecards import comment


def _payload():
    return {"batter": {"name": "Matt Olson", "bats": "left", "zone_cells": []},
            "pitcher": {"name": "Tarik Skubal", "pitches": [
                {"pitch": "Sinker", "share_of_his_pitches_pct": 41.7, "location": "low and inside",
                 "in_zone_pct": 63.0, "cell": "Z00", "velocity_mph": 95.0},
                {"pitch": "4-Seam Fastball", "share_of_his_pitches_pct": 24.0,
                 "location": "up over the middle", "in_zone_pct": 55.0, "cell": "Z12", "velocity_mph": 96.0},
                {"pitch": "Changeup", "share_of_his_pitches_pct": 19.4, "location": "below the zone",
                 "in_zone_pct": 30.0, "cell": "DN", "velocity_mph": 87.0}]}}


ARROWS = [{"name": "Sinker", "group": "FB"}, {"name": "4-Seam Fastball", "group": "FB"},
          {"name": "Changeup", "group": "OFF"}]
HEAVY = [["FB", "IN", 36.0, 12.0, 11.0], ["FB", "SH", 19.0, 24.0, 19.0], ["FB", "CH", 7.0, 30.0, 29.0],
         ["OFF", "IN", 9.0, 20.0, 20.0], ["OFF", "SH", 6.0, 30.0, 30.0], ["OFF", "CH", 6.0, 40.0, 40.0],
         ["BRK", "IN", 8.0, 15.0, 15.0], ["BRK", "SH", 6.0, 20.0, 20.0], ["BRK", "CH", 3.0, 30.0, 30.0]]


def test_a_fastball_heavy_pitcher_is_described_by_placement():
    full, short, split_full, split = comment.placement(
        _payload(), HEAVY, ARROWS, {"pitch": "Changeup", "location": "below the zone"})
    assert short == "Skubal: fastball-heavy (62%): sinker low and inside, 4-seam up over the middle"
    assert full == short + "; changeup below the zone to chase"
    assert split == "58% of his fastballs in the zone, 31% on the edges, 11% off the plate"
    assert split_full == split + " (24% whiffs on the edges, lg 19%)"


def test_a_pitcher_who_mixes_keeps_the_strike_and_chase_line():
    mixed = [["FB", "IN", 30.0, 12.0, 11.0], ["FB", "SH", 15.0, 20, 19], ["BRK", "IN", 30.0, 20, 20],
             ["BRK", "SH", 25.0, 30, 30]]
    assert comment.placement(_payload(), mixed, ARROWS, None) is None


def test_the_look_uses_the_placement_lines_when_heavy():
    hitter, pitcher, _ = comment.look(_payload(), {}, {}, max_chars=400,
                                      arsenal=HEAVY, arrows=ARROWS)
    lines = pitcher.splitlines()
    assert lines[0].startswith("Skubal: fastball-heavy (62%)")
    assert lines[1].startswith("58% of his fastballs in the zone")
