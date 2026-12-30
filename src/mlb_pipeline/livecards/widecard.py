"""The 16:9 Zone card, for posting.

A SECOND OUTPUT FORMAT, not a replacement. The tall five-section card is
what the ntfy push sends: a reader who has opened a notification will
scroll, and the detail rewards them. A timeline reader will not, and the
tall card is the wrong shape for one - at 928x2576 a single image is
cropped to 16:9 in the feed, so a scrolling reader sees the status bar
and two names with everything that took the work behind a tap.

THE ARTWORK IS `templates/zone_card.html`, approved 2026-09-20 and used
verbatim. This module computes the numbers it asks for and nothing else;
see zonetemplate.py for why the split is kept that strict. The geometry
below is a port of the design's own `renderVals`, with two differences,
both deliberate:

  - it is driven by REAL data - the hitter's thirteen measured cells, the
    pitcher's actual trajectories, the model's projection - where the
    design carried sample values;
  - the arcs come from `zoneplot.trajectory`, so the curve on the card is
    the same parabola the tall card draws, foreshortened the same way.

The design's coordinate space is exactly 2x zoneplot's - x in [-2.1, 2.1]
over 580px against zoneplot's 290.2, z in [-0.75, 1.75] over 662 against
331.2 - so `sx`/`sy` here are the design's own and the normalised values
are mapped through them rather than either side being rescaled by hand.
"""
from __future__ import annotations

import math
import re
import statistics

from .. import config
from . import zoneplot, zonetemplate
from .render import NO_BF_YET, NO_PA_YET, OUTCOMES

# Authored size. 16:9 is what a timeline shows uncropped.
WIDTH = 1600
HEIGHT = 900

# The design's zone space, and the CSS box it is displayed in. S is the
# ratio between them: the SVG draws in 580x662 while the value labels and
# ball numbers are HTML positioned over a 560x640 box, so anything that
# has to line up across the two is multiplied by it.
VIEW_X0, VIEW_X1 = -2.1, 2.1
VIEW_Z0, VIEW_Z1 = -0.75, 1.75
ZONE_W, ZONE_H = 580.0, 662.0
S = 560.0 / 580.0

GROUP_COLOR = {"FB": "#3b5bbf", "BRK": "#a3237e", "OFF": "#b8690f"}

# The outcome strip, in the same three parts the figures above it use -
# it carried seven (strikeout, ground out, air out, walk, hit, home run,
# other), a second taxonomy on one card, and at timeline size seven
# narrow unlabelled blocks say nothing. Strikeout / in play / on base is
# the whole plate appearance in the terms a reader already has from the
# figures, and all three labels fit inside their segments on almost every
# card. Home run and hit-by-pitch count as reaching base, as they do in
# the "reaches base" figure, so the strip and the figure agree.
OUTCOME_BUCKETS = [
    ("K", "K", "#c0442a", ("K",)),
    ("PLAY", "In play", "#00918a", ("GB", "AIR")),
    ("ON", "On base", "#4f9a3c", ("BB", "HIT", "HR", "HBP")),
]

# The outcome strip's geometry, from the template: the right column is
# 1600 less 2x40 padding, the 560 zone and the 36 gutter, and segments
# sit 4px apart.
STRIP_WIDTH = WIDTH - 2 * 40 - 560 - 36
STRIP_GAP = 4
# Strip labels are IBM Plex Mono 26px with .04em tracking. A monospaced
# face makes a label's width exact arithmetic: every glyph advances 0.6em.
STRIP_CHAR_PX = 26 * (0.60 + 0.04)
STRIP_LABEL_SLACK = 16

# Pitches drawn, and listed under the pitcher: every pitch he throws to
# this side at least EXPECT_MIN_SHARE (10%) of the time, up to the five
# zoneplot.ordered_arrows allows. Was a flat three until 2026-09-30, which
# hid up to 40% of a deep starter's mix (Fried vs RHB: changeup 16%,
# sinker 12%, sweeper 10%) - and the written read, which considers every
# pitch, could name one the card did not show. The same 10% bar the read
# uses for its plan and look, so it never can. (An earlier version still
# drew five and named three, so two balls matched nothing on the card;
# drawn and listed are one list.)
from .comment import EXPECT_MIN_SHARE as DRAW_MIN_SHARE


def drawn_arrows(arrows: list[dict]) -> list[dict]:
    """The pitches the card draws and lists, from zoneplot.ordered_arrows."""
    return [a for a in arrows if (a.get("mix") or 0) >= DRAW_MIN_SHARE] or arrows[:1]

# What each pitch is CALLED on the card. Statcast's codes (FF, SI, ST)
# are a data-entry key, not a language: shown on the balls from
# 2026-09-22, they had to be asked about. These are the words a broadcast
# uses, short enough for a tag on the picture. Anything unlisted falls
# back to Statcast's own name for it.
PITCH_NAMES = {
    "FF": "4-Seam", "FA": "Fastball", "SI": "Sinker", "FC": "Cutter",
    "SL": "Slider", "ST": "Sweeper", "SV": "Slurve", "CU": "Curve",
    "KC": "K-Curve", "CS": "Curve", "CH": "Changeup", "FS": "Splitter",
    "FO": "Forkball", "SC": "Screwball", "KN": "Knuckler", "EP": "Eephus",
}

# A pitch tag's size in the zone's 560x640 CSS space, for keeping tags off
# the cell values and off each other: Archivo 700 at 16px runs about 9.2px
# a glyph, plus the pill's padding and its 3px paper border.
TAG_CHAR_PX = 9.2
TAG_PAD_PX = 24.0
TAG_HALF_HEIGHT = 15.0


def pitch_name(row: dict) -> str:
    """The card's word for a pitch: the broadcast name, not the code."""
    return PITCH_NAMES.get(row.get("type") or "") or row.get("name") or row.get("type") or "?"


# A post is at most 280 characters, and the read is what goes in it.
POST_MAX_CHARS = 280

# Team colour and abbreviation by StatsAPI team id - the bundle carries
# the id for every player. Colours only, never a logo: a club's colour is
# a fact about it, its mark is a trademark. A fan scrolling past has to
# see at a glance which man is theirs; the card named nobody's club.
TEAMS = {
    108: ("LAA", "#ba0021"), 109: ("ARI", "#a71930"), 110: ("BAL", "#df4601"),
    111: ("BOS", "#bd3039"), 112: ("CHC", "#0e3386"), 113: ("CIN", "#c6011f"),
    114: ("CLE", "#00385d"), 115: ("COL", "#33006f"), 116: ("DET", "#0c2340"),
    117: ("HOU", "#eb6e1f"), 118: ("KC", "#004687"), 119: ("LAD", "#005a9c"),
    120: ("WSH", "#ab0003"), 121: ("NYM", "#002d72"), 133: ("ATH", "#003831"),
    134: ("PIT", "#fdb827"), 135: ("SD", "#2f241d"), 136: ("SEA", "#0c2c56"),
    137: ("SF", "#fd5a1e"), 138: ("STL", "#c41e3a"), 139: ("TB", "#092c5c"),
    140: ("TEX", "#003278"), 141: ("TOR", "#134a8e"), 142: ("MIN", "#002b5c"),
    143: ("PHI", "#e81828"), 144: ("ATL", "#ce1141"), 145: ("CWS", "#27251f"),
    146: ("MIA", "#00a3e0"), 147: ("NYY", "#0c2340"), 158: ("MIL", "#12284b"),
}

# Below this many plate appearances a hitter's season rates are too noisy
# to compare a projection against, so the figures compare against the
# league instead and say so. At 19 PA a strikeout rate's sampling error
# is ~9.5 points; at 100 it is ~4.1, under the 5.7-point spread a real
# matchup moves it by. The case that set it: a 19-PA hitter whose 9
# strikeouts made a "47.4% season rate", so his card led with
# "23.1% down 24.3 vs season" - a story made entirely of noise.
MIN_PA_FOR_SEASON_BASE = 100

# The bar a card has to clear to go to X. Below it the card is a league
# average wearing a player's name - 2026-09-30, Nate Eaton: 60 PA, every
# zone cell a dash, the hero "vs league". Measured on that game's bundle
# the line falls in a gap: the two hitters under 100 PA had 0 and 1
# readable cells, every other hitter 170+ PA and 7+ cells. Such a card
# still goes to ntfy; only the public post is held back.
MIN_READ_CELLS_TO_POST = 4
MIN_BF_TO_POST = 100


# How a finished plate appearance reads in one of the trip boxes. Outs of
# every kind are "out": the box is 138px wide, and the story is on base or
# not, not which fielder.
_RESULT_CODE = {
    "strikeout": "K", "strikeout_double_play": "K",
    "walk": "BB", "intent_walk": "IBB", "hit_by_pitch": "HBP",
    "single": "1B", "double": "2B", "triple": "3B", "home_run": "HR",
    "catcher_interf": "CI",
}

ORDINALS = {1: "1st", 2: "2nd", 3: "3rd"}


def _nth(n: int) -> str:
    return ORDINALS.get(n, "%dth" % n)


def result_code(event_type: str | None) -> str:
    return _RESULT_CODE.get(event_type or "", "out")


def short_name(name: str) -> str:
    """"Gray" for "Sonny Gray", "McCullers" for "Lance McCullers Jr."."""
    parts = [w for w in (name or "").split()
             if w.rstrip(".") not in ("Jr", "Sr", "II", "III", "IV")]
    return parts[-1] if parts else (name or "")


# A trip's strikeout chance has to move at least this much from the first
# look before the post mentions it. Under a point is inside the model's
# own noise and reads as a story that is not there.
TRIP_K_MOVE_TO_SAY = 1.0

# From this inning on, a reliever's card says nothing about times through
# the order - not the boxes, not the post's trip line. A late arm sees each
# hitter once, so "1st time facing" is true of every card he gets and says
# nothing (account owner, 2026-09-30). A starter keeps it all game: his
# third look is the whole point of the boxes.
LATE_RELIEF_INNING = 6


def trip_line(pitcher_name: str, count: int, card: dict) -> str | None:
    """What the post says about times through the order, or None.

    Only what changes the expectation for THIS at-bat: which look it is and
    how the projected strikeout chance has moved since the first. Nothing
    on a first look, and no recap of earlier results - the first version
    ended "2nd time facing Fried tonight: out", posted as the at-bat began,
    and read as a call on it (2026-09-30, 849848 ab25; the out was his
    2nd-inning flyout). Written in Python, not by the model: the figures
    come straight off the card.
    """
    if count < 2:
        return None
    line = "%s time facing %s" % (_nth(count), short_name(pitcher_name))
    k = OUTCOMES.index("K")
    first, now = card["t"].get("1"), card["t"].get(str(min(count, 3)))
    if first and now and abs(now[k] - first[k]) >= TRIP_K_MOVE_TO_SAY:
        # Short on purpose: the post's 280 characters go to the read first.
        line += " · strikeout chance %.1f%% → %.1f%%" % (first[k], now[k])
    return line


def _trips(card: dict, trip: int, meetings: list[str] | None) -> list[dict]:
    """The three trip boxes beside the hero.

    Each shows that trip's projected strikeout chance - the figure the
    times-through-order effect moves most, a median 3.8 points down from
    the first trip to the third across 512 matchups on 2026-09-30 - so the
    row reads as the pitcher's edge wearing off. A trip already played
    shows how it went; the current one is the dark box; one still to come
    is muted. A fourth look and beyond is the model's third trip, so the
    last box says "3rd+".
    """
    k = OUTCOMES.index("K")
    played = list(meetings or [])
    boxes = []
    for n in (1, 2, 3):
        projected = card["t"].get(str(n))
        label = _nth(n) + ("+" if n == 3 else "")
        if n < trip:
            mark = played[n - 1] if n - 1 < len(played) else "·"
            style = dict(bg="#eef2f5", ink="#16212b", sub="#55636d", border="#cfd9df")
        elif n == trip:
            mark = "NOW"
            style = dict(bg="#16212b", ink="#ffffff", sub="#c9d3da", border="#16212b")
        else:
            mark = ""
            style = dict(bg="#ffffff", ink="#8a969f", sub="#8a969f", border="#dbe2e7")
        boxes.append(dict(
            label=label.upper(), mark=mark,
            k="%.1f%% K" % projected[k] if projected else "-",
            **{key: zonetemplate.raw(v) for key, v in style.items()}))
    return boxes


def thin_reason(bundle: dict, batter_id: int, pitcher_id: int) -> str | None:
    """Why this matchup has no story worth posting, or None if it has one."""
    b = bundle["batters"].get(str(batter_id)) or bundle["batters"][batter_id]
    p = bundle["pitchers"].get(str(pitcher_id)) or bundle["pitchers"][pitcher_id]
    if b.get("pa", 0) < MIN_PA_FOR_SEASON_BASE:
        return "%s has %d PA" % (b["name"], b.get("pa", 0))
    read = sum(1 for c in zoneplot.batter_cells(bundle, batter_id) if c["read"])
    if read < MIN_READ_CELLS_TO_POST:
        return "%s has %d readable zone cells" % (b["name"], read)
    if p.get("bf", 0) < MIN_BF_TO_POST:
        return "%s has %d BF" % (p["name"], p.get("bf", 0))
    if not zoneplot.ordered_arrows(bundle, pitcher_id, b["stand"]):
        return "%s has no pitches to draw" % p["name"]
    return None


def sx(x: float) -> float:
    return (x - VIEW_X0) / (VIEW_X1 - VIEW_X0) * ZONE_W


def sy(z: float) -> float:
    return (VIEW_Z1 - z) / (VIEW_Z1 - VIEW_Z0) * ZONE_H


def _ramp(delta_pp: float) -> str:
    """The surface fill. Identical to zoneplot's, so both cards shade the
    same deviation the same colour: red where he misses less than the
    league (hot), blue where he misses more (cold) - see zoneplot._shade
    for why it is that way round."""
    t = max(-1.0, min(1.0, delta_pp / 10.0))
    if t >= 0:
        return "rgba(47,111,179,%.3f)" % (t * 0.7)
    return "rgba(192,68,42,%.3f)" % (-t * 0.8)


def _cells(cells: list[dict]) -> list[dict]:
    """The thirteen tiles, with their value labels' HTML positions.

    Inset 1.5 a side for the 3px gap that separates one tile from the
    next - the design carries the no-border decision over from the tall
    card, where a hairline rule round every cell was what made the
    picture read as a spreadsheet.
    """
    out = []
    for entry in cells:
        x0, z0, x1, z1 = zoneplot.cell_box(entry["cell"])
        left, top, right, bottom = sx(x0), sy(z1), sx(x1), sy(z0)
        if entry["cell"].startswith("Z"):
            # Top-left of the tile, clear of the middle where balls land.
            anchor = (sx(x0) + 30, sy(z0) - 24)
        elif entry["cell"] in ("UP", "DN"):
            # The full-width bands are labelled off to one side, where no
            # trajectory crosses.
            anchor = (sx(-1.55), sy(1.36) if entry["cell"] == "UP" else sy(-0.36))
        else:
            anchor = ((left + right) / 2, (top + bottom) / 2)
        readable = entry["read"] and entry["whiff"] is not None
        out.append(dict(
            x="%.1f" % (left + 1.5), y="%.1f" % (top + 1.5),
            w="%.1f" % (right - left - 3), h="%.1f" % (bottom - top - 3),
            # A cell with too few swings is drawn flat grey rather than
            # shaded from noise, and prints a dash instead of a rate.
            fill=zonetemplate.raw(_ramp(entry["delta"]) if readable
                                  else "rgba(207,217,223,0.5)"),
            val=("%.0f" % entry["whiff"]) if readable else "–",
            lx=round(anchor[0] * S), ly=round(anchor[1] * S),
        ))
    return out


def _dots(cells: list[dict]) -> list[dict]:
    """A dot on each in-zone cell whose contact beats league average.

    In-zone only: on a full-width band the dot lands in a far corner,
    detached from anything it describes.
    """
    out = []
    for entry in cells:
        if not (entry["damage"] and entry["cell"].startswith("Z")):
            continue
        _x0, _z0, x1, z1 = zoneplot.cell_box(entry["cell"])
        out.append(dict(x="%.1f" % (sx(x1) - 14), y="%.1f" % (sy(z1) + 14)))
    return out


def _trails(arrows: list[dict], p_throws: str,
            cell_rows: list[dict]) -> list[dict]:
    """The pitches, and where their ball markers can actually go.

    The trail always ends at the true arrival point. The BALL is allowed
    to move, because several pitches genuinely arrive within a few inches
    of each other and of a cell's value label - stacked, the lower ones
    simply vanish, which is how one card lost a curveball underneath a
    slider. The design's own search: step outward in rings, take the
    first position clear of every label and every ball already placed,
    and draw a leader line back to the true point when it moved.
    """
    # Each marker is now a TAG naming the pitch, wider than it is tall, so
    # the search keeps a tag-sized box - not a circle - clear of the cell
    # values and of the tags already placed.
    placed: list[tuple[float, float, float]] = []      # (x, y, half-width)
    out = []
    hh = TAG_HALF_HEIGHT
    for row in arrows:
        start, ctrl, end = zoneplot.trajectory(
            (row["cx"], row["cz"]), (row["bx"], row["bz"]), p_throws, (row.get("rx"), row.get("rz")))
        true_x, true_y = sx(end[0]), sy(end[1])
        name = pitch_name(row)
        hw = (len(name) * TAG_CHAR_PX + TAG_PAD_PX) / 2
        ball_x, ball_y = true_x * S, true_y * S

        def clear(cx: float, cy: float) -> bool:
            for cell in cell_rows:
                if abs(cx - cell["lx"]) < hw + 20 and abs(cy - cell["ly"]) < hh + 16:
                    return False
            for px, py, phw in placed:
                if abs(cx - px) < hw + phw + 4 and abs(cy - py) < 2 * hh + 4:
                    return False
            return True

        def inside(cx: float, cy: float) -> bool:
            return hw + 4 <= cx <= 560 - hw - 4 and hh + 4 <= cy <= 640 - hh - 4

        if not (inside(ball_x, ball_y) and clear(ball_x, ball_y)):
            found = False
            for step in range(1, 12):
                for angle in (0, 180, 90, -90, 45, -45, 135, -135):
                    rad = math.radians(angle)
                    cx = ball_x + math.cos(rad) * step * 9
                    cy = ball_y + math.sin(rad) * step * 9
                    if inside(cx, cy) and clear(cx, cy):
                        ball_x, ball_y, found = cx, cy, True
                        break
                if found:
                    break
            if not found:                       # keep it on the canvas at least
                ball_x = min(max(ball_x, hw + 4), 560 - hw - 4)
                ball_y = min(max(ball_y, hh + 4), 640 - hh - 4)
        placed.append((ball_x, ball_y, hw))

        # The ball's spin in the video: its visible face streams in the
        # direction the spin pushes it, which is this pitch's measured break
        # (catcher's frame; feet on both axes, screen y down), at a speed
        # set by its spin rate. Zero when either is missing - the ball then
        # rides the line without spinning.
        fx, fz = row.get("bx", 0.0) * zoneplot.FT_PER_X, row.get("bz", 0.0) * zoneplot.FT_PER_Z
        norm = math.hypot(fx, fz)
        spin_x, spin_y = (fx / norm, -fz / norm) if norm > 1e-6 else (0.0, 0.0)
        out.append(dict(
            label=name,
            color=zonetemplate.raw(GROUP_COLOR.get(row["group"], "#55636d")),
            bx=round(ball_x), by=round(ball_y),
            spx="%.3f" % spin_x, spy="%.3f" % spin_y, rpm=int(row.get("spin") or 0),
            velo="%.1f" % (row.get("velo") or 0),
            cbx="%.1f" % (ball_x / S), cby="%.1f" % (ball_y / S),
            ltx="%.1f" % true_x, lty="%.1f" % true_y,
            d=zonetemplate.raw("M %.1f %.1f Q %.1f %.1f %.1f %.1f" % (
                sx(start[0]), sy(start[1]), sx(ctrl[0]), sy(ctrl[1]),
                true_x, true_y)),
        ))
    return out


# The batter, as a shadow on his own side of the plate: the traced
# silhouette in batter_silhouette.py, seen from behind. See that module for
# where the shape came from and why it is traced rather than drawn.
#
# SCALE comes from the strike zone itself: the figure is sized so that
# the middle of his torso sits on the zone's top edge and the hollow of his
# knee on its bottom edge - the rulebook's own definition, measured on the
# figure (batter_silhouette.MID_TORSO_Y / KNEE_HOLLOW_Y). An earlier version
# picked the largest scale at which the whole man fitted in the frame,
# 0.375, and the zone then ran from his belt to above his head, which is
# wrong about the one thing the picture is of. Aligned properly he is far
# bigger than the room beside the zone, so his far side - the hands and the
# bat cocked away from the plate - crops off the edge of the frame, as a
# hitter does in a real shot from behind the plate.
BATTER_CLEARANCE = 6.0          # how close to the 3x3 he may come
# One flattened layer at 18% ink: enough to read on a strongly shaded side
# band, faint enough that the band's own colour and number still lead.
BATTER_OPACITY = 0.18


def _batter_placement() -> tuple[float, float, float]:
    """(scale, offset x, offset y) for a right-hander.

    Scale and height from the zone: mid-torso on the top edge, the hollow
    of the knee on the bottom. Across, as close to the plate as he can
    stand without any of his outline entering the 3x3.
    """
    from .batter_silhouette import KNEE_HOLLOW_Y, MID_TORSO_Y, OUTLINE
    top, bottom = sy(1.0), sy(0.0)
    scale = (bottom - top) / (KNEE_HOLLOW_Y - MID_TORSO_Y)
    oy = top - MID_TORSO_Y * scale
    band_top, band_bottom = top - BATTER_CLEARANCE, bottom + BATTER_CLEARANCE
    reach = max(x for x, y in _dense(OUTLINE)
                if band_top <= y * scale + oy <= band_bottom)
    ox = sx(-1.0) - BATTER_CLEARANCE - reach * scale
    return scale, ox, oy


def _dense(points, step: float = 2.0):
    """The outline with its straight runs filled in, so a long segment
    cannot cut a corner the vertices alone would miss."""
    out = []
    for (ax, ay), (bx, by) in zip(points, points[1:] + points[:1]):
        n = max(1, int(max(abs(bx - ax), abs(by - ay)) / step))
        out += [(ax + (bx - ax) * k / n, ay + (by - ay) * k / n) for k in range(n)]
    return out


def _batter_shadow(stand: str) -> str:
    """The hitter's silhouette on the side he actually stands."""
    from .batter_silhouette import OUTLINE
    scale, ox, oy = _batter_placement()
    mirror = "" if stand == "R" else "translate(%d 0) scale(-1 1) " % ZONE_W
    d = "M " + " L ".join("%d %d" % p for p in OUTLINE) + " Z"
    return ('<g opacity="%.2f" fill="#16212b" transform="%stranslate(%.1f %.1f) '
            'scale(%.2f)"><path d="%s"/></g>'
            % (BATTER_OPACITY, mirror, ox, oy, scale, d))


def _plate() -> str:
    """Home plate below the zone, seen from behind it as a broadcast does.

    A pentagon: the flat front edge faces the pitcher, so it is the far
    edge, at the top; the two short sides come toward the camera; and the
    point - where the catcher sits - is nearest, at the bottom. The first
    cut was a four-point trapezoid wide at the bottom, which read as a
    table or a screen, not a plate (account owner, 2026-09-30). The
    proportions follow the real thing - a 17-inch front, 8.5-inch sides,
    the point 17 inches back - foreshortened, with the near half drawn a
    little wider than the far edge, as perspective makes it.

    The front edge spans the zone exactly (x -1 to 1): the zone IS the
    plate's width, and a plate narrower than the box above it reads as
    smaller than it is. At that width it no longer fits under the zone
    whole, so it sits low and the point runs off the bottom of the frame -
    the account owner's call, 2026-09-30, as a broadcast shot crops it.
    """
    # Flat, as a plate lying on the ground looks from behind it: its 17
    # inches of depth foreshortened to a fraction of its width. The first
    # wide version ran 0.58 zone-heights deep and read as a shield
    # standing up ("looks huge", 2026-09-30).
    points = [(-1.0, -0.52), (1.0, -0.52),       # front edge = the zone's width
              (1.06, -0.62), (0.0, -0.80),       # near side, then the point (at the edge)
              (-1.06, -0.62)]
    return " ".join("%.1f,%.1f" % (sx(x), sy(z)) for x, z in points)


def _outcomes(proj: dict) -> tuple[list[dict], list[dict]]:
    """The plate appearance in three parts, and any label that did not fit.

    Each part carries its label inside when it measurably fits and in the
    legend underneath when it does not - which, at three parts, is only a
    very low strikeout rate.
    """
    rows = [(label, colour, sum(proj.get(k, 0.0) for k in keys))
            for _key, label, colour, keys in OUTCOME_BUCKETS]
    outcomes, legend = [], []
    for label, colour, pct in rows:
        text = "%s %.1f%%" % (label, pct)
        inside = _label_fits(text, pct, len(rows))
        outcomes.append(dict(color=zonetemplate.raw(colour), pct="%.1f" % pct,
                             inLabel=text if inside else ""))
        if not inside:
            legend.append(dict(color=zonetemplate.raw(colour), legend=text))
    return outcomes, legend


def _label_fits(text: str, pct: float, segments: int) -> bool:
    """Whether a label fits inside its own segment.

    A share threshold alone let "Ground out 19.4" into a segment 176px
    wide that needed 210, and the card printed "round out 19." - clipped
    at both ends by the segment's overflow. The label's width is exact
    here because the strip is set in a monospaced face.
    """
    segment = pct / 100.0 * (STRIP_WIDTH - STRIP_GAP * (segments - 1))
    return len(text) * STRIP_CHAR_PX + STRIP_LABEL_SLACK <= segment


def _team(team_id) -> dict:
    """A club's chip: abbreviation, colour, and ink that reads on it."""
    abbr, colour = TEAMS.get(int(team_id or 0), ("", "#55636d"))
    return dict(abbr=abbr, bg=zonetemplate.raw(colour),
                ink=zonetemplate.raw(_ink_on(colour)))


def _ink_on(hex_colour: str) -> str:
    """White or the card's ink, whichever has more contrast on this colour.

    Pittsburgh gold under white text is 1.7:1; under the ink it is 10:1.
    Compared directly rather than against a luminance cut-off: a hard-coded
    crossover was tried first and was simply wrong (0.18 where the real
    one, for this ink, is ~0.21), which gave Baltimore orange dark text at
    3.9:1 when white reads at 4.2:1.
    """
    def luminance(hex_value: str) -> float:
        def channel(c: int) -> float:
            c = c / 255.0
            return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
        r, g, b = (int(hex_value[i:i + 2], 16) for i in (1, 3, 5))
        return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)

    ink = "#16212b"
    bg = luminance(hex_colour)
    on_white = 1.05 / (bg + 0.05)
    on_ink = (bg + 0.05) / (luminance(ink) + 0.05)
    return "#ffffff" if on_white >= on_ink else ink


def expectation(commentary) -> str:
    """The post's read: where the pitcher is going, then what the hitter
    wants. ``commentary`` is (hitter read, pitcher read, source); THE LOOK
    (source "look") is its own block of lines."""
    if commentary[2] in ("look", "advice"):
        return "%s\n%s" % (commentary[1], commentary[0])
    return " ".join(part for part in (commentary[1], commentary[0]) if part)


def _tidy(text: str) -> str:
    """Spaces collapsed within each line, line breaks kept - THE LOOK is
    laid out in lines, and collapsing all whitespace ran it into one."""
    lines = [" ".join(line.split()) for line in (text or "").splitlines()]
    return "\n".join(lines).strip("\n")


def post_text(read: str) -> str:
    """The words that go with the card, not on it.

    The written read was 28px on a card a phone shows at 23% of its
    size - 6.6px, which nobody reads. In the post it is full size. One
    sentence is already well under the limit; this only guards it.
    """
    read = _tidy(read)
    if len(read) <= POST_MAX_CHARS:
        return read
    cut = read[:POST_MAX_CHARS - 1].rsplit(" ", 1)[0]
    return cut.rstrip(",;:") + "…"


def tweet_text(read: str, context: str | None, trip: str | None = None) -> str:
    """The post's text: the read, then where the game stands, then which
    time through this is ("2nd time facing Gray tonight: K").

    The context line is not decoration. X refuses a post whose text
    repeats an earlier one, and the derived read for a hitter's second
    trip against the same arm can be word-for-word his first; the inning,
    score, outs and runners make every at-bat's text its own. The read is
    what gets shortened if the two do not fit together.
    """
    context = " ".join((context or "").split())
    trip = " ".join((trip or "").split())
    read_len = len(_tidy(read))
    # When all three do not fit, the trip line goes before the read is
    # cut: half a sentence of the expectation is worse than no trip line.
    if trip and read_len + len(context) + len(trip) + 3 <= POST_MAX_CHARS:
        context = (context + "\n" + trip) if context else trip
    if not context:
        return post_text(read)
    room = POST_MAX_CHARS - len(context) - 2
    read = _tidy(read)
    if len(read) > room:
        read = read[:room - 1].rsplit(" ", 1)[0].rstrip(",;:") + "…"
    return (read + "\n\n" + context) if read else context



# ---- THE POST AROUND THE ADVICE (2026-10-03) --------------------------------
#
# The two sentences are the substance (comment.advice). What surrounds them
# is there to stop a scroll and start replies, and every piece of it is a
# fact the code read off the game: a HOOK naming the stakes ahead of the
# scoreboard, TONIGHT's earlier trips against this arm, and a QUESTION to
# reply to. The account owner's ask: best-in-class insight first, and every
# engagement practice that does not cost accuracy.

def post_head(state: dict | None, half: str, inning, situation: str | None,
              tto: int = 1, starter: bool = False, pitcher: str = "") -> str:
    """"🚨 Tying run at the plate · Bot 8 · NYY 3 – TB 4 · 2 outs · runner
    on 1st". The stakes first, only when the state actually has them, then
    the scoreboard (which also keeps every post's text unique: X refuses a
    repeat). A routine at-bat gets the scoreboard alone - an alarm on every
    post is an alarm on none."""
    from .comment import game_goals
    state = state or {}
    bases = set(state.get("bases") or ())
    outs = state.get("outs") or 0
    tail = game_goals(state)["batter"] or ""
    if "tying run" in tail:
        stakes = "\U0001F6A8 Tying run at the plate"
    elif "go-ahead run" in tail:
        stakes = "\U0001F6A8 Go-ahead run at the plate"
    elif len(bases) == 3:
        stakes = "\U0001F525 Bases loaded"
    elif "3B" in bases and outs < 2:
        stakes = "\U0001F525 Runner 90 feet away"
    elif bases & {"2B", "3B"} and outs == 2:
        stakes = "\u26A1 Two outs, run in scoring position"
    elif tto >= 3 and starter:
        stakes = "\U0001F440 3rd time through for %s" % short_name(pitcher)
    else:
        stakes = None
    try:
        inning_text = _nth(int(inning))
    except (TypeError, ValueError):
        inning_text = str(inning)
    when = "%s %s" % ("Top" if str(half).lower().startswith("t") else "Bot", inning_text)
    if stakes and situation and "run at the plate" not in stakes:
        # The stakes already say where the runners are; the scoreboard keeps
        # the score and outs. That room goes to the advice's figures.
        situation = " · ".join(
            part for part in situation.split(" · ")
            if not part.startswith(("runner", "bases")))
    return " \u00b7 ".join(x for x in (stakes, when, situation) if x)


def tonight_line(pitcher: str, meetings: list[str] | None) -> str | None:
    """"Tonight vs Cole: K, 1B" - how this hitter's earlier trips against
    this arm went, from the play log. The trip boxes on the card say the
    same; in the text it is the storyline a fan replies to."""
    if not meetings:
        return None
    return "Tonight vs %s: %s" % (short_name(pitcher), ", ".join(meetings))


def advice_post(head: str, read: str, ask: str, tonight: str | None = None) -> str:
    """Hook, (tonight), the two sentences, the club tag - within the 280 a
    timeline shows without "Show more". The read was fitted to the room
    left by ``head`` and ``ask`` (comment.advice's max_chars), so only the
    tonight line is optional here, and it goes first if space is short.

    ``ask`` was a closing question plus the tag until 2026-10-11: "Who wins
    this one?", "Pitcher or hitter?" and the rest drew no replies across 92
    posts in a week, so now it is the tag alone (or nothing)."""
    body = _tidy(read)

    def join(top, body):
        return "\n\n".join(x for x in (top, body, ask) if x)
    text = join(head + ("\n" + tonight if tonight else ""), body)
    if len(text) > POST_MAX_CHARS and tonight:
        text = join(head, body)
    if len(text) > POST_MAX_CHARS:
        room = POST_MAX_CHARS - len(head) - len(ask) - 4
        body = body[:room - 1].rsplit(" ", 1)[0].rstrip(",;:") + "\u2026"
        text = join(head, body)
    return text


def advice_room(head: str, ask: str) -> int:
    """Characters left for the two sentences once the hook and the question
    are in (two blank-line separators)."""
    return POST_MAX_CHARS - len(head) - len(ask) - 4


# Fallback deviation spreads, in percentage points, measured across all
# 1,347 card-trips in the 2026-09-20 bundle. Only used when a bundle is
# too thin to measure its own - a sample render or a test, never a real
# game - so they need to be about right, not exact.
FALLBACK_DEVIATION_SD = {"HR": 1.0, "K": 5.7, "OB": 3.9}

# Below this many observations a bundle's own spread is noise, and a
# noisy denominator picks the lead figure at random.
MIN_ROWS_TO_MEASURE_SD = 30

REACH_OUTCOMES = ("BB", "HIT", "HR", "HBP")


def deviation_scale(bundle: dict) -> dict:
    """How much each figure typically moves off a hitter's season rate.

    THE LEAD FIGURE IS THE POINT OF THIS FUNCTION, and the numbers below
    are measured over all 1,347 card-trips in the 2026-09-20 bundle.

    The design picks the hero on relative lift, which is a structural
    bias rather than an occasional misfire: home-run rate has a mean base
    of 2.61 points and a deviation spread of 0.99, so an ordinary
    sub-point move is a 25-40% "lift" while a genuinely large 6-point
    strikeout move is 3%. Relative lift leads with HR on 58.2% of cards
    and **headlines a move smaller than one percentage point on 38.5% of
    them** - which is how a card came to say "3.6% home run chance, down
    1.0" at 118px while a 28.9% strikeout rate sat small beside it.

    Neither obvious replacement works alone:

    | rule | HR / K / on-base | median lead | under 1pp |
    |---|---|---|---|
    | relative lift | 58.2 / 30.4 / 11.4 | 1.34 pp | 38.5% |
    | absolute deviation | 3.0 / 54.0 / 43.1 | 4.16 pp | 4.0% |
    | standardised | 36.5 / 25.6 / 37.9 | 3.10 pp | 17.0% |
    | **geometric mean** | 12.5 / 42.8 / 44.7 | 4.07 pp | 5.9% |

    Absolute deviation inverts the bias and effectively banishes HR,
    losing a real home-run spike whenever one happens. Standardising by
    each figure's own spread balances the split but still headlines a
    sub-point move on one card in six, and it decides close calls on
    noise: the card above scores HR 1.01 against on-base 1.00, a lead
    picked in the third decimal.

    So the rank is the GEOMETRIC MEAN of the two - equivalently
    ``|dev|**1.5 / sd**0.5``, the raw size of the move weighted by how
    unusual it is. It asks the right question ("which number moved most
    unusually") without letting a figure headline a move too small to
    care about, it needs no threshold or tie-break, and on the same card
    it picks on-base by 1.97 to 1.01.

    The spread is measured from the bundle rather than pinned because it
    is the natural reference set - every batter against every arm that
    can appear tonight - and because a pinned constant would silently go
    stale as the projection changes.
    """
    cached = bundle.get("_deviation_sd")
    if cached:
        return cached

    devs = {"HR": [], "K": [], "OB": []}
    for key, card in bundle.get("cards", {}).items():
        batter = bundle.get("batters", {}).get(key.split("_")[0])
        # A thin hitter's figures are compared with the league, not his
        # own noisy line, so his season-based deviation is not part of
        # the spread either.
        if not batter or batter.get("pa", 0) < MIN_PA_FOR_SEASON_BASE:
            continue
        line = batter["line"]
        for trip in ("1", "2", "3"):
            row = card.get("t", {}).get(trip)
            if not row:
                continue
            proj = dict(zip(OUTCOMES, row))
            devs["HR"].append(proj["HR"] - line["HR"])
            devs["K"].append(proj["K"] - line["K"])
            devs["OB"].append(sum(proj[k] for k in REACH_OUTCOMES)
                              - sum(line[k] for k in REACH_OUTCOMES))

    scale = {}
    for metric, values in devs.items():
        if len(values) >= MIN_ROWS_TO_MEASURE_SD:
            sd = statistics.pstdev(values)
        else:
            sd = 0.0
        # A degenerate spread would divide the lead by ~zero and pick it
        # at random, so the fallback stands in for an unusable estimate
        # as well as for a missing one.
        scale[metric] = sd if sd > 0.01 else FALLBACK_DEVIATION_SD[metric]

    bundle["_deviation_sd"] = scale
    return scale


def _figures(proj: dict, self_line: dict, scale: dict | None = None,
             versus: str = "season"):
    """Which of the three figures leads, and by how much.

    The lead is the figure with the largest move off the hitter's own
    season rate, where "largest" is the raw gap weighted by how unusual
    that gap is for that figure - see ``deviation_scale`` for why, and
    for what the three simpler rules each get wrong. The delta printed
    beside it stays in raw percentage points, because that is the honest
    number for a reader: the ranking decides what to show, never what to
    claim.
    """
    scale = scale or FALLBACK_DEVIATION_SD
    reach_proj = sum(proj[k] for k in REACH_OUTCOMES)
    reach_self = sum(self_line[k] for k in REACH_OUTCOMES)
    # ``label`` names the figure in the small tiles beside the hero;
    # ``headline`` is the hero's own sentence. They differ because "%s
    # chance tonight" does not survive every label - "reaches base chance
    # tonight" is not English, and on-base now leads nearly half the
    # time where under the old rule it led one card in nine.
    figures = [
        dict(key="HR", label="Home run", headline="home run chance tonight",
             pct=proj["HR"], base=self_line["HR"], color="#b23a7a"),
        dict(key="K", label="Strikeout", headline="strikeout chance tonight",
             pct=proj["K"], base=self_line["K"], color="#16212b"),
        dict(key="OB", label="Reaches base", headline="reaches base tonight",
             pct=reach_proj, base=reach_self, color="#16212b"),
    ]
    for fig in figures:
        sd = scale.get(fig["key"]) or FALLBACK_DEVIATION_SD[fig["key"]]
        dev = abs(fig["pct"] - fig["base"])
        fig["move"] = math.sqrt(dev / sd * dev)

    lead = max(figures, key=lambda f: f["move"])
    # "his 3.5%" under a figure did not say which of his rates it was, and
    # had to be asked about. The word is the comparison itself - the same
    # one the hero's "vs season" uses.
    base_label = "season" if versus == "season" else "league"
    minor = [dict(label=f["label"], pct="%.1f%%" % f["pct"],
                  base="%.1f%%" % f["base"], baseLabel=base_label)
             for f in figures if f["key"] != lead["key"]]
    delta = lead["pct"] - lead["base"]
    return (lead, minor,
            "%s %.1f vs %s" % ("▲" if delta >= 0 else "▼", abs(delta), versus),
            lead["color"])


def build_html(bundle: dict, batter_id: int, pitcher_id: int, tto: int,
               state: str, fonts_css: str,
               bat_today: str | None = None,
               pit_today: str | None = None,
               situation: str | None = None,
               meetings: list[str] | None = None,
               show_trips: bool = True) -> str:
    """One matchup as the Zone card.

    ``meetings`` is how this hitter's earlier trips against this pitcher
    went tonight, oldest first ("K", "1B", ...), for the trip boxes.

    The written read is not on it: it travels as the post's own text, see
    ``post_text``.
    """
    b = bundle["batters"].get(str(batter_id)) or bundle["batters"][batter_id]
    p = bundle["pitchers"].get(str(pitcher_id)) or bundle["pitchers"][pitcher_id]
    card = bundle["cards"]["%d_%d" % (batter_id, pitcher_id)]

    trip = min(max(tto, 1), 3)
    proj = dict(zip(OUTCOMES, card["t"][str(trip)]))
    self_line = b["line"]
    stand = b["stand"]

    cells = zoneplot.batter_cells(bundle, batter_id)
    arrows = zoneplot.ordered_arrows(bundle, pitcher_id, stand)
    drawn = drawn_arrows(arrows)

    cell_rows = _cells(cells)
    outcomes, legend = _outcomes(proj)
    thin = b.get("pa", 0) < MIN_PA_FOR_SEASON_BASE and bundle.get("league")
    lead, minor, lead_delta, lead_color = _figures(
        proj, bundle["league"] if thin else self_line,
        deviation_scale(bundle), versus="league" if thin else "season")

    def season(line: dict, denom: int, unit: str, hand: str) -> str:
        return ("%s · %.1f%% K · %.1f%% BB · %.1f%% HR · %s %s"
                % (hand, line["K"], line["BB"], line["HR"],
                   "{:,}".format(denom), unit))

    def tonight(text: str | None, nothing_yet: str) -> list[str]:
        # A list of zero or one, so the template's repeat is its "if":
        # the expander stays two constructs and no conditional.
        return [text] if text and text != nothing_yet else []

    context = dict(
        gameState=state,
        # The live score, outs and runners when the watcher has the feed;
        # without it, the trip through the order is what we do know.
        situation=situation or ("trip %d through the order" % trip),
        brand=config.CARDS_HANDLE or "Matchup Scorecard",
        batterName=b["name"],
        batterTeam=_team(b.get("team")),
        batterSeason=season(self_line, b["pa"], "PA",
                            "bats %s" % ("right" if stand == "R" else "left")),
        batterTonight=tonight(bat_today, NO_PA_YET),
        # The broadcast line (AVG/HR/RBI/OPS, ERA/W-L/WHIP/K) in a tile
        # beside the name. Zero or one, like the tonight lines: a bundle
        # built before statline existed, or a StatsAPI miss, drops it.
        batterStd=[b["std"]] if b.get("std") else [],
        pitcherName=p["name"],
        pitcherTeam=_team(p.get("team")),
        pitcherSeason=season(p["line"], p["bf"], "BF",
                             "throws %s" % ("right" if p["throws"] == "R" else "left")),
        pitcherTonight=tonight(pit_today, NO_BF_YET),
        pitcherStd=[p["std"]] if p.get("std") else [],
        # Which look this is, and how the pitcher's edge moves across them.
        # Not for a reliever late in the game (see LATE_RELIEF_INNING): the
        # boxes and title go, and the column closes up around the figures.
        tripTitle=("%s TIME FACING %s" % (
            _nth(len(meetings) + 1 if meetings is not None else trip),
            short_name(p["name"]))).upper() if show_trips else "",
        trips=_trips(card, trip, meetings) if show_trips else [],
        # The codes on the balls, spelled out once with what the picture
        # cannot show: how often, and how hard.
        arsenal=[dict(name=pitch_name(a), usage="%.0f%%" % a["mix"],
                      # The mph goes when there are more than three: five
                      # entries with it do not fit the column.
                      velo=(" · %.0f mph" % a["velo"]) if len(drawn) <= 3 else "",
                      color=zonetemplate.raw(
                          GROUP_COLOR.get(a["group"], "#55636d")))
                 for a in drawn],
        # The zone is drawn from the catcher's view, so which edge is
        # "inside" depends on the hitter: a right-hander stands on the
        # third-base side, screen left. The approved mock hard-coded
        # "inside" on the left, and every left-handed hitter's card read
        # backwards against its own written read until 2026-09-22.
        zoneLeft="inside" if stand == "R" else "away",
        zoneRight="away" if stand == "R" else "inside",
        batterShadow=zonetemplate.raw(_batter_shadow(stand)),
        cells=cell_rows,
        dots=_dots(cells),
        trails=_trails(drawn, p["throws"], cell_rows),
        plate=zonetemplate.raw(_plate()),
        box=dict(x="%.1f" % sx(-1), y="%.1f" % sy(1),
                 w="%.1f" % (sx(1) - sx(-1)), h="%.1f" % (sy(0) - sy(1))),
        outcomes=outcomes,
        smallOutcomes=legend,
        leadLabel=lead["headline"],
        leadPct="%.1f%%" % lead["pct"],
        leadColor=zonetemplate.raw(lead_color),
        leadDelta=lead_delta,
        minorFigures=minor,
    )
    return zonetemplate.render(context, fonts_css)
