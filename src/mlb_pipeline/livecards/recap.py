"""After the final out: how the posted cards' plans held up.

Each card posted to the thread recorded its PLAN - the pitch the pitcher
was expected to attack with, and the grid cell it usually lands in (see
xthread and comment.pick). With the game over, the play log says what was
actually thrown. A plan PLAYED OUT when the at-bat ended in a strikeout on
that pitch, or the hitter swung through that pitch in that spot. That is a
fair bar: it needs the pitch AND the result, not merely a pitch the
pitcher throws half the time anyway.

The recap counts every posted plan, the misses with the hits - "Pitch
plans tonight: 7 of 12 played out" - because posting only the ones that
worked would be cherry-picking, and the model behind the cards is level
with a naive baseline, not better (CLAUDE.md, "Matchup scorecard"). The
best one that did play out is quoted as "Called it": quoting the
account's own post is within X's automation rules; tagging anyone in it
is left to a human.
"""
from __future__ import annotations

from . import comment, zones

# StatsAPI pitch call codes for a swing and a miss: swinging strike,
# swinging strike (blocked), swinging pitchout, missed bunt.
WHIFF_CODES = {"S", "W", "Q", "M"}
STRIKEOUTS = {"strikeout", "strikeout_double_play"}
HALF_WIDTH_FT = 0.83          # var('matchup_zone_half_width_ft')


def pitch_cell(pitch_data: dict) -> str | None:
    """The card's grid cell for one pitch, normalised exactly as the models
    normalise plate_x / plate_z (dbt/macros/matchup.sql)."""
    c = pitch_data.get("coordinates") or {}
    top, bot = pitch_data.get("strikeZoneTop"), pitch_data.get("strikeZoneBottom")
    if c.get("pX") is None or c.get("pZ") is None or not top or not bot or top <= bot:
        return None
    return zones.cell_at(c["pX"] / HALF_WIDTH_FT, (c["pZ"] - bot) / (top - bot))


def judge(entry: dict, play: dict) -> str | None:
    """"K" (struck out on the plan pitch), "whiff" (swung through it in the
    plan spot) or None, for one posted card and its finished at-bat."""
    plan = entry.get("plan") or {}
    if not plan.get("type") or not play:
        return None
    pitches = [e for e in play.get("playEvents", []) if e.get("isPitch")]
    if not pitches:
        return None
    last_type = ((pitches[-1].get("details") or {}).get("type") or {}).get("code")
    if (play.get("result") or {}).get("eventType") in STRIKEOUTS and last_type == plan["type"]:
        return "K"
    for e in pitches:
        d = e.get("details") or {}
        if ((d.get("type") or {}).get("code") == plan["type"]
                and d.get("code") in WHIFF_CODES
                and pitch_cell(e.get("pitchData") or {}) == plan.get("cell")):
            return "whiff"
    return None


def summarise(state: dict, feed: dict) -> dict:
    """Score every posted plan against the final play log."""
    plays = {p["about"]["atBatIndex"]: p
             for p in (feed.get("liveData") or {}).get("plays", {}).get("allPlays", [])
             if "about" in p}
    scored = []
    for entry in state.get("posts", []):
        if not (entry.get("plan") or {}).get("type"):
            continue
        play = plays.get(entry["idx"])
        # Only the matchup the card was for: a pitching change mid-at-bat
        # makes the first card's plan moot.
        if play and (play.get("matchup", {}).get("pitcher") or {}).get("id") != entry.get("pitcher"):
            continue
        scored.append((entry, play, judge(entry, play)))
    hits = [s for s in scored if s[2]]
    # The best "called it": a strikeout over a whiff, then the later inning.
    best = max(hits, key=lambda s: (s[2] == "K", (s[1].get("about") or {}).get("inning", 0)),
               default=None)
    return {"plans": len(scored), "played": len(hits), "best": best}


def recap_text(summary: dict) -> str:
    line = "Pitch plans tonight: %d of %d played out." % (summary["played"], summary["plans"])
    best = summary["best"]
    if not best:
        return line
    entry, play, how = best
    m = play.get("matchup") or {}
    pitcher = comment._last((m.get("pitcher") or {}).get("fullName", ""))
    batter = comment._last((m.get("batter") or {}).get("fullName", ""))
    plan = entry["plan"]
    pitch = comment._pitch(plan["pitch"])
    if how == "K":
        called = "%s struck out %s with the %s." % (pitcher, batter, pitch)
    else:
        called = "%s swung through the %s %s." % (batter, pitch, plan.get("location") or "")
    return line + "\n\nCalled it: " + " ".join(called.split())
