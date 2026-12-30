"""The zone box: the hitter's surface with the pitcher's pitches drawn over it.

Inline SVG, because the card renders in a container with --network none
and every byte has to be in the document already.

GEOMETRICALLY HONEST SCALING, and this is the one thing in here that is
not a style choice. The two axes arrive in different units - x in zone
half-widths (0.83 ft each, CLAUDE.md fact #3) and z in zone heights
(1.5923 ft each, measured over all 674,633 tracked 2026 pitches, sd
0.052). Drawing both at the same pixels-per-unit would squash the
vertical by a factor of 1.92, and since the break arrows are physical
displacements that would render every pitch's movement at the wrong
angle - a sinker's arm-side run and its drop would trade places. So the
scale is pixels per FOOT, applied to each axis after converting out of
its own unit.

WHAT THE SHADING MEANS. Each cell is coloured by how far this hitter's
whiff rate sits from the league's whiff rate IN THAT SAME CELL, not by
his absolute rate. Absolute rate would paint an almost identical picture
for every hitter alive - everybody misses below the zone and nobody
misses middle-middle - so it would say nothing about the man at the
plate. The deviation is the part that is about him. His absolute rate is
printed in the cell, because that is the number a reader can actually
hold onto.

NO COMMAND ELLIPSES, though the data supports them and the first design
had them. Measured: mean command spread is 0.904 zone half-widths
horizontally and 0.526 zone heights vertically, which at honest scale is
an ellipse about 124x140 px inside a 290x331 px box. One is a smear;
five overlapping is unreadable. Command is reported as a number in the
pitch table instead. Recorded here because "why not draw the
uncertainty" is the obvious question and the answer is arithmetic, not
taste.
"""
from __future__ import annotations

import html

from .zones import (CELLS, VIEW_X, VIEW_Z_HIGH, VIEW_Z_LOW, cell_at, cell_box)

# Feet per unit on each axis. The first is fact #3's half-width; the
# second is the measured mean zone height.
FT_PER_X = 0.83
FT_PER_Z = 1.5923

# One scale for both axes, in pixels per foot. Everything else follows.
PX_PER_FT = 83.2

PX_PER_X = PX_PER_FT * FT_PER_X          # ~69.1 px per zone half-width
PX_PER_Z = PX_PER_FT * FT_PER_Z          # ~132.5 px per zone height

WIDTH = round((VIEW_X * 2) * PX_PER_X)
HEIGHT = round((VIEW_Z_HIGH - VIEW_Z_LOW) * PX_PER_Z)

# Arrow colour per pitch group. Deliberately NOT the outcome palette from
# render.py - the same colour meaning two different things in two
# sections of one card is worse than an extra three colours.
#
# VALIDATED as a categorical set, which the first version was not. The
# fastball was near-ink (#1a2733), picked so the line would survive a
# blue cell - but it fails two of the six colour checks: chroma 0.029, so
# it reads as grey rather than as a hue, and a lightness of 0.267 outside
# the 0.43-0.77 categorical band. The white casing under every trail
# already solves the over-a-blue-cell problem, so the compromise bought
# nothing. Indigo passes every check with the widest CVD margin of the
# blues tried (11.9 protan against #2f6fb3's 9.0).
GROUP_COLOR = {"FB": "#3b5bbf", "BRK": "#a3237e", "OFF": "#b8690f"}

# Every arrow is drawn twice: a white casing underneath, then the colour.
# The standard cartographic trick for a line crossing a variable ground,
# and the cheapest way to keep an arrow legible over a saturated cell
# without lightening the shading that carries the actual information.
CASING = "#fffffe"

# Deviation, in percentage points of whiff rate, at which a cell reaches
# full colour. Capped rather than scaled to the observed range so two
# cards share one scale: a hitter with one extreme cell must not make his
# other twelve look tame by comparison.
RAMP_CAP_PP = 10.0

# Extra expected batting average on contact, over the league's figure for
# the same cell, that earns a damage dot.
DAMAGE_THRESHOLD = 0.030

# How many pitch types get drawn. Five is where a 290px box stops being
# legible; a sixth arrow lands on top of another one.
MAX_ARROWS = 5


def sx(norm_x: float) -> float:
    """Normalised x to pixels. Increases to the right, which puts the
    picture in the conventional catcher's view: negative plate_x is the
    third-base side, so a right-handed batter stands at screen left."""
    return (norm_x + VIEW_X) * PX_PER_X


def sz(norm_z: float) -> float:
    """Normalised z to pixels, inverted - screen y grows downward."""
    return (VIEW_Z_HIGH - norm_z) * PX_PER_Z


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _shade(delta_pp: float) -> str:
    """Diverging fill for a whiff-rate deviation in percentage points.

    Red is "he misses LESS here than the league does" - the hitter's
    cell. Blue is "he misses more" - the pitcher's. The midpoint is the
    paper colour rather than white, so an average cell disappears into
    the card instead of reading as a deliberate pale value.

    RED IS WHERE HE IS HOT, which is the reverse of how this was first
    drawn. Every broadcast hot/cold zone chart a fan has ever seen uses
    red for the hitter's strength, so a card that painted his WEAKNESS
    red was read backwards by exactly the audience it is for: a red
    "28" up and in read as "he crushes it there" when it meant he misses
    28% of his swings there. The data and the ramp's weights are
    unchanged; only which pole gets which hue.
    """
    t = _clamp(delta_pp / RAMP_CAP_PP, -1.0, 1.0)
    # NO OPACITY FLOOR. An earlier version started both ramps at 0.10,
    # which tinted a cell sitting exactly on the league rate and made a
    # league-average hitter's whole box read as a deliberate wash of
    # colour. At zero deviation the cell must be the card's own paper.
    if t >= 0:
        return "rgba(47,111,179,%.3f)" % (0.70 * t)
    return "rgba(192,68,42,%.3f)" % (0.80 * -t)


def _clamp_to_view(norm_x: float, norm_z: float) -> tuple[float, float]:
    """Pull a point inside the drawn box, with a small inset."""
    inset_x, inset_z = VIEW_X - 0.04, 0.03
    return (_clamp(norm_x, -inset_x, inset_x),
            _clamp(norm_z, VIEW_Z_LOW + inset_z, VIEW_Z_HIGH - inset_z))


# THE PITCH PATH IS A PARABOLA, NOT A SEGMENT, and the arithmetic says so.
# A ball in flight is under constant acceleration, so its deviation from
# the straight line it left the hand on grows as the SQUARE of elapsed
# time - and pfx_x/pfx_z are precisely that total deviation, measured at
# the plate. Write the flight as a fraction s of the way home:
#
#     P(s) = R + s*(N - R) + s^2 * D
#
# where R is the release point, N is where a movement-free pitch would
# cross, and D = break is the accumulated deflection. At s=0 it is at the
# hand; at s=1 it is at N + D, the actual plate location. That is exactly
# a quadratic Bezier with control points
#
#     P0 = R,   P1 = R + (N - R)/2,   P2 = N + D
#
# so the card can draw the true shape with one SVG path command and no
# sampling. The first version drew a straight segment from N to H, which
# is the break VECTOR - correct as an arrow, wrong as a trajectory, and
# nothing like what a hitter sees.
#
# RELEASE IS APPROXIMATED per pitcher handedness, measured league-wide
# over 2026 from the raw ODS blob: a right-hander releases at
# x0 -1.707 ft (sd 0.666), z0 5.619 (sd 0.490); a left-hander at
# +1.879 (sd 0.786), 5.651 (sd 0.448). Per-PITCHER release is in the
# payload (x0/y0/z0/vx0/ax are all there) but is not extracted, and
# CLAUDE.md is explicit that adding stg_pitch columns makes its
# JSON-reparse memory problem worse. The approximation costs only the
# tail's exact starting point; the curvature comes from that pitch's own
# measured break, so the bend a reader is looking at is real.
#
# Note x0 IS in the same frame as plate_x - a right-hander's release sits
# on the third-base side, where a right-handed batter stands - which is
# the opposite of pfx_x's frame (fact #21). Verified rather than assumed.
RELEASE_FT = {"R": (-1.707, 5.619), "L": (1.879, 5.651)}

# League mean bottom of the zone, for turning release height into the
# same normalised units the rest of the picture uses.
ZONE_BOT_FT = 1.622


def release_point(p_throws: str, release_ft: tuple | None = None) -> tuple[float, float]:
    """The release point in normalised zone coordinates: this pitcher's own
    for this pitch (agg_pitcher_release, feet) when the bundle has it, else
    the league point for his hand."""
    if release_ft and release_ft[0] is not None and release_ft[1] is not None:
        x_ft, z_ft = release_ft
    else:
        x_ft, z_ft = RELEASE_FT.get(p_throws, RELEASE_FT["R"])
    return (x_ft / FT_PER_X, (z_ft - ZONE_BOT_FT) / FT_PER_Z)


def _bezier_at(p0, p1, p2, s):
    """Point on a quadratic Bezier."""
    m = 1.0 - s
    return (m * m * p0[0] + 2 * s * m * p1[0] + s * s * p2[0],
            m * m * p0[1] + 2 * s * m * p1[1] + s * s * p2[1])


def _inside(point, pad: float = 0.02) -> bool:
    x, z = point
    return (-VIEW_X + pad <= x <= VIEW_X - pad
            and VIEW_Z_LOW + pad <= z <= VIEW_Z_HIGH - pad)


# How long the drawn tail is, in the same units as the break, and this
# number is the one honest compromise in the picture.
#
# A TRUE catcher's-view trajectory is almost straight, and that is not a
# drawing failure - it is the fact. Release sits about 3.5 normalised
# units from the plate while a big break is about 1, so the deflection
# bends the apparent path by a few degrees over the whole flight. Drawn
# faithfully (and it was, first), five pitches come out as five long steep
# near-parallel lines: correct, crowded, and impossible to tell a sinker
# from a curveball by shape.
#
# The curve everybody pictures is a foreshortened one - what a centre-field
# camera shows, where the approach is compressed almost to nothing and the
# break is all that is left to see. So the approach is compressed here on
# purpose: the tail runs back along the TRUE approach direction (measured
# release, so the lean is right for the hand and the location) but only as
# far as the break is long. Approach and deflection then have comparable
# weight and the hook is visible.
#
# What stays true: the endpoint is the real mean plate location, the
# deflection is that pitch's own measured break, the shape is a real
# parabola, and the lean is the real release direction. What is chosen is
# how much of the run-up is shown. A reader comparing two arcs on one card
# is comparing real differences.
# How much of the run-up to draw, in normalised units along the approach.
TAIL_LEN = 1.25

# HOW FAR THE BEND IS EXAGGERATED, and this is a stylisation rather than a
# projection - the honest versions are documented above and both failed.
#
# Only the part of the break PERPENDICULAR to the line of flight bends the
# apparent path; the part along it makes the pitch arrive sooner or later,
# which a still picture cannot show. Measured across a real slate, that
# perpendicular part splits sharply by pitch type:
#
#   sweepers            |across| up to 1.80, and a fraction of 1.00 - the
#                       whole break is perpendicular
#   4-seam fastballs    a fraction of 0.01 - the break is almost entirely
#                       ALONG the flight, fighting the descent rather than
#                       turning it
#   median pitch        0.453 normalised units
#
# And the sag of this curve away from its own chord is a QUARTER of the
# deflection, not half: with P(s) = start + s*a + s^2*d, the offset from
# the chord is (s^2 - s)*d, worst at s = 0.5. So the median pitch drawn
# true bows by 0.113 units - about 8 px - which is why the first three
# attempts all read as straight lines however they were projected.
#
# A gain of 2.6 puts the median sag near 0.29 units (~20 px), which reads
# as a clear arc at this size. 3.5 was tried first and is too much: the
# arcs swoop, a cutter reads as a J, and the biggest of them push out
# through the top of the box. The cap matters for the same reason - a
# sweeper's perpendicular break is nearly four times the median's.
# What stays honest: the direction of the bend is that pitch's real
# perpendicular break, the endpoint is its real mean location, and a pitch
# whose break genuinely does not turn its path - a four-seamer - still
# draws nearly straight. The card says the curve is exaggerated.
BEND_GAIN = 2.6
BEND_CAP = 1.5


def trajectory(head: tuple[float, float], break_vec: tuple[float, float],
               p_throws: str, release_ft: tuple | None = None) -> tuple[tuple, tuple, tuple]:
    """One pitch's final approach and break, as a quadratic Bezier.

    Returns (start, control, end) in normalised coordinates, ready for an
    SVG ``M … Q …`` path.

    FORESHORTENED ALONG THE APPROACH AXIS ONLY, which is the whole trick
    and took two wrong versions to find.

    Attempt one drew the true catcher's-view parabola. Correct, and
    useless: release sits ~3.5 normalised units out while a big break is
    about 1, so the path bends a few degrees over the whole flight and
    five pitches came out as five long steep near-parallel lines. A real
    pitch DOES look almost straight from behind the plate.

    Attempt two compressed the run-up to the break's own length, which
    made the hook obvious and introduced a lie: with
    P(s) = start + s*approach + s^2*break, the squared term overtakes a
    short approach whenever the break opposes it, and the drawn path
    reverses into a fish-hook. Riding fastballs did it every time - their
    break points up, the approach points down. No trajectory does that.

    What works is an anisotropic projection - exactly what a centre-field
    camera gives you. Split everything into the approach direction and the
    perpendicular. Scale ONLY the approach axis down; leave the
    perpendicular deflection at full size. The result is still a parabola,
    the bend is the pitch's real sideways break, and the along-approach
    motion stays monotonic (the compressed approach is still several times
    the compressed deflection), so it cannot reverse.

    What is true in the drawing: the endpoint is the real mean plate
    location, the bend is that pitch's own measured break, the lean is the
    real release direction for that hand, and the shape is a real
    parabola. What is chosen: how much the run-up is compressed.
    """
    no_move = (head[0] - break_vec[0], head[1] - break_vec[1])
    release = release_point(p_throws, release_ft)

    dx, dz = no_move[0] - release[0], no_move[1] - release[1]
    span = (dx * dx + dz * dz) ** 0.5
    if span < 1e-6:                          # pragma: no cover - degenerate
        dx, dz, span = 0.0, -1.0, 1.0
    # Approach unit vector, and the perpendicular to it.
    ux, uz = dx / span, dz / span
    px, pz = -uz, ux

    # The break, split into "along the flight" and "across it". Only the
    # across-component is a visible curve; the along-component is the
    # pitch arriving sooner or later, which a still picture cannot show.
    break_along = break_vec[0] * ux + break_vec[1] * uz
    break_across = break_vec[0] * px + break_vec[1] * pz

    # The bend, exaggerated. See BEND_GAIN for the measurements behind the
    # numbers and for what stays true.
    bow = _clamp(break_across * BEND_GAIN, -BEND_CAP, BEND_CAP)

    def build(shrink: float):
        # Shrink the BOW with the tail. The fit loop below shortens the
        # glyph until it fits the box, and scaling only the tail left the
        # arc exactly as tall as before - two of five pitches went out
        # through the top edge anyway.
        tail_len = TAIL_LEN * shrink
        # One scale factor for the approach axis, applied to the approach
        # AND to the break's along-component, so the compression is a
        # consistent projection rather than two unrelated fudges.
        squash = tail_len / span
        approach = (ux * tail_len, uz * tail_len)
        deflect = (ux * squash * break_along + px * bow * shrink,
                   uz * squash * break_along + pz * bow * shrink)
        start = (head[0] - approach[0] - deflect[0],
                 head[1] - approach[1] - deflect[1])
        control = (start[0] + approach[0] / 2.0, start[1] + approach[1] / 2.0)
        return start, control

    # Shorten until the whole arc sits inside the box. A curve clipped by
    # the frame reads as a bug, and a sweeper arriving off the plate
    # otherwise bulges through the edge. Sampled rather than solved: seven
    # points settle it, against intersecting a parabola with four
    # half-planes for a 290px glyph.
    start, control = build(1.0)
    for shrink in (1.0, 0.82, 0.66, 0.52, 0.4):
        s0, c0 = build(shrink)
        if all(_inside(_bezier_at(s0, c0, head, s / 6.0)) for s in range(7)):
            return s0, c0, head

    return _clamp_to_view(*start), control, head


BADGE_R = 8.0


def _spread_badges(points: list[tuple[float, float]],
                   min_gap: float = 18.0, rounds: int = 60
                   ) -> list[tuple[float, float]]:
    """Nudge overlapping badge positions apart.

    Pitchers throw several pitches to nearly the same spot - a fastball
    and a cutter three inches apart is normal, and a sinker can share a
    cell with both. Drawn at their true positions the numbered badges
    stack and the lower ones vanish completely: the first render of a
    five-pitch arm put badges 1, 4 and 5 in one pile with 1 entirely
    hidden underneath.

    So the badges relax apart while the ARROWHEADS stay put. The head is
    the measurement; the badge is only a label, and a label two pixels
    from its anchor is honest in a way an invisible one is not. A short
    leader line is drawn whenever a badge ends up far enough from its
    anchor to need one.

    Simple pairwise repulsion, capped - not a general force layout. With
    at most five badges it converges in a handful of rounds, and a cap
    means a pathological case ends slightly overlapped rather than
    spending the card's render budget on a solver.
    """
    pos = [list(pt) for pt in points]
    for _ in range(rounds):
        moved = False
        for i in range(len(pos)):
            for j in range(i + 1, len(pos)):
                dx = pos[j][0] - pos[i][0]
                dy = pos[j][1] - pos[i][1]
                dist = (dx * dx + dy * dy) ** 0.5
                if dist >= min_gap:
                    continue
                moved = True
                if dist < 0.01:
                    # Exactly coincident: pick a deterministic direction
                    # so the same card always renders identically.
                    dx, dy, dist = 1.0, 0.0, 1.0
                push = (min_gap - dist) / 2.0
                ux, uy = dx / dist, dy / dist
                pos[i][0] -= ux * push
                pos[i][1] -= uy * push
                pos[j][0] += ux * push
                pos[j][1] += uy * push
        if not moved:
            break
    # Keep them on the canvas.
    return [(_clamp(x, BADGE_R + 1, WIDTH - BADGE_R - 1),
             _clamp(y, BADGE_R + 1, HEIGHT - BADGE_R - 1)) for x, y in pos]


def ordered_arrows(bundle: dict, pitcher_id: int, stand: str) -> list[dict]:
    """The pitches to draw, most-thrown first, each tagged with its cell.

    Returned rather than drawn straight away because the card numbers the
    arrows and keys them to a table beside the box, and the commentary is
    handed the same list - one ordering, three consumers.
    """
    rows = bundle.get("arrows", {}).get("%d_%s" % (pitcher_id, stand), [])
    out = []
    for index, row in enumerate(sorted(rows, key=lambda a: -a["mix"])[:MAX_ARROWS],
                                start=1):
        item = dict(row)
        item["idx"] = index
        item["cell"] = cell_at(row["cx"], row["cz"])
        out.append(item)
    return out


def batter_cells(bundle: dict, batter_id: int) -> list[dict]:
    """This hitter's 13 cells, each with the league figure beside it."""
    surface = bundle.get("zone", {}).get(str(batter_id), {})
    league = bundle.get("league_zone", {})
    out = []
    for cell in CELLS:
        mine = surface.get(cell)
        base = league.get(cell, {})
        if mine is None:
            out.append(dict(cell=cell, read=False, whiff=None, lg_whiff=None,
                            xba=None, lg_xba=None, seen=None, swings=0,
                            delta=0.0, damage=False))
            continue
        whiff = mine["whiff"]
        lg_whiff = base.get("whiff")
        xba = mine["xba"]
        lg_xba = base.get("xba")
        out.append(dict(
            cell=cell,
            read=bool(mine["read"]),
            whiff=whiff,
            lg_whiff=lg_whiff,
            xba=xba,
            lg_xba=lg_xba,
            seen=mine["seen"],
            swings=mine["swings"],
            delta=(whiff - lg_whiff) if lg_whiff is not None else 0.0,
            damage=bool(mine["read"] and lg_xba is not None
                        and xba - lg_xba >= DAMAGE_THRESHOLD),
        ))
    return out


def top_cells(cells: list[dict], limit: int = 4) -> list[dict]:
    """The cells worth writing about: biggest whiff deviations, plus his
    best damage cell. Handed to the commentary so the prose talks about
    the same cells the picture draws attention to."""
    readable = [c for c in cells if c["read"] and c["lg_whiff"] is not None]
    if not readable:
        return []
    ranked = sorted(readable, key=lambda c: -abs(c["delta"]))[:limit]
    best_damage = max(readable, key=lambda c: (c["xba"] or 0))
    if best_damage["cell"] not in {c["cell"] for c in ranked}:
        ranked.append(best_damage)
    return [dict(cell=c["cell"], whiff=c["whiff"], lg_whiff=c["lg_whiff"],
                 xba=c["xba"], lg_xba=c["lg_xba"], seen=c["seen"])
            for c in ranked]


def svg(cells: list[dict], arrows: list[dict], stand: str,
        p_throws: str = "R") -> str:
    """The zone box as a standalone <svg> element.

    ``p_throws`` is the PITCHER's hand, which the batter surface does not
    care about but the trajectories do - it fixes which side of the plate
    each pitch is thrown from, and so which way the arcs lean before they
    break.

    WHY IT LOOKS THE WAY IT DOES. The first version was a shaded table: a
    hairline rule around every cell, flat fills, a thin outline. Reviewed
    as "very sterile", and correctly - but the cause was the BORDERS, not
    the crispness. Blurring the field was tried next and was worse: the
    cells are the data, and on a hitter with two extreme bands the bleed
    washed the cool middle out entirely. Reverted.

    What carries it now, none of which touches a number:

      - no per-cell rule, and a 2px gap doing the separating instead, so
        thirteen tiles read as one field rather than a spreadsheet
      - a deeper ramp: the old ceiling of 66% opacity over a near-white
        ground was half of why it looked washed out
      - home plate in perspective, which is the one unmistakably baseball
        element the picture was missing and orients the viewer instantly
      - the pitches as trails that fade in from the tail and end in a
        ball, sized by usage, so the eye follows movement to arrival
      - an inset edge, so the field sits in the card rather than on it
    """
    parts: list[str] = []
    near, far = ("inside", "away") if stand == "R" else ("away", "inside")

    # Arrowheads are gone: the trail now ends in a ball, which reads as
    # the pitch arriving rather than as a vector pointing at a spot.
    # Gradients are per-arc and in user space, so each fades along its
    # own direction of flight.
    defs = [
        '<pattern id="noread" width="5" height="5" patternTransform="rotate(45)"'
        ' patternUnits="userSpaceOnUse">'
        '<line x1="0" y1="0" x2="0" y2="5" stroke="#c3ccd2" stroke-width="1.4"/>'
        '</pattern>',
        '<linearGradient id="zground" x1="0" y1="0" x2="0" y2="1">'
        '<stop offset="0" stop-color="#f7f9fa"/>'
        '<stop offset="1" stop-color="#eef2f5"/></linearGradient>',
        '<radialGradient id="plateglow" cx="0.5" cy="0.5" r="0.5">'
        '<stop offset="0" stop-color="#16212b" stop-opacity="0.18"/>'
        '<stop offset="1" stop-color="#16212b" stop-opacity="0"/></radialGradient>',
    ]
    for row in arrows:
        colour = GROUP_COLOR.get(row["group"], "#55636d")
        start, _ctrl, end = trajectory((row["cx"], row["cz"]),
                                       (row["bx"], row["bz"]), p_throws, (row.get("rx"), row.get("rz")))
        coords = ('gradientUnits="userSpaceOnUse" x1="%.1f" y1="%.1f" '
                  'x2="%.1f" y2="%.1f"' % (sx(start[0]), sz(start[1]),
                                           sx(end[0]), sz(end[1])))
        defs.append(
            '<linearGradient id="tr%d" %s>'
            '<stop offset="0" stop-color="%s" stop-opacity="0.18"/>'
            '<stop offset="0.45" stop-color="%s" stop-opacity="0.72"/>'
            '<stop offset="1" stop-color="%s" stop-opacity="1"/></linearGradient>'
            % (row["idx"], coords, colour, colour, colour))
        defs.append(
            '<linearGradient id="cs%d" %s>'
            '<stop offset="0" stop-color="#ffffff" stop-opacity="0.35"/>'
            '<stop offset="0.5" stop-color="#ffffff" stop-opacity="0.80"/>'
            '<stop offset="1" stop-color="#ffffff" stop-opacity="0.92"/>'
            '</linearGradient>' % (row["idx"], coords))
    parts.append("<defs>%s</defs>" % "".join(defs))

    parts.append('<rect x="0" y="0" width="%.1f" height="%.1f" rx="3" '
                 'fill="url(#zground)"/>' % (WIDTH, HEIGHT))

    # The surface. Inset by a pixel on each side so adjacent fills carry a
    # 2px gap between them; no stroke, because the gap is the separator.
    for entry in cells:
        x0, z0, x1, z1 = cell_box(entry["cell"])
        left, top = sx(x0), sz(z1)
        width, height = sx(x1) - left, sz(z0) - top
        fill = 'url(#noread)' if not entry["read"] else _shade(entry["delta"])
        parts.append(
            '<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" rx="2.5" '
            'fill="%s"/>' % (left + 1, top + 1, width - 2, height - 2, fill))
        if entry["read"] and entry["whiff"] is not None:
            parts.append('<text x="%.1f" y="%.1f" class="zn">%.0f</text>'
                         % (left + width / 2, top + height / 2 + 4,
                            entry["whiff"]))
            # In-zone only: on a full-width band the dot ends up in a
            # far corner, detached from anything it describes, and reads
            # as a stray mark.
            if entry["damage"] and entry["cell"].startswith("Z"):
                parts.append('<circle cx="%.1f" cy="%.1f" r="3.2" '
                             'fill="#1d7a33" opacity="0.92"/>'
                             % (left + width - 7, top + 7))
        elif not entry["read"]:
            parts.append('<text x="%.1f" y="%.1f" class="zn zdim">-</text>'
                         % (left + width / 2, top + height / 2 + 4))

    # Home plate, seen from behind: the flat front edge faces the pitcher
    # and is farthest (top), the point is where the catcher sits and is
    # nearest (bottom). Drawn upside down until 2026-09-30. Under the zone,
    # in the band where pitches that miss low actually land.
    centre, base = WIDTH / 2, HEIGHT - 20
    parts.append('<ellipse cx="%.1f" cy="%.1f" rx="84" ry="17" '
                 'fill="url(#plateglow)"/>' % (centre, base + 4))
    parts.append(
        '<path d="M %.1f %.1f L %.1f %.1f L %.1f %.1f L %.1f %.1f L %.1f %.1f Z" '
        'fill="#ffffff" stroke="#8d9aa4" stroke-width="2" stroke-linejoin="round"/>'
        % (centre - 52, base - 27, centre + 52, base - 27, centre + 58, base - 15,
           centre, base, centre - 58, base - 15))
    parts.append('<path d="M %.1f %.1f L %.1f %.1f" stroke="#59666f" '
                 'stroke-width="2.4" stroke-linecap="round"/>'
                 % (centre - 52, base - 27, centre + 52, base - 27))

    # The strike zone, crisp over the field, with a light halo so the
    # outline reads against a saturated cell as well as a pale one.
    zx, zy = sx(-1.0), sz(1.0)
    zw, zh = sx(1.0) - zx, sz(0.0) - zy
    parts.append('<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" fill="none" '
                 'stroke="#fffffe" stroke-width="3.4" opacity="0.75"/>'
                 % (zx, zy, zw, zh))
    parts.append('<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" fill="none" '
                 'stroke="#16212b" stroke-width="1.9"/>' % (zx, zy, zw, zh))

    # Trails: a white casing under the colour, both fading toward the tail.
    for row in arrows:
        start, ctrl, end = trajectory((row["cx"], row["cz"]),
                                      (row["bx"], row["bz"]), p_throws, (row.get("rx"), row.get("rz")))
        path = "M %.1f %.1f Q %.1f %.1f %.1f %.1f" % (
            sx(start[0]), sz(start[1]), sx(ctrl[0]), sz(ctrl[1]),
            sx(end[0]), sz(end[1]))
        stroke = 2.6 + min(row["mix"], 50.0) / 50.0 * 3.4
        parts.append('<path d="%s" fill="none" stroke="url(#cs%d)" '
                     'stroke-width="%.2f" stroke-linecap="round"/>'
                     % (path, row["idx"], stroke + 2.8))
        parts.append('<path d="%s" fill="none" stroke="url(#tr%d)" '
                     'stroke-width="%.2f" stroke-linecap="round"/>'
                     % (path, row["idx"], stroke))

    # The ball at the arrival point, last so none hides under a trail -
    # and SPREAD, because pitchers throw several pitches to nearly the
    # same spot. Drawn at true positions the balls stack and the lower
    # ones vanish; seen live when Drohan's curveball disappeared under
    # his slider. The trail still ends at the true location, so the
    # measurement is unmoved and only the label shifts.
    anchors = [(sx(row["cx"]), sz(row["cz"])) for row in arrows]
    placed = _spread_badges(anchors, min_gap=21.0)
    for row, (ax, ay), (bx, by) in zip(arrows, anchors, placed):
        colour = GROUP_COLOR.get(row["group"], "#55636d")
        radius = 8.0 + min(row["mix"], 40.0) / 40.0 * 3.2
        if ((bx - ax) ** 2 + (by - ay) ** 2) ** 0.5 > radius:
            parts.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" '
                         'stroke="%s" stroke-width="1.2" opacity="0.55"/>'
                         % (ax, ay, bx, by, colour))
        parts.append('<circle cx="%.1f" cy="%.1f" r="%.1f" fill="#fffffe" '
                     'opacity="0.92"/>' % (bx, by, radius + 1.6))
        parts.append('<circle cx="%.1f" cy="%.1f" r="%.1f" fill="%s"/>'
                     % (bx, by, radius, colour))
        parts.append('<text x="%.1f" y="%.1f" class="badge">%d</text>'
                     % (bx, by + 3.4, row["idx"]))

    # Which edge is "inside" depends entirely on who is batting, and a
    # zone box with no handedness cue is the easiest thing to read
    # backwards. Placed just under the zone rather than at the very foot,
    # where the plate now sits.
    parts.append('<text x="4" y="%.1f" class="axis">%s</text>'
                 % (sz(0.0) + 15, html.escape(near)))
    parts.append('<text x="%.1f" y="%.1f" class="axis" text-anchor="end">%s</text>'
                 % (WIDTH - 4, sz(0.0) + 15, html.escape(far)))

    # A hair of inset shadow at the frame edge.
    parts.append('<rect x="0.9" y="0.9" width="%.1f" height="%.1f" rx="3" '
                 'fill="none" stroke="rgba(22,33,43,0.13)" stroke-width="1.8"/>'
                 % (WIDTH - 1.8, HEIGHT - 1.8))

    return ('<svg width="%d" height="%d" viewBox="0 0 %d %d" '
            'xmlns="http://www.w3.org/2000/svg">%s</svg>'
            % (WIDTH, HEIGHT, WIDTH, HEIGHT, "".join(parts)))


def pitch_rows(arrows: list[dict], stand: str) -> str:
    """The table beside the box, keyed to the numbered badges."""
    from .zones import cell_short

    if not arrows:
        return ('<div class="pnone">No pitch-level shape on record for him '
                'against this side yet.</div>')

    out = []
    for row in arrows:
        color = GROUP_COLOR.get(row["group"], "#55636d")
        if row["whiff"] is not None and row["lg_whiff"] is not None:
            edge = row["whiff"] - row["lg_whiff"]
            # No "whiff" suffix per row: five repetitions of the word did
            # not fit the 290px column and the last one clipped. The
            # column header carries it once instead.
            # Rounds to zero either way: show it as a tie rather than as
            # "-0", which reads like a typo and is not a number anyone
            # writes.
            if abs(edge) < 0.5:
                whiff = '<em>±0</em>'
            else:
                whiff = ('<em class="%s">%s%.0f</em>'
                         % ("hot" if edge > 1 else "",
                            "+" if edge > 0 else "−", abs(edge)))
        else:
            whiff = '<em class="dim">thin</em>'
        # Command as a radius in inches, which is what the ellipses would
        # have shown had they been legible.
        command = round(((row["sdx"] * FT_PER_X) ** 2
                         + (row["sdz"] * FT_PER_Z) ** 2) ** 0.5 * 12)
        out.append(
            '<div class="prow">'
            '<span class="pbadge" style="background:%s">%d</span>'
            '<span class="pname">%s</span>'
            '<span class="pmix">%.0f%%</span>'
            '<span class="pvelo">%.0f</span>'
            '<span class="ploc">%s</span>'
            '<span class="pwhiff">%s</span>'
            '</div>'
            % (color, row["idx"], html.escape(row["name"]), row["mix"],
               row["velo"], html.escape(cell_short(row["cell"], stand)), whiff))
    return "".join(out)
