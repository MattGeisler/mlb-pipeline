"""The card's two written reads: what to watch from the hitter, and from
the arm.

DERIVED IN PYTHON, REWRITTEN BY A MODEL. The reads are computed from the
numbers here, where they are correct by construction; a local language
model is then asked only to make those sentences read better. It never
sees the payload and is never asked to analyse anything - SYSTEM_PROMPT
records the three rounds of failure that led to that division of labour.

The cost is accepted: the card will not surface an insight the derivation
did not already find. In exchange it cannot assert something untrue.

THE FALLBACK IS NOT AN ERROR PATH. Derived prose is generated first, from
the numbers, every time - then the model is offered the chance to write
something better. If the endpoint is absent, slow, unreachable, or
returns something that fails the numeric check, the card carries the
derived text and nothing is lost but phrasing. That ordering is
deliberate: the live path already has a documented habit of failing in
ways that look like success (Chromium
exiting 0 having written nothing), and a commentary section that can
block a card is a worse card.

THE NUMERIC GUARD is the part worth reading twice. A small open-weight
model will occasionally produce a fluent sentence containing a statistic
nobody measured, and on a card that otherwise consists entirely of
measured quantities that is the most damaging thing it could do - it is
indistinguishable, to the reader, from the numbers beside it. So every
numeric token in the generated text is checked against the set of values
the model was actually given, and text containing an unrecognised number
is discarded wholesale rather than patched. Rejecting good prose over a
rounding artefact costs a phrasing; accepting an invented .320 costs the
card its credibility.
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request

from .. import config
from .zones import cell_phrase

# Numbers the model may always use without them appearing in the payload:
# the trip through the order, small counts, and the season itself.
_ALWAYS_ALLOWED = {1.0, 2.0, 3.0, 2025.0, 2026.0}

# A standalone number, and every part of this pattern is load-bearing:
#
#   (?<![\w.-])  not preceded by a word character, dot or hyphen, so the
#                "4" in "4-Seam Fastball" is not read as a statistic. Pitch
#                names contain digits and the guard tripped on its own
#                fallback prose because of it.
#   \.?          an optional leading point, so a batting average written
#                ".397" parses as 0.397 rather than as 397 - which failed
#                against a payload that contained exactly 0.397.
#   (?![\w-])    not followed by a word character, so "2nd" is an ordinal
#                rather than the number two.
#
# The deliberate hole: a number welded to a word ("97mph", ".412ish")
# is skipped. Accepted in exchange for not rejecting every pitch name,
# and harmless - a fabricated statistic written that way is not the
# failure mode that matters.
_NUMBER = re.compile(r"(?<![\w.-])\.?\d+(?:\.\d+)?(?![\w-])")

# THE MODEL REWRITES; IT DOES NOT ANALYSE. This is the second design, and
# the first one's failures are the argument for it.
#
# Asked to write from the numbers, an 8B got the interesting things right
# often enough to be tempting and wrong often enough to be unusable. Three
# rounds of prompt tightening fixed each failure and produced the next:
#
#   1. "29.59% ... above the league average of 33.4%" - comparison
#      inverted. Fixed by precomputing every direction (see _versus).
#   2. A batter's high whiff rate called "particularly effective ... a 13.8
#      point advantage" - the sign was right, the beneficiary wrong. Fixed
#      by a rule naming who gains from each metric.
#   3. "a 12.5% strikeout rate, slightly below his career average" - a
#      fabricated comparison containing no number at all, so the numeric
#      guard could not see it. And a BELOW-average whiff rate read as
#      "suggesting he's not effective there", which is backwards.
#
# (3) is the one that settles it. A guard on numbers cannot catch a false
# claim made in words, and interpretation is exactly what this model class
# is unreliable at. So the interpretation is done in Python, where it is
# correct by construction, and the model is given the finished sentences
# and asked only to make them read better. Rewriting is what an 8B is
# genuinely good at.
#
# The cost is real and accepted: the card will not surface an insight the
# derivation did not already find. In exchange it cannot assert something
# untrue, which on a card made of measured quantities matters more.
SYSTEM_PROMPT = (
    "You are an editor. You will be given two short notes from a baseball "
    "matchup card, written in blunt, telegraphic prose. Rewrite each one so "
    "it reads naturally to a fan glancing at their phone as a plate "
    "appearance starts.\n\n"
    "Return exactly two paragraphs separated by a blank line: the rewritten "
    "first note, then the rewritten second note.\n\n"
    "Rules, all of them strict:\n"
    "- ONE SENTENCE PER NOTE. Never two. Shorter is better, and every word "
    "must earn its place - this is read in a glance, beside the numbers it "
    "describes. Never longer than the note itself: write 'league .363', "
    "not 'compared to a league average of .363'.\n"
    "- AT MOST ONE COMMA in that sentence, and none is better. A sentence "
    "needing two commas is doing too much; cut a clause or join it with "
    "'and' or 'but' instead. No semicolons, dashes or brackets either.\n"
    "- REWRITE ONLY. Every fact, number, location and comparison in your "
    "output must already appear in the note you are rewriting. Add nothing, "
    "and drop nothing that carries information.\n"
    "- Do not introduce any number that is not in the note, and do not "
    "change, round or recompute the ones that are. KEEP EVERY NUMBER the "
    "note contains, including both figures of a comparison.\n"
    "- Never write 'more than' or 'less than' in front of a percentage. "
    "These figures are rates, not gaps: a 23.9% rate against a league "
    "21.7% is not '23.9% more than the league'.\n"
    "- Do not add context you were not given - no career figures, no past "
    "seasons, no recent form, no reputation, and no forecast of the result "
    "(never say he will strike out, get a hit or homer).\n"
    "- Do not reinterpret. If a note says a rate is below league average, "
    "do not explain what that means about the player; say the same thing "
    "more readably.\n"
    "- No preamble, no scene-setting, no closing judgement. No headings, "
    "labels, bullets or markdown. Plain prose, present tense.\n"
    "- Keep the players' names exactly as written.\n"
    "- KEEP THE EXPECTATION. These notes say what to expect in this at-bat. "
    "A note that opens 'Expect' must still open 'Expect'; a note saying a "
    "hitter 'is looking for' a pitch must still say he is looking for it. "
    "This is not a forecast of the result: 'Expect Fried to work the cutter "
    "low and away' describes the pitcher's plan from his own numbers, and "
    "it is the point of the note. Never turn either into a plain "
    "description of what usually happens. For example, the note 'Expect "
    "Fried to work the cutter low and away: Durbin whiffs 30.4% there "
    "(league 17.1%).' can become 'Expect Fried to work the cutter low and "
    "away where Durbin misses 30.4% of his swings against a league "
    "17.1%.'\n"
    "- A WHIFF RATE IS PER SWING. Write 'whiffs 25.1% there' or 'misses "
    "25.1% of his swings', never '25.1% of the time' - that would be a "
    "share of all pitches, a different and smaller-sounding number.\n"
    "- AN xBA IS EXPECTED, NOT ACHIEVED. Keep calling it xBA (or expected "
    "batting average). Never 'he's hit .362' or 'he bats .362 there'.\n"
    "- Name each figure as the note names it. A whiff rate is swings "
    "missed, not swings taken; a share of pitches thrown is not a whiff "
    "rate; a plate appearance is not an at-bat. Never relabel a number as "
    "a different statistic or change its denominator.\n"
    "- LOCATIONS ARE IN THE STRIKE ZONE, not on the field. 'Low over the "
    "middle', 'up and away' and 'below the zone' all say where the PITCH "
    "was. Never turn one into a part of the field: 'the middle of the "
    "field' is a different claim from 'over the middle of the plate'.\n"
    "- No trends, streaks or form. Nothing is 'the lowest it's been', "
    "'career-best', 'lately' or 'so far this year' - you were given one "
    "season's totals and no history at all.\n"
    "- Quote each figure as written rather than rounding it into words: "
    "'30.2%', not 'about a third'.\n"
)


# WHO READS A CARD depends on the club it was pushed for, and a Dodgers
# reader is not an Orioles reader. The voice below is TONE ONLY: every rule in SYSTEM_PROMPT still
# binds, and every guard below still runs, so an audience can change how
# a read sounds and never what it says.
#
# Speak TO the fans, never as one - the same account posts Orioles and
# Yankees cards, and a "we" on one club's card contradicts the next.
AUDIENCE_VOICE = {
    119: (
        "AUDIENCE: Dodgers fans, who know this team intimately, expect to "
        "win and respect criticism that comes with a number. Write the way "
        "a sharp neutral who watches every game talks to them: plain, "
        "conversational, confident. Never 'we', 'us' or 'our'. No hype, no "
        "betting or odds language, no forecast of the result, no jokes, and nothing "
        "about injuries, slumps or October - you were told none of it. Use "
        "the names exactly as written, including first-name nicknames."
    ),
}

# What the fans actually call their stars, used in the Dodgers reads in
# place of the full name. Only the settled ones: a newer player keeps his
# full name until the fanbase has decided what to call him. Matched on the bundle's name, accents and all.
NICKNAMES = {
    119: {
        "Shohei Ohtani": "Shohei",
        "Freddie Freeman": "Freddie",
        "Mookie Betts": "Mookie",
        "Teoscar Hernández": "Teoscar",
        "Teoscar Hernandez": "Teoscar",
    },
}


def audience_for(bundle: dict, batter_id: int, pitcher_id: int) -> int | None:
    """The club whose fans read this card, if it has a voice of its own.

    A card belongs to a game, and the game was watched for one club - so
    either man being on a voiced club decides it. A Padres hitter facing
    Yamamoto is still read on a Dodgers phone.
    """
    b = bundle["batters"].get(str(batter_id)) or bundle["batters"].get(batter_id) or {}
    p = bundle["pitchers"].get(str(pitcher_id)) or bundle["pitchers"].get(pitcher_id) or {}
    for team in (b.get("team"), p.get("team")):
        if team in AUDIENCE_VOICE:
            return team
    return None


def _called(name: str, team, audience: int | None) -> str:
    if audience is None or team != audience:
        return name
    return NICKNAMES.get(audience, {}).get(name, name)


def _sentence(body: str) -> str:
    """Capitalise the first letter and nothing else.

    str.capitalize() lowercases the entire remainder of the string, which
    turned "John Schreiber leads with..." into "John schreiber leads
    with..." on the first render - a name is the one thing on a card that
    must not be mangled.
    """
    body = body.strip()
    if not body:
        return ""
    return body[0].upper() + body[1:] + "."


def _fmt(v: float | None, places: int = 1) -> str | None:
    if v is None:
        return None
    return ("%." + str(places) + "f") % v


def _versus(mine: float | None, league: float | None,
            unit: str = "points") -> str | None:
    """Phrase a comparison so the model never has to compute one.

    THE FAILURE THIS FIXES, seen on the first real generation: handed a
    rate of 29.59 and a league rate of 33.4, an 8B model wrote "29.59% ...
    above the league average of 33.4%". Both numbers were genuine, so the
    numeric guard passed - it checks where a number came from, not what is
    claimed about it. Small models are weak at exactly this comparative
    arithmetic, and a card that inverts a comparison is worse than one
    that makes none.

    So the direction is computed here and handed over as words. The model
    is left with phrasing, which is what it is good at, and it cannot
    reverse a comparison without contradicting a field it was given.

    Differences under a point are called level rather than given a
    direction: the surface behind them is shrunk and thin, and "0.1 points
    above league" is a fact about rounding, not about a hitter.
    """
    if mine is None or league is None:
        return None
    delta = mine - league
    if abs(delta) < 1.0:
        return "about the same as league average"
    return "%.1f %s %s league average" % (
        abs(delta), unit, "ABOVE" if delta > 0 else "BELOW")


def _at(cells_by_cell: dict, cell) -> dict | None:
    """The hitter's read in one cell, or None where he has no read there.

    Where each pitch lands is matched against this - both sides use the
    same 13-cell grid (zoneplot.cell_at) - so "the cutter low and away" can
    be said in the same breath as how this hitter does low and away.
    """
    c = cells_by_cell.get(cell)
    if not c or not c.get("read") or c.get("lg_whiff") is None:
        return None
    return {
        "his_whiff_pct_per_swing": c["whiff"],
        "league_whiff_pct_per_swing": c["lg_whiff"],
        "his_xba_on_contact": c["xba"],
        "league_xba_on_contact": c["lg_xba"],
    }


def build_payload(bundle: dict, batter_id: int, pitcher_id: int, tto: int,
                  proj: dict, top_cells: list, arrows: list,
                  cells: list | None = None) -> dict:
    """The numbers the commentary may use - and nothing else.

    Assembled from what the card already displays, so the prose and the
    card cannot diverge. Passed to the model as JSON rather than prose
    because a model handed a sentence tends to rewrite the sentence.
    """
    b = bundle["batters"].get(str(batter_id)) or bundle["batters"][batter_id]
    p = bundle["pitchers"].get(str(pitcher_id)) or bundle["pitchers"][pitcher_id]
    stand = b["stand"]
    audience = audience_for(bundle, batter_id, pitcher_id)
    by_cell = {c["cell"]: c for c in (cells or [])}

    return {
        # A club id, not a name, and deliberately OUTSIDE the numbers the
        # guard reads: generate() pops it before anything walks the payload.
        "audience": audience,
        "batter": {
            "name": _called(b["name"], b.get("team"), audience),
            "bats": "right" if stand == "R" else "left",
            "season_strikeout_pct": b["line"]["K"],
            "season_walk_pct": b["line"]["BB"],
            "season_home_run_pct": b["line"]["HR"],
            "plate_appearances": b["pa"],
            "zone_cells": [
                {
                    "where": cell_phrase(c["cell"], stand),
                    "his_whiff_pct_per_swing": c["whiff"],
                    "league_whiff_pct_per_swing": c["lg_whiff"],
                    # Precomputed direction - see _versus.
                    "his_whiff_vs_league": _versus(c["whiff"], c["lg_whiff"]),
                    "his_xba_on_contact": c["xba"],
                    "league_xba_on_contact": c["lg_xba"],
                    "his_xba_vs_league": _versus(
                        None if c["xba"] is None else c["xba"] * 1000,
                        None if c["lg_xba"] is None else c["lg_xba"] * 1000,
                        unit="points of expected average"),
                    "share_of_pitches_seen_pct": c["seen"],
                }
                for c in top_cells
            ],
        },
        "pitcher": {
            "name": _called(p["name"], p.get("team"), audience),
            "throws": "right" if p["throws"] == "R" else "left",
            "season_strikeout_pct": p["line"]["K"],
            "season_walk_pct": p["line"]["BB"],
            "batters_faced": p["bf"],
            "pitches": [
                {
                    "pitch": a["name"],
                    "share_of_his_pitches_pct": a["mix"],
                    "velocity_mph": a["velo"],
                    "location": cell_phrase(a["cell"], stand),
                    "in_zone_pct": a["inzone"],
                    "his_whiff_pct_per_swing": a["whiff"],
                    "league_whiff_pct_per_swing": a["lg_whiff"],
                    # Precomputed direction - see _versus.
                    "his_whiff_vs_league": _versus(a["whiff"], a["lg_whiff"]),
                    # How THIS hitter does where this pitch usually goes.
                    "batter_there": _at(by_cell, a.get("cell")),
                    # Statcast code and grid cell: what the postgame recap
                    # matches the pitches actually thrown against.
                    "type": a.get("type"),
                    "cell": a.get("cell"),
                }
                for a in arrows
            ],
        },
        "projection_for_this_plate_appearance": {
            "trip_through_the_order": tto,
            "strikeout_pct": proj["K"],
            "walk_pct": proj["BB"],
            "hit_pct": proj["HIT"],
            "home_run_pct": proj["HR"],
        },
    }


def _allowed_numbers(payload: dict) -> set[float]:
    """Every number anywhere in the payload, flattened.

    INCLUDING NUMBERS INSIDE STRINGS, which is not fussiness. The
    precomputed comparisons are text - "3.8 points ABOVE league average" -
    and a model that quotes that 3.8 is citing something it was handed.
    Walking only the numeric fields rejected all three of the first
    generations for "inventing" a figure this module had computed itself
    and put in front of it.
    """
    found: set[float] = set(_ALWAYS_ALLOWED)

    def walk(node) -> None:
        if isinstance(node, dict):
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)
        elif isinstance(node, bool):
            return
        elif isinstance(node, (int, float)):
            found.add(float(node))
        elif isinstance(node, str):
            for token in _NUMBER.findall(node):
                try:
                    found.add(float(token))
                except ValueError:                   # pragma: no cover
                    pass

    walk(payload)
    return found


def numbers_are_supported(text: str, allowed: set[float]) -> tuple[bool, str | None]:
    """Is every number in ``text`` one the model was actually given?

    Tolerance is RELATIVE, which matters: a percentage may legitimately be
    written as "65" for 64.7, and a velocity as "95" for 95.0, while an
    invented batting average of .320 must not be waved through merely
    because a real .397 sits within some fixed absolute distance of it.
    One percent of the value, with a small floor, separates rounding from
    fabrication at both scales.

    _ALWAYS_ALLOWED is folded in HERE rather than only where the payload
    is flattened, so the guarantee holds however the caller assembled the
    set it passed.
    """
    candidates = allowed | _ALWAYS_ALLOWED
    for token in _NUMBER.findall(text):
        try:
            value = float(token)
        except ValueError:                       # pragma: no cover - regex
            continue
        if not any(abs(value - a) <= max(0.05, abs(a) * 0.01)
                   for a in candidates):
            return False, token
    return True, None


def _dropped_numbers(note: str, rewritten: str) -> list[str]:
    """Figures present in ``note`` that the rewrite failed to carry over.

    Compared numerically with the same relative tolerance the invention
    guard uses, so a legitimate reformatting - ".418" for "0.418" - is not
    counted as a loss.
    """
    kept = []
    for token in _NUMBER.findall(rewritten):
        try:
            kept.append(float(token))
        except ValueError:                       # pragma: no cover - regex
            continue
    missing = []
    for token in _NUMBER.findall(note):
        try:
            wanted = float(token)
        except ValueError:                       # pragma: no cover - regex
            continue
        if not any(abs(wanted - k) <= max(0.05, abs(wanted) * 0.01)
                   for k in kept):
            missing.append(token)
    return missing


# A pitch has to be thrown this often to the hitter's side before the read
# will say the pitcher is going to it. Below it, "expect the splitter" is a
# claim about a pitch he barely throws.
EXPECT_MIN_SHARE = 10.0
# And the hitter has to be this much worse (whiffs) or better (expected
# average) than the league in that spot for it to be the reason.
EXPECT_MIN_WHIFF_EDGE = 2.0
EXPECT_MIN_XBA_EDGE = 0.020


def _last(name: str) -> str:
    """"Durbin" for "Caleb Durbin", "Chisholm" for "Jazz Chisholm Jr."; a
    one-word name (a nickname such as "Shohei") is kept whole. The card
    prints the full names right beside the post, and the post has 280
    characters for two sentences, the situation and the trip line."""
    parts = [w for w in (name or "").split()
             if w.rstrip(".") not in ("Jr", "Sr", "II", "III", "IV")]
    return parts[-1] if parts else (name or "")


def _pitch(name: str) -> str:
    """"4-seam", not "4-seam fastball": the post has no room for the word
    every fan supplies anyway."""
    return (name or "").lower().replace(" fastball", "")


def _avg(v: float | None) -> str | None:
    """An expected average as a fan writes it: ".433", not "0.433"."""
    text = _fmt(v, 3)
    return text[1:] if text and text.startswith("0.") else text


def _edge(a: dict, mine: str, league: str) -> float | None:
    there = a.get("batter_there")
    if not there or there.get(mine) is None or there.get(league) is None:
        return None
    return there[mine] - there[league]


def whiff_edge(a: dict | None) -> float | None:
    """How many points more this hitter whiffs than the league where the
    pitch ``a`` usually goes - the size of a plan, for choosing which
    cards are worth a public post."""
    if not a:
        return None
    return _edge(a, "his_whiff_pct_per_swing", "league_whiff_pct_per_swing")


def xba_edge(a: dict | None) -> float | None:
    """How much better than the league this hitter's expected average on
    contact is where the pitch ``a`` usually goes."""
    if not a:
        return None
    return _edge(a, "his_xba_on_contact", "league_xba_on_contact")


def pick(payload: dict) -> tuple[dict | None, dict | None]:
    """(plan, look): the pitch he attacks with and the pitch the hitter
    wants, each one of payload["pitcher"]["pitches"], or None. See derive."""
    pitches = [a for a in payload["pitcher"]["pitches"]
               if (a["share_of_his_pitches_pct"] or 0) >= EXPECT_MIN_SHARE]
    plan = max(
        (a for a in pitches if (whiff_edge(a) or 0) >= EXPECT_MIN_WHIFF_EDGE),
        key=lambda a: a["share_of_his_pitches_pct"] * whiff_edge(a),
        default=None)
    hittable = [a for a in pitches
                if (_edge(a, "his_xba_on_contact", "league_xba_on_contact") or 0)
                >= EXPECT_MIN_XBA_EDGE]
    if plan and len(hittable) > 1:
        hittable = [a for a in hittable if a["pitch"] != plan["pitch"]] or hittable
    look = max(hittable, key=lambda a: a["share_of_his_pitches_pct"] * _edge(
        a, "his_xba_on_contact", "league_xba_on_contact"), default=None)
    return plan, look


# THE SAME PLAN, SAID DIFFERENTLY. A starter shows the same plan to most
# of a lineup, and on 2026-10-01 three posts in a row opened "Expect Nola to
# lean on the knuckle curve below the zone" - true each time, and read as a
# bot. The facts stay; the sentence takes the first shape whose opening
# words differ from the last two posts about this pitcher (``avoid``).
# Every shape keeps the word "expect" (the expectation guard reads for it)
# and the same figures. None says "again": the first cut did, and it was
# false whenever the pitch had changed since the last post.
PLAN_SHAPES = (
    "Expect {p} to work the {pitch} {loc}: {b} whiffs {w}% there (league {lw}%)",
    "The {pitch} {loc} is what to expect from {p}: {b} whiffs {w}% there (league {lw}%)",
    "{p}'s go-to is the {pitch} {loc}, so expect it: {b} whiffs {w}% there (league {lw}%)",
)
LEAN_SHAPES = (
    "Expect {p} to lean on the {pitch} {loc}: {share}% of his pitches at {mph} mph",
    "The {pitch} {loc} is what to expect from {p}: {share}% of his pitches at {mph} mph",
    "{p}'s go-to is the {pitch} {loc}, so expect it: {share}% of his pitches at {mph} mph",
)


def _shaped(shapes: tuple[str, ...], avoid, **fields) -> str:
    """The first shape that does not open like a recent post."""
    texts = [_sentence(shape.format(**fields)) for shape in shapes]
    avoid = set(avoid or ())
    return next((t for t in texts if _opening(t) not in avoid), texts[0])


def derive(payload: dict, avoid=()) -> tuple[str, str]:
    """The two reads, computed from the numbers. ONE SENTENCE EACH.

    WHAT TO EXPECT IN THIS AT-BAT, said outright (account owner, 2026-09-30):
    where the pitcher is looking to throw, and what pitch the hitter is
    looking to hit. Both come from joining the pitcher's pitches - where
    each usually lands against this side - with the hitter's own surface
    in that same cell:

    - The PLAN (second read): the pitch he throws often into a spot where
      this hitter misses more than the league - share x whiff edge, so a
      big edge on a pitch he never throws does not win.
    - The LOOK (first read): the pitch he throws often into a spot where
      this hitter does damage - share x expected-average edge - preferring
      a different pitch from the plan, since a hitter does not sit on the
      pitch he whiffs at.

    Every figure quoted is the hitter's rate in that cell beside the
    league's in the same cell, the comparison the card's zone shades. When
    no pitch clears the bar the read falls back to what the card can say
    without a match: the lead pitch, or where the hitter does his damage.
    """
    bat = payload["batter"]
    pit = payload["pitcher"]
    bname, pname = _last(bat["name"]), _last(pit["name"])
    plan, look = pick(payload)

    # ---- what the hitter is looking for ------------------------------
    cells = bat["zone_cells"]
    if look:
        there = look["batter_there"]
        batter_text = _sentence(
            "%s is looking for the %s %s: %s xBA there (league %s)"
            % (bname, _pitch(look["pitch"]), look["location"],
               _avg(there["his_xba_on_contact"]),
               _avg(there["league_xba_on_contact"])))
    elif cells and max(c["his_xba_on_contact"] - (c["league_xba_on_contact"] or 0)
                       for c in cells) >= EXPECT_MIN_XBA_EDGE:
        # He has a damage zone, but nothing this pitcher throws usually
        # goes there - so name the spot, not a pitch.
        best = max(cells, key=lambda c: c["his_xba_on_contact"])
        batter_text = _sentence(
            "%s is looking for the ball %s: %s xBA there"
            % (bname, best["where"], _avg(best["his_xba_on_contact"])))
    elif cells:
        batter_text = _sentence(
            "%s has no clear hot zone and strikes out in %s%% of his "
            "plate appearances" % (bname, _fmt(bat["season_strikeout_pct"])))
    else:
        # NOT THE SAME THING, and saying so matters. An empty cell list
        # means no cell cleared the evidence floor - every one of them is
        # drawn hatched on the card beside this sentence. Calling that "no
        # clear hole" states absence of evidence as evidence of absence,
        # about a hitter the model has barely seen. Found on a real pushed
        # card: Rece Hinds, 406 tracked pitches, all thirteen cells blank.
        batter_text = _sentence(
            "%s has too few tracked swings for a zone read and strikes out in "
            "%s%% of his plate appearances"
            % (bname, _fmt(bat["season_strikeout_pct"])))

    # ---- where the pitcher is looking to throw ------------------------
    if not pit["pitches"]:
        return batter_text, _sentence(
            "%s has no pitch-level shape on record against this side"
            % pname)

    if plan:
        there = plan["batter_there"]
        pitcher_text = _shaped(
            PLAN_SHAPES, avoid,
            p=pname, pitch=_pitch(plan["pitch"]), loc=plan["location"], b=bname,
            w=_fmt(there["his_whiff_pct_per_swing"]),
            lw=_fmt(there["league_whiff_pct_per_swing"]))
    else:
        # EVERY PERCENTAGE IS LABELLED BY ITS VERB: "throws it X% of the
        # time" cannot be rewritten into a whiff rate, which a bare
        # parenthetical was, in two of three test matchups.
        lead = pit["pitches"][0]
        pitcher_text = _shaped(
            LEAN_SHAPES, avoid,
            p=pname, pitch=_pitch(lead["pitch"]), loc=lead["location"],
            share=_fmt(lead["share_of_his_pitches_pct"]),
            mph=_fmt(lead["velocity_mph"]))

    return batter_text, pitcher_text


# THE LOOK's thresholds. A tendency is only named when it clears these, so
# a hitter who chases like the league is not called a chaser.
LOOK_STRIKE_MIN_IN_ZONE = 50     # % of the pitch in the zone: his strike pitch
LOOK_CHASE_MAX_IN_ZONE = 45      # % in zone, below which a pitch is for chasing
LOOK_MIN_CHASE_LIFT = 5          # swing-rate points above league out of zone
LOOK_MIN_HOLE_LIFT = 6           # whiff points above league in the zone
LOOK_MIN_TAKE_DROP = 8           # swing-rate points below league in the zone
LOOK_MIN_SPEED_GAP = 3           # mph, below which the gap is not worth saying

# The read, all three lines and the heading. The score line under it runs to
# about 60 characters, so this leaves the post room without tweet_text ever
# cutting a line in half; look() drops whole clauses until it fits.
LOOK_MAX_CHARS = 215

_RING = ("UP", "DN", "XL", "XR")

# WHERE A "LEAGUE" FIGURE IS FAIR. bundle["league_zone"] is pooled over both
# batter sides, but the cells are fixed to the catcher's left and right, so
# the side cells mix one hand's inside with the other's away. Measured
# 2026-10-01 (lake.int_matchup_pitch): off the plate on the third-base side
# right-handers swing 39.4% and left-handers 24.2%, against a pooled ~30% -
# every right-hander looked like an inside chaser. Above, below and the
# middle column agree within ~3 points by side, so only those are compared
# until the league surface is split by stand.
_FAIR_CELLS = ("UP", "DN", "Z10", "Z11", "Z12")


def _pct(v: float) -> str:
    return "%d%%" % round(v)


def chase_pitch(payload: dict, surface: dict | None = None,
                league: dict | None = None) -> dict | None:
    """The pitch THE LOOK names "to chase": one whose usual spot is out of
    the zone and that is mostly a ball, weighted toward where this hitter
    chases. Its own function so the watcher can record exactly what the
    post claimed, and a "called it" can be judged against that and nothing
    else."""
    surface, league = surface or {}, league or {}

    def swing_lift(cell):
        mine, base = surface.get(cell), league.get(cell)
        if cell not in _FAIR_CELLS or not (mine and base and mine.get("read")):
            return None
        return mine["swing"] - base["swing"]
    chasers = [a for a in payload["pitcher"]["pitches"] if a.get("cell") in _RING
               and (a.get("in_zone_pct") or 100) < LOOK_CHASE_MAX_IN_ZONE]
    return max(chasers, key=lambda a: a["share_of_his_pitches_pct"]
               * max(swing_lift(a["cell"]) or 0, 0.5), default=None)


# A pitcher who throws one pitch group this often is described by WHERE he
# puts it, not by naming the same pitch post after post (account owner,
# 2026-10-03). 60 is the top third of pitcher-sides (median 56%, measured on
# the 2026-10-03 bundles); 55 caught 58% of cards. Skubal to lefties: 62%.
LOOK_HEAVY_SHARE = 60
# Whiff points over league before a placement region's whiffs are named.
LOOK_MIN_REGION_WHIFF_EDGE = 3
_GROUP_WORDS = {"FB": ("fastball", "fastballs"), "BRK": ("breaking-ball", "breaking balls"),
                "OFF": ("offspeed", "offspeed pitches")}
_REGION_WORDS = {"IN": "in the zone", "SH": "on the edges", "CH": "off the plate"}


def placement(payload: dict, arsenal: list | None, arrows: list | None,
              bait: dict | None) -> tuple[str, str, str, str] | None:
    """(plan_full, plan_short, placement_full, placement_short) for a
    pitcher who leans on one pitch group, else None.

    From the bundle's arsenal (pitch group x zone region, IN / SH / CH,
    against this hitter's side, with whiff per swing and the league's) and
    the per-type arrows (each pitch type's usual spot). It names where each
    pitch of the group lives - "sinker low and inside, 4-seam up over the
    middle" is the placement story - then how the group splits between the
    zone, the edges and off the plate, then the region where it actually
    gets whiffs, against the league, when that edge is real.
    """
    if not arsenal or not arrows:
        return None
    share, regions = {}, {}
    for grp, reg, mix, whiff, lg_whiff in arsenal:
        share[grp] = share.get(grp, 0.0) + (mix or 0.0)
        regions.setdefault(grp, {})[reg] = (mix or 0.0, whiff, lg_whiff)
    top = max(share, key=share.get)
    total = share[top]
    if total < LOOK_HEAVY_SHARE or top not in _GROUP_WORDS:
        return None
    group_of = {a.get("name"): a.get("group") for a in arrows}
    members = [a for a in payload["pitcher"]["pitches"]
               if group_of.get(a["pitch"]) == top and (a["share_of_his_pitches_pct"] or 0) >= 10][:2]
    if not members:
        return None
    word, plural = _GROUP_WORDS[top]
    pname = _last(payload["pitcher"]["name"])
    head = "%s: %s-heavy (%s): %s" % (pname, word, "%d%%" % round(total), ", ".join(
        "%s %s" % (_pitch(a["pitch"]), a["location"]) for a in members))
    full = head
    if bait and group_of.get(bait["pitch"]) != top:
        full += "; %s %s to chase" % (_pitch(bait["pitch"]), bait["location"])

    def part(reg):
        return "%d%%" % round(100.0 * regions[top].get(reg, (0.0,))[0] / total)
    split = "%s of his %s in the zone, %s on the edges, %s off the plate" % (
        part("IN"), plural, part("SH"), part("CH"))
    edges = [(reg, w, lw) for reg, (_, w, lw) in regions[top].items()
             if w is not None and lw is not None and w - lw >= LOOK_MIN_REGION_WHIFF_EDGE]
    split_full = split
    if edges:
        reg, w, lw = max(edges, key=lambda e: e[1] - e[2])
        split_full = "%s (%s whiffs %s, lg %s)" % (split, "%d%%" % round(w), _REGION_WORDS[reg],
                                                  "%d%%" % round(lw))
    return full, head, split_full, split


def look(payload: dict, surface: dict | None = None, league: dict | None = None,
         max_chars: int | None = None, arsenal: list | None = None,
         arrows: list | None = None) -> tuple[str, str, str]:
    """(hitter lines, pitcher line, "look") - THE LOOK. Fixed lines, no
    prose and no model; the same shape on every post on purpose (account
    owner, 2026-10-01: varied prose still read as near-repeats).

        Holmes: cutter for strikes, slider below the zone to chase, 7 mph slower
        Harper: chases below the zone 41% (league 34%), misses 54% there
        Harper wants: the cutter middle-middle

    HOW HE TRIES TO FOOL HIM, from measured facts only: his STRIKE pitch is
    the most-used one landing in the zone at least half the time; his CHASE
    pitch is one whose usual spot is OUT of the zone and mostly a ball,
    weighted toward where this hitter chases. The speed gap between them is
    the timing half of the trick. Nothing here claims sequencing - the
    bundle has no pitch order - so it says "for strikes" and "to chase",
    which usage and location do support.

    THE HITTER LINE names one tendency with its figure, in order of how
    directly it answers the pitcher's plan: chasing exactly where the chase
    pitch goes, then his biggest chase, then an in-zone hole, then strikes he
    takes. ``surface``/``league`` are bundle["zone"][batter] and
    bundle["league_zone"]; without them only the plan and wants are said.
    """
    bat, pit = payload["batter"], payload["pitcher"]
    bname, pname = _last(bat["name"]), _last(pit["name"])
    stand = "L" if str(bat.get("bats", "")).lower().startswith("l") else "R"
    surface, league = surface or {}, league or {}
    plan, wanted = pick(payload)
    pitches = pit["pitches"]

    def lift(cell, key):
        mine, base = surface.get(cell), league.get(cell)
        if cell not in _FAIR_CELLS or not (mine and base and mine.get("read")):
            return None
        return mine[key] - base[key]

    # ---- the pitcher: strike pitch, chase pitch, speed gap -------------
    strike = max((a for a in pitches if (a.get("in_zone_pct") or 0) >= LOOK_STRIKE_MIN_IN_ZONE),
                 key=lambda a: a["share_of_his_pitches_pct"], default=None)
    bait = chase_pitch(payload, surface, league)
    if strike and bait and strike["pitch"] == bait["pitch"]:
        strike = None

    if not pitches:
        plan_full = plan_short = "%s: no pitch-level shape against this side" % pname
    elif bait:
        chase = "%s %s to chase" % (_pitch(bait["pitch"]), bait["location"])
        head = "%s: %s for strikes, %s" % (pname, _pitch(strike["pitch"]), chase) \
            if strike else "%s: %s" % (pname, chase)
        plan_short = head
        gap = (strike["velocity_mph"] - bait["velocity_mph"]) if strike else 0
        if abs(gap) >= LOOK_MIN_SPEED_GAP:
            plan_full = "%s, %d mph %s" % (head, round(abs(gap)),
                                          "slower" if gap > 0 else "harder")
        else:
            plan_full = head
    else:
        first = plan or pitches[0]
        follow = next((a for a in pitches if a["pitch"] != first["pitch"]), None)
        plan_short = "%s: %s %s" % (pname, _pitch(first["pitch"]), first["location"])
        # "mixes in", not "followed by": this is his NEXT MOST-USED pitch,
        # and the bundle has no pitch order. "followed by" read as a
        # sequence, and the 2026-10-03 writer test turned it into "then the
        # slider" on every card - faithful to our words, false about baseball.
        plan_full = plan_short + (", mixes in the %s" % _pitch(follow["pitch"])
                                  if follow else "")

    # ---- the hitter: up to two tendencies, each with its figure -------
    # Candidates of three kinds, each only past its threshold and only in a
    # cell where the pooled league figure is fair (_FAIR_CELLS, via lift):
    # CHASE out of the zone, an in-zone HOLE he misses in, strikes he TAKES.
    def chase_text(cell, with_whiff, lead):
        mine, base = surface[cell], league[cell]
        text = "%schases %s %s (lg %s)" % (
            lead, cell_phrase(cell, stand), _pct(mine["swing"]), _pct(base["swing"]))
        return text + (", misses %s there" % _pct(mine["whiff"]) if with_whiff else "")

    def hole_text(cell, lead):
        return "%smisses %s of swings %s (lg %s)" % (
            lead, _pct(surface[cell]["whiff"]), cell_phrase(cell, stand),
            _pct(league[cell]["whiff"]))

    def take_text(cell, lead):
        return "%stakes strikes %s, swings %s (lg %s)" % (
            lead, cell_phrase(cell, stand), _pct(surface[cell]["swing"]),
            _pct(league[cell]["swing"]))

    chases = sorted((c for c in _RING if (lift(c, "swing") or 0) >= LOOK_MIN_CHASE_LIFT),
                    key=lambda c: -lift(c, "swing"))
    # Chasing exactly where his chase pitch goes is the trap working: first.
    if bait and bait["cell"] in chases:
        chases.remove(bait["cell"])
        chases.insert(0, bait["cell"])
    holes = sorted((c for c in surface if c not in _RING
                    and (lift(c, "whiff") or 0) >= LOOK_MIN_HOLE_LIFT),
                   key=lambda c: -lift(c, "whiff"))
    takes = sorted((c for c in surface if c not in _RING
                    and (lift(c, "swing") or 0) <= -LOOK_MIN_TAKE_DROP),
                   key=lambda c: lift(c, "swing"))

    first = f"{bname}: "
    tend_full = tend_short = second = None
    if chases:
        tend_full = chase_text(chases[0], True, first)
        tend_short = chase_text(chases[0], False, first)
        if holes:
            second = "Also whiffs %s %s (lg %s)" % (
                _pct(surface[holes[0]]["whiff"]), cell_phrase(holes[0], stand),
                _pct(league[holes[0]]["whiff"]))
        elif takes:
            second = take_text(takes[0], "Also ")
        elif len(chases) > 1:
            second = chase_text(chases[1], False, "Also ")
    elif holes:
        tend_full = tend_short = hole_text(holes[0], first)
        if takes:
            second = take_text(takes[0], "Also ")
    elif takes:
        tend_full = tend_short = take_text(takes[0], first)

    # A hitter sits on a pitch IN the zone. pick() can name one whose usual
    # spot is out of it (good contact the rare times he connects - the
    # first run had "Schwarber wants: the splitter below the zone"), which
    # is not what he is looking for. Only strike-zone spots are "wanted".
    cells = [c for c in bat["zone_cells"] if c["where"] not in
             ("above the zone", "below the zone") and not c["where"].startswith("off the plate")]
    wants_xba = None
    if wanted and wanted.get("cell") not in _RING:
        wants = "%s wants: the %s %s" % (bname, _pitch(wanted["pitch"]), wanted["location"])
        there = wanted.get("batter_there") or {}
        wants_xba = (there.get("his_xba_on_contact"), there.get("league_xba_on_contact"))
    elif cells and max(c["his_xba_on_contact"] - (c["league_xba_on_contact"] or 0)
                       for c in cells) >= EXPECT_MIN_XBA_EDGE:
        best = max(cells, key=lambda c: c["his_xba_on_contact"])
        wants = "%s wants: the ball %s" % (bname, best["where"])
        wants_xba = (best["his_xba_on_contact"], best["league_xba_on_contact"])
    elif bat["zone_cells"]:
        wants = "%s: no clear hot zone" % bname
    else:
        # Not "no hot zone": every cell is below the evidence floor - absence
        # of evidence, and the card draws them all hatched.
        wants = "%s: too few swings for a zone read" % bname
    wants_full = wants
    if wants_xba and wants_xba[0] is not None and wants_xba[1] is not None:
        wants_full = "%s (%s xBA, lg %s)" % (wants, _avg(wants_xba[0]), _avg(wants_xba[1]))

    # ---- fit: the richest version that fits, dropping least first -------
    # No heading (account owner, 2026-10-01: not every post opening with the
    # same words); the lines label themselves. The order below is what
    # matters least, first out: the xBA on "wants", the speed gap, the
    # "misses" clause on the chase, and only then the second tendency - the
    # most "nuance" per character, which is what the account owner asked for. ``max_chars`` is the room
    # THIS post has once its own score line is in; LOOK_MAX_CHARS assumes the
    # longest score line there is, which would cost every post its second
    # tendency to protect a 10th-inning, two-on, double-digit game.
    # A pitcher who leans on one group gets the placement version of his
    # line (comment.placement) and a second line on where the group goes -
    # kept ahead of the second hitter tendency when space is short.
    heavy = placement(payload, arsenal, arrows, bait) if pitches else None
    if heavy:
        p_full, p_short, split_full, split_short = heavy
        pitch_options = ["%s\n%s" % (p_full, split_full), "%s\n%s" % (p_full, split_short),
                         "%s\n%s" % (p_short, split_short), p_short]
    else:
        pitch_options = [plan_full, plan_full, plan_short, plan_short]
    variants = (
        (pitch_options[0], tend_full, second, wants_full),
        (pitch_options[0], tend_full, second, wants),
        (pitch_options[1], tend_full, second, wants),
        (pitch_options[1], tend_full, None, wants),
        (pitch_options[2], tend_short, second, wants),
        (pitch_options[2], tend_short, None, wants),
        (pitch_options[3], tend_short, None, wants),
        (pitch_options[3], None, None, wants),
    )
    for plan_line, tend, extra, want in variants:
        hitter = "\n".join(x for x in (tend, extra, want) if x)
        if len("%s\n%s" % (plan_line, hitter)) <= (max_chars or LOOK_MAX_CHARS):
            break
    return hitter, plan_line, "look"


def _request(payload: dict, url: str, model: str, timeout: float,
             derived: tuple[str, str] | None = None,
             audience: int | None = None,
             followup: list[dict] | None = None) -> str:
    # The derived notes ARE the user message - the model is rewriting them,
    # not working from the payload (see SYSTEM_PROMPT). The payload still
    # rides along so the numeric guard's allowed set and the text the model
    # sees come from one object, but it is not what it is asked to read.
    if derived:
        user = "Note one:\n%s\n\nNote two:\n%s" % derived
        user += ("\n\nBegin your note two with these exact words: \"%s\""
                 % _opening_words(derived[1]))
    else:                                    # pragma: no cover - defensive
        user = json.dumps(payload, indent=1)
    body = json.dumps({
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt(audience)},
            {"role": "user", "content": user},
            *(followup or []),
        ],
        # LOW. This is a rewrite, not composition - there is nothing here
        # for sampling to improve, and every fabrication observed came
        # with a flourish attached ("the lowest it's been", "not getting
        # much support from the count"). Not zero, so seventy-odd cards a
        # night do not all read from one handful of sentences.
        "temperature": 0.15,
        "max_tokens": 320,
        # Qwen3 and its siblings are hybrid-reasoning models; left on, the
        # think block wrecks both the latency budget and the output shape.
        # Sent two ways because the two runtimes read different keys and an
        # unknown key is ignored rather than refused.
        "chat_template_kwargs": {"enable_thinking": False},
        "enable_thinking": False,
    }).encode("utf-8")

    request = urllib.request.Request(
        url.rstrip("/") + "/v1/chat/completions", data=body,
        headers={"Content-Type": "application/json",
                 "User-Agent": "mlb-pipeline/livecards"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        parsed = json.loads(response.read())
    return (parsed["choices"][0]["message"]["content"] or "").strip()


# ---- THE ADVICE: what each side should do, in this game state -------------
#
# The product goal (account owner, 2026-10-03): publish what a pitcher or a
# batter would look at before the at-bat, as ONE sentence on what the
# pitcher should do to succeed and ONE on what the batter should do, each
# from the current state of the game. Same division of labour as THE LOOK
# and everything before it: code decides what is true - which pitch, where,
# the figure behind it, what the outs and runners ask for - and a model may
# only reword the result (writer.write_advice), under guards that keep
# every figure exactly.
#
# It is ADVICE, not a forecast: "go for the strikeout with the slider below
# the zone" is what the situation and the numbers recommend, and nothing in
# it says what will happen.

# Pitcher verbs for an at-bat the situation asks nothing special of. The
# first one not used in the last two posts is taken, so a starter's plan,
# shown to most of a lineup, does not open every post with the same words.
ADVICE_VERBS = ("work the", "lean on the", "go to the", "attack with the")

# THE ADVICE's own bars, higher than THE LOOK's (review of the week to
# 2026-10-11). A post that tells a pitcher what to throw makes a claim a
# reader can check, and "Adell misses 21% (lg 19%)" or "Olson 13% (lg 11%)"
# is inside the noise of a display surface shrunk at k=40. A pitch has to
# be a real part of his mix to be the plan; middle-middle is never one.
ADVICE_MIN_SHARE = 15.0
ADVICE_MIN_WHIFF_EDGE = 4.0
ADVICE_MIN_XBA_EDGE = 0.030
MIDDLE_CELL = "Z11"


def game_goals(state: dict | None) -> dict:
    """What the outs, runners, score and inning ask of each side.

    ``state``: {"outs", "bases" (subset of 1B/2B/3B), "lead" (batting
    side's runs minus the other side's), "inning"}. Returns
    {"pitcher": "strikeout" | "grounder" | "escape" | None,
     "batter": tail clause or None}. Only situations baseball agrees on:
    a runner on third with fewer than two out wants a strikeout (a fly ball
    or a slow roller scores him), a runner on first with fewer than two out
    makes a ground ball two outs, two out with a runner in scoring position
    leaves the pitcher one out from escaping. Late, the batter is named as
    the tying or go-ahead run when the arithmetic says he is.
    """
    if not state:
        return {"pitcher": None, "batter": None}
    outs = state.get("outs") or 0
    bases = set(state.get("bases") or ())
    deficit = -(state.get("lead") or 0)
    inning = state.get("inning") or 1
    pitcher = batter = None
    if "3B" in bases and outs < 2:
        pitcher = "strikeout"
        batter = "a fly ball can score the run"
    elif "1B" in bases and outs < 2:
        pitcher = "grounder"
    elif bases & {"2B", "3B"} and outs == 2:
        pitcher = "escape"
        batter = "a hit can score a run"
    if batter is None and inning >= 7:
        # The batter is run number len(bases) + 1 for his side.
        if deficit == len(bases) + 1:
            batter = "he is the tying run"
        elif deficit == len(bases):
            batter = "he is the go-ahead run"
    return {"pitcher": pitcher, "batter": batter}


def _is_low(a: dict) -> bool:
    where = a.get("location") or ""
    return where.startswith("low") or where == "below the zone"


def advice(payload: dict, surface: dict | None = None, league: dict | None = None,
           state: dict | None = None, max_chars: int | None = None,
           recent=()) -> tuple[str, str, str]:
    """(batter sentence, pitcher sentence, "advice").

        Cole: go for the strikeout with the slider below the zone, where Judge chases 41% (lg 34%).
        Judge: lay off the slider below the zone (chases 41%, lg 34%) and look for the 4-seam up over the middle (.391 xBA, lg .310), a fly ball can score the run from third.

    THE PITCHER: which pitch follows from the goal - for a strikeout, the
    chase pitch where this hitter chases, else the pitch he whiffs on; for
    a grounder, a pitch whose usual spot is low; otherwise the plan pitch
    (most whiff edge x usage) or the chase pitch when he chases. Only a
    pitch that is 15%+ of the mix, not middle-middle and not where this
    hitter out-hits the league (see safe()). With none of those: get ahead
    with the strike pitch then the chase pitch, else don't give him
    anything where he does damage. A figure only when it is a real edge:
    his whiff rate there, or the pitcher's own miss rate on a strikeout
    pitch - never just how often the pitcher throws it.

    THE BATTER: what to lay off (where he chases exactly where the chase
    pitch goes, or his biggest chase), strikes he should not take, and what
    to look for (the pitch with the most xBA edge in the zone), then what
    the situation asks of him. Clauses drop, least useful first, until both
    sentences fit ``max_chars``.
    """
    bat, pit = payload["batter"], payload["pitcher"]
    bname, pname = _last(bat["name"]), _last(pit["name"])
    stand = "L" if str(bat.get("bats", "")).lower().startswith("l") else "R"
    surface, league = surface or {}, league or {}
    pitches = pit["pitches"]
    _, wanted = pick(payload)
    goals = game_goals(state)

    def lift(cell, key):
        mine, base = surface.get(cell), league.get(cell)
        if cell not in _FAIR_CELLS or not (mine and base and mine.get("read")):
            return None
        return mine[key] - base[key]

    # WHERE THE PITCHER MAY BE SENT (review of the week to 2026-10-11). The
    # pitcher line used to choose on whiff edge alone, so it sent him to the
    # hitter's damage: 10 of ~100 posts told the batter to hunt the very
    # pitch and spot the pitcher was told to throw ("Vesia: work the 4-seam
    # up over the middle ... Olson: hunt the 4-seam up over the middle"),
    # and 12 told a pitcher to throw middle-middle. A pitch he is told to
    # use must be one he throws (ADVICE_MIN_SHARE: "the sinker off the plate
    # inside, which he throws 5% of the time" went out twice), not the
    # heart of the plate, and not a spot where this hitter out-hits the
    # league - the same bar that makes a spot worth hunting.
    def safe(a) -> bool:
        return bool(a) and ((a.get("share_of_his_pitches_pct") or 0) >= ADVICE_MIN_SHARE
                            and a.get("cell") != MIDDLE_CELL
                            and (xba_edge(a) or 0) < EXPECT_MIN_XBA_EDGE)

    usable = [a for a in pitches if safe(a)]
    plan = max((a for a in usable if (whiff_edge(a) or 0) >= ADVICE_MIN_WHIFF_EDGE),
               key=lambda a: a["share_of_his_pitches_pct"] * whiff_edge(a), default=None)
    strike = max((a for a in usable if (a.get("in_zone_pct") or 0) >= LOOK_STRIKE_MIN_IN_ZONE),
                 key=lambda a: a["share_of_his_pitches_pct"], default=None)
    bait = chase_pitch(payload, surface, league)
    bait = bait if safe(bait) else None
    bait_lift = lift(bait["cell"], "swing") if bait else None
    trap = bool(bait and (bait_lift or 0) >= LOOK_MIN_CHASE_LIFT)

    # The spot this hitter does damage, if a real one: what he is told to
    # hunt, and what the pitcher is told to stay out of when nothing else
    # is worth saying.
    hunt = hot = None
    cells = [c for c in bat["zone_cells"] if c["where"] not in
             ("above the zone", "below the zone") and not c["where"].startswith("off the plate")]
    if wanted and wanted.get("cell") not in _RING and (xba_edge(wanted) or 0) >= ADVICE_MIN_XBA_EDGE:
        hunt = wanted
    elif cells:
        best = max(cells, key=lambda c: c["his_xba_on_contact"] - (c["league_xba_on_contact"] or 0))
        if best["his_xba_on_contact"] - (best["league_xba_on_contact"] or 0) >= ADVICE_MIN_XBA_EDGE:
            hot = best

    # ---- the pitcher ---------------------------------------------------
    verb, choice = None, None
    if goals["pitcher"] == "strikeout":
        # Never the strike pitch by default: "go for the strikeout with the
        # cutter middle-middle" was the first trial's version. Without a
        # chase or whiff edge on this hitter, his own best swing-and-miss
        # pitch among those he may be sent to.
        own_best = max((a for a in usable if a.get("his_whiff_pct_per_swing") is not None),
                       key=lambda a: a["his_whiff_pct_per_swing"], default=None)
        choice = bait if trap else (plan or bait or own_best)
        verb = "go for the strikeout with the" if choice else None
    elif goals["pitcher"] == "grounder":
        low = next((a for a in [plan, strike, *usable] if a and _is_low(a)), None)
        if low:
            choice, verb = low, "get the ground ball with the"
    elif goals["pitcher"] == "escape" and bait:
        choice, verb = bait, "make him chase the"
    if choice is None:
        choice = plan or (bait if trap else None)
    if choice is not None and verb is None:
        used = [r for r in list(recent)[-2:] if r]
        verb = next((v for v in ADVICE_VERBS
                     if not any(("%s: %s" % (pname, v)) in r for r in used)), ADVICE_VERBS[0])

    if choice:
        head = "%s: %s %s %s" % (pname, verb, _pitch(choice["pitch"]), choice["location"])
        there = choice.get("batter_there") or {}
        # One figure per fact: a chase rate the batter's sentence quotes is
        # not repeated here (Snell/Harris carried "chases 51%, lg 34%" twice).
        if (whiff_edge(choice) or 0) >= ADVICE_MIN_WHIFF_EDGE:
            proof = ", where %s misses %s of swings (lg %s)" % (
                bname, _pct(there["his_whiff_pct_per_swing"]),
                _pct(there["league_whiff_pct_per_swing"]))
        elif (goals["pitcher"] == "strikeout" and not (choice is bait and trap)
              and choice.get("his_whiff_pct_per_swing")):
            proof = ", his best miss pitch (%s of swings)" % _pct(choice["his_whiff_pct_per_swing"])
        else:
            # Never "which he throws X% of the time": that is his usage, not
            # a reason, and it stood in for one on 38 posts in a week.
            proof = ""
        pitcher_options = [head + proof + ".", head + "."]
    elif strike and bait and strike is not bait:
        pitcher_options = ["%s: get ahead with the %s %s, then the %s %s." % (
            pname, _pitch(strike["pitch"]), strike["location"],
            _pitch(bait["pitch"]), bait["location"])]
    elif hunt or hot:
        # Nothing to attack with, but somewhere not to go - the spot the
        # batter's sentence tells him to hunt, figure and all.
        pitcher_options = ["%s: don't give %s anything %s." % (
            pname, bname, hunt["location"] if hunt else hot["where"])]
    elif strike:
        pitcher_options = ["%s: get ahead with the %s %s." % (
            pname, _pitch(strike["pitch"]), strike["location"])]
    else:
        pitcher_options = ["%s: no clear edge on %s." % (pname, bname)]

    # ---- the batter ----------------------------------------------------
    lay_off = take_where = None
    if trap:
        lay_off = "lay off the %s %s (chases %s, lg %s)" % (
            _pitch(bait["pitch"]), bait["location"], _pct(surface[bait["cell"]]["swing"]),
            _pct(league[bait["cell"]]["swing"]))
    else:
        chases = sorted((c for c in _RING if (lift(c, "swing") or 0) >= LOOK_MIN_CHASE_LIFT),
                        key=lambda c: -lift(c, "swing"))
        takes = sorted((c for c in surface if c not in _RING
                        and (lift(c, "swing") or 0) <= -LOOK_MIN_TAKE_DROP),
                       key=lambda c: lift(c, "swing"))
        if chases:
            c = chases[0]
            lay_off = "lay off pitches %s (chases %s, lg %s)" % (
                cell_phrase(c, stand), _pct(surface[c]["swing"]), _pct(league[c]["swing"]))
        elif takes:
            c = takes[0]
            lay_off = "don't take strikes %s (swings %s, lg %s)" % (
                cell_phrase(c, stand), _pct(surface[c]["swing"]), _pct(league[c]["swing"]))
            take_where = cell_phrase(c, stand)

    look_for = look_short = None
    # Never the spot the pitcher was just sent to (safe() already keeps him
    # out of the hitter's damage; this is the same rule from the other side).
    if hunt and not (choice and hunt.get("cell") == choice.get("cell")):
        there = hunt.get("batter_there") or {}
        look_short = "hunt the %s %s" % (_pitch(hunt["pitch"]), hunt["location"])
        mine, base = there.get("his_xba_on_contact"), there.get("league_xba_on_contact")
        look_for = look_short + (" (%s xBA, lg %s)" % (_avg(mine), _avg(base))
                                 if mine is not None and base is not None else "")
    elif hot and not (choice and choice.get("location") == hot["where"]):
        look_short = "hunt the ball %s" % hot["where"]
        look_for = look_short + " (%s xBA, lg %s)" % (_avg(hot["his_xba_on_contact"]),
                                                      _avg(hot["league_xba_on_contact"]))

    # "don't take strikes middle-middle and look for the ball middle-middle"
    # says one thing twice: the take clause already sends him there.
    if take_where and look_short and look_short.endswith(take_where):
        look_for = look_short = None
    tail = goals["batter"]

    # No read on the hitter's own surface: say what the PITCHER's shape
    # tells him instead - his chase pitch and how rarely it is a strike, or
    # the pitch he throws for strikes - rather than "no clear zone read".
    if not (lay_off or look_for) and bait and bait.get("in_zone_pct") is not None:
        # "only": the figure is how rarely it is in the zone, which is why to
        # lay off it. Without the word it read as a plus for the pitch.
        lay_off = "lay off the %s %s (in the zone only %s of the time)" % (
            _pitch(bait["pitch"]), bait["location"], _pct(bait["in_zone_pct"]))
    # ...but never "hunt" the very pitch the pitcher is told to attack with:
    # the two sentences would argue with each other.
    # (With no choice the pitcher's sentence is built from the strike pitch.)
    if (not (lay_off or look_for) and strike and choice and strike is not choice
            and strike.get("in_zone_pct") is not None):
        look_short = look_for = "hunt the %s %s (in the zone %s of the time)" % (
            _pitch(strike["pitch"]), strike["location"], _pct(strike["in_zone_pct"]))

    def sentence(*parts, end=None):
        body = " and ".join(p for p in parts if p)
        if not body:
            body = ("too few swings for a zone read" if not bat["zone_cells"]
                    else "no clear zone read")
        # A semicolon, not a comma: the situation is its own clause, and a
        # comma there was a splice ("..., he is the tying run").
        return "%s: %s%s." % (bname, body, "; %s" % end if end else "")

    batter_options = [
        sentence(lay_off, look_for, end=tail),
        sentence(lay_off, look_short, end=tail),
        sentence(lay_off or look_for, end=tail),
        sentence(lay_off or look_short, end=tail),
        sentence(lay_off, look_short),
        sentence(lay_off or look_short),
    ]
    # What the game state asks for is the point of the sentence, so the
    # batter's situation clause outlasts the pitcher's figure: every
    # combination that keeps it is tried before any that drops it.
    limit = max_chars or ADVICE_MAX_CHARS
    with_tail, without = batter_options[:4], batter_options[4:]
    for group in (with_tail, without):
        for p_line in pitcher_options:
            for b_line in group:
                if len(p_line) + 1 + len(b_line) <= limit:
                    return b_line, p_line, "advice"
    return batter_options[-1], pitcher_options[-1], "advice"


ADVICE_MAX_CHARS = 215


def advice_is_empty(hitter: str, pitcher: str) -> bool:
    """Whether THE ADVICE found nothing to say on either side - "no clear
    edge" for the pitcher and no read on the hitter. Since the 2026-10-11
    bars that is about one matchup in nine, and a post of two shrugs is not
    a post (the phone still gets the card)."""
    return (pitcher.rstrip(".").split(": ", 1)[-1].startswith("no ")
            and any(s in hitter for s in ("no clear zone read", "too few swings")))


def system_prompt(audience: int | None = None) -> str:
    """SYSTEM_PROMPT, with the reading club's voice appended when it has one.

    Appended, never merged: the rules come first and stay whole, so a
    voice cannot soften one of them by sitting in the middle.
    """
    voice = AUDIENCE_VOICE.get(audience)
    return SYSTEM_PROMPT + ("\n" + voice + "\n" if voice else "")


_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")

# A period that ends a name, not a sentence. "George Lombard Jr. misses
# 27.7% ..." split after "Jr." into two "sentences", the tail carried a
# figure, and the draft was refused as too long - every draft for every
# Jr. on 2026-09-30, the model's sentence was fine. Initials ("J.P.
# Crawford") are the same trap. Masked before the split, restored after.
_NAME_PERIOD = re.compile(r"\b(Jr|Sr|St|Mr|Dr|vs|[A-Z])\.(?=\s)")
_MASK = "\ue000"       # private-use, never in a read

# A read may spend one comma and no more. The card is glanced at beside
# the numbers it describes, and a second comma is reliably a second clause
# the reader does not need. The derived prose is written to this budget,
# so the model has an example to follow and the fallback always complies.
MAX_COMMAS = 1

# The two reads together, in characters, as the post carries them. A post
# is 280 and the score line under the read runs to about 60 ("Bot 10th ·
# PHI 10 – ATL 10 · 2 outs · runners on 1st & 3rd"), so about 218 is left.
# Over it, widecard.tweet_text cuts the read mid-sentence - which on
# 2026-10-01 cut "compared to a league average of .363" down to "compared
# to a…", dropping the very figure every other guard exists to keep. A
# rewrite may still be as long as the derived text it replaces, so the
# model can never make a read longer than the fallback would have been.
MAX_READ_CHARS = 210

# Two pitcher reads opening with the same first words read as a template,
# however different the rest is - "Expect Nola to lean" and "Expect Nola to
# use" are the same post to a reader. Three words is the unit.
OPENING_WORDS = 3


def _one_sentence(text: str) -> str | None:
    """Trim a rewrite to its first sentence, or refuse it.

    The prompt asks for one sentence; this is what makes that true rather
    than requested. Keeping the first sentence is safe only when the rest
    carries no information the first does not - so if the tail contains a
    figure, the rewrite has spread the numbers across sentences and
    trimming would silently drop one. That is worse than plain prose, so
    it falls back instead.

    Decimal points are why the split looks at whitespace after the stop:
    "0.363" must not end a sentence.
    """
    text = text.strip()
    if not text:
        return None
    masked = _NAME_PERIOD.sub(lambda m: m.group(1) + _MASK, text)
    parts = [part.replace(_MASK, ".") for part in _SENTENCE_SPLIT.split(masked)]
    if len(parts) == 1:
        return text
    tail = " ".join(parts[1:])
    if _NUMBER.search(tail):
        return None
    return parts[0]


def _split_paragraphs(text: str) -> tuple[str, str] | None:
    # Strip a think block if one arrives anyway, then take the first two
    # non-empty paragraphs. A model that ignored the two-paragraph
    # instruction is treated as a failure rather than reformatted.
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    if len(paragraphs) < 2:
        return None
    return paragraphs[0], paragraphs[1]


def expectation(payload: dict) -> tuple[str, str, str]:
    """(hitter read, pitcher read, "derived") - the expectation reads as
    written, NOT sent through the model.

    Measured 2026-09-30 on 20 of that night's matchups: told in the prompt
    to keep "Expect" and "is looking for", and checked and retried on it,
    Qwen3-8B still rewrote 17 of 20 into plain description ("Gamboa throws
    sliders low and away") - its own rules forbid predictions, and an
    expectation reads to it as one. These sentences are already plain
    English built from checked numbers; the rewrite only ever made
    telegraphic notes readable, and these are not telegraphic. generate()
    is kept for that job.
    """
    payload = dict(payload)
    payload.pop("audience", None)
    batter_text, pitcher_text = derive(payload)
    return batter_text, pitcher_text, "derived"


def generate(payload: dict, url: str | None = None, model: str | None = None,
             timeout: float | None = None,
             recent: list[str] | None = None) -> tuple[str, str, str]:
    """Return (batter read, pitcher read, source).

    ``source`` is "model", "model(retry)" (the corrected second draft) or
    one of several "fallback:<reason>" values, so
    a night's logs say how often the endpoint actually contributed. Never
    raises: every failure resolves to the derived text.

    ``recent`` is what tonight's posts already said about this pitcher,
    most recent last. The derived read takes a sentence shape that opens
    differently from the last two, and the model must keep that opening -
    the code guarantees the variety, the model only polishes the rest.
    Asked to vary the opening itself, Qwen3-8B drifted back to "Expect
    Nola to ..." and spent its one retry there (6 of 9 fell back).
    """
    # The audience is not a figure. Taken out before the guard walks the
    # payload, so a club id of 119 can never license a "119" in a read.
    payload = dict(payload)
    audience = payload.pop("audience", None)
    avoid = [_opening(r) for r in (recent or [])[-2:]]
    fallback = derive(payload, avoid)
    url = config.CARDS_COMMENT_URL if url is None else url
    if not url:
        return fallback[0], fallback[1], "fallback:disabled"

    model = model or config.CARDS_COMMENT_MODEL
    timeout = config.CARDS_COMMENT_TIMEOUT if timeout is None else timeout

    # ONE RETRY, told what was wrong. Every guard below is a rule the
    # prompt already states and the model breaks anyway - about one draft
    # in four on the live cards through 2026-09-30, a comma budget overrun
    # most often. Named back to it ("note one has 2 commas"), Qwen3-8B
    # fixes the one thing it was told about. The guards are unchanged:
    # the second draft passes all of them or the card takes the derived
    # text, exactly as before. Both attempts share one timeout, so a retry
    # can never make a card later than a slow first answer already could.
    deadline = time.monotonic() + timeout
    followup: list[dict] = []
    reason = "fallback:shape"
    for attempt in range(2):
        remaining = deadline - time.monotonic()
        if attempt and remaining < 1:
            break
        try:
            raw = _request(payload, url, model, remaining, derived=fallback,
                           audience=audience, followup=followup)
        except (urllib.error.URLError, OSError, KeyError, ValueError, TimeoutError) as exc:
            if attempt:
                break
            return fallback[0], fallback[1], "fallback:unreachable(%s)" % type(exc).__name__

        reads, reason, correction = _check(raw, payload, fallback)
        if reads:
            return reads[0], reads[1], "model" if attempt == 0 else "model(retry)"
        followup = [{"role": "assistant", "content": raw},
                    {"role": "user", "content": correction}]

    return fallback[0], fallback[1], reason


def _opening(text: str, words: int = OPENING_WORDS) -> str:
    """The first words, normalised - what two sentences are compared on."""
    return " ".join(re.findall(r"[a-z0-9']+", text.lower())[:words])


def _opening_words(text: str, words: int = OPENING_WORDS) -> str:
    """The first words as written, to hand the model verbatim."""
    return " ".join(text.split()[:words])


def _check(raw: str, payload: dict, fallback: tuple[str, str]
           ) -> tuple[tuple[str, str] | None, str, str]:
    """Run every guard over one draft.

    Returns (reads, "", "") when it passes, else (None, the fallback
    reason the log shows, the correction the retry sends the model).
    """
    split = _split_paragraphs(raw)
    if split is None:
        return None, "fallback:shape", (
            "That was not two paragraphs. Reply with exactly two short "
            "paragraphs separated by a blank line: note one, then note two.")

    ok, offender = numbers_are_supported("\n".join(split), _allowed_numbers(payload))
    if not ok:
        return None, "fallback:unsupported_number(%s)" % offender, (
            "%s is not a figure in the notes. Use only the numbers the "
            "notes give, written as they appear." % offender)

    # One sentence each, enforced rather than merely asked for.
    trimmed = tuple(_one_sentence(part) for part in split)
    if any(part is None for part in trimmed):
        return None, "fallback:too_long", (
            "Each note must be ONE sentence, with every figure in that "
            "sentence. Rewrite both as one sentence each.")

    # And at most one comma. Enforced for the same reason the sentence
    # count is: the instruction alone does not hold, and the derived text
    # already satisfies it, so refusing costs a phrasing and nothing else.
    # Checked rather than trimmed - a comma cannot be removed without
    # rewriting the clause around it, which is the model's job, not this
    # function's.
    over = [("one", "two")[i] for i, part in enumerate(trimmed)
            if part.count(",") > MAX_COMMAS]
    if over:
        return None, "fallback:too_many_commas", (
            "Note %s has more than one comma. Rewrite it with at most one "
            "comma - join clauses with \"and\" or \"but\", or cut one. "
            "Keep every figure. Reply with both notes again." % " and ".join(over))

    # EVERY NUMBER IN THE NOTE MUST SURVIVE THE REWRITE. The guard above
    # stops numbers being invented; this stops them being lost, and the
    # two together mean the rewrite carries exactly the figures the
    # derivation chose.
    #
    # It is not a stylistic rule. Squeezed for brevity, the model dropped
    # a league figure and rewrote what was left as a difference: "batters
    # miss it 23.9% against a league 21.7%" came back as "batters miss it
    # 23.9% more than the league average", which states a 23.9-point gap
    # where the real gap is 2.2. Both remaining numbers were legitimate,
    # the comma budget was met, and the sentence was false.
    for rewritten, note in zip(trimmed, fallback):
        missing = _dropped_numbers(note, rewritten)
        if missing:
            return None, "fallback:dropped_number(%s)" % missing[0], (
                "The figure %s was left out. Every number in the notes must "
                "appear in your rewrite, each with what it measures." % missing[0])

    # THE EXPECTATION MUST SURVIVE TOO. On the first test of these reads
    # (2026-09-30) the rewrite turned "Expect Gamboa to work the slider low
    # and away" into "Gamboa throws sliders low and away" - every number
    # kept, and exactly the thing the read exists to say gone.
    for rewritten, note in zip(trimmed, fallback):
        for phrase in ("expect", "looking for"):
            if phrase in note.lower() and phrase not in rewritten.lower():
                return None, "fallback:lost_expectation", (
                    "Keep the expectation: a note that says '%s' must still say "
                    "'%s'. Rewrite both notes again." % (phrase, phrase))

    # A WHIFF RATE IS PER SWING, and "of the time" makes it per pitch. With
    # the expectation kept (2026-10-01), the commonest surviving error was
    # "Yastrzemski whiffs 25.1% of the time" - every number right, the
    # statistic relabelled. A share of pitches ("throws it 37.9% of the
    # time") is the one place the phrase is true, so only a whiff note is
    # held to it.
    for rewritten, note in zip(trimmed, fallback):
        if "whiffs" in note.lower() and "of the time" in rewritten.lower():
            return None, "fallback:relabelled_whiff", (
                "A whiff rate is per swing, not 'of the time'. Say he whiffs "
                "that rate there, or misses that share of his swings. Rewrite "
                "both notes again.")

    # AN xBA IS EXPECTED, NOT ACHIEVED. The same run turned ".362 xBA there"
    # into "where he's hit .362" - a model estimate on contact restated as
    # his actual average. The label has to survive, in either spelling.
    for rewritten, note in zip(trimmed, fallback):
        low = rewritten.lower()
        if "xba" in note.lower() and "xba" not in low and "expected" not in low:
            return None, "fallback:relabelled_xba", (
                "An xBA is an expected batting average, not what he has hit. "
                "Keep calling it xBA. Rewrite both notes again.")

    # AND IT MUST FIT THE POST. Checked last, so a draft is refused for
    # length only once it is otherwise correct, and the retry is told the
    # one thing to fix.
    length = len(trimmed[0]) + 1 + len(trimmed[1])
    limit = max(MAX_READ_CHARS, len(fallback[0]) + 1 + len(fallback[1]))
    if length > limit:
        return None, "fallback:too_long_for_post", (
            "Together the two notes are %d characters; they must be at most "
            "%d. Cut words, not figures - 'league .363' instead of 'compared "
            "to a league average of .363'. Rewrite both notes again."
            % (length, limit))

    # NOTE TWO KEEPS THE OPENING IT WAS GIVEN. derive chose it to differ
    # from tonight's last two posts about this pitcher; a rewrite that
    # swaps it back to "Expect Nola to ..." undoes exactly that.
    if _opening(trimmed[1]) != _opening(fallback[1]):
        return None, "fallback:changed_opening", (
            "Note two must begin with exactly \"%s\". Keep every figure. "
            "Rewrite both notes again." % _opening_words(fallback[1]))

    return (trimmed[0], trimmed[1]), "", ""
