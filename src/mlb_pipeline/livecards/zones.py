"""The card's 13-cell zone grid: its geometry and its names.

Shared by render.py (which draws it) and comment.py (which describes it)
for the same reason the dbt macros are shared - if the picture and the
prose disagree about which cell is "up and away", the card contradicts
itself in a way no test would catch.

THE GRID is the 3x3 in-zone square plus a four-band ring: UP and DN are
full-width bands above and below, so XL and XR span only the zone's own
vertical extent. That ordering comes from matchup_zone_grid_cell in
dbt/macros/matchup.sql and is what makes the ring a drawable picture
frame rather than four overlapping rectangles. It must not be changed on
one side only.

COORDINATES are normalised exactly as the models publish them: x in zone
half-widths, so the called-strike edges are -1 and +1; z as a fraction
of this batter's own zone height, so 0 is the bottom of the zone and 1
the top. Nothing here converts to feet.

HANDEDNESS. Column 0 is the third-base side - ALWAYS, in every cell
label, because that is a fact about the coordinate system rather than
about the hitter. Verified empirically, not assumed: a hit-by-pitch sits
at plate_x -1.92 for a right-handed batter and +2.01 for a left-handed
one (CLAUDE.md fact #21). So column 0 is INSIDE to a right-hander and
OUTSIDE to a left-hander, and only these functions know that.
"""
from __future__ import annotations

# The ring, then the 3x3 in column-major order - the same list
# matchup_zone_grid_cells() builds, and the dense-grid test asserts a
# batter has all thirteen.
RING = ["UP", "DN", "XL", "XR"]
IN_ZONE = ["Z%d%d" % (col, row) for col in range(3) for row in range(3)]
CELLS = RING + IN_ZONE

# How far out the drawn picture extends, in the same normalised units.
# The ring is unbounded in the data (DN is everything below the zone, to
# the dirt), so the drawing has to choose a finite edge; these are the
# extents of the box, not a filter on what fell into each band.
VIEW_X = 2.1
VIEW_Z_LOW = -0.75
VIEW_Z_HIGH = 1.75

_ROW_WORD = {0: "low", 1: "middle", 2: "up"}
# Column 0 is the third-base side. What that means to the hitter flips
# with his handedness, and this dict is the only place that knows it.
_COL_WORD = {
    "R": {0: "inside", 1: "middle", 2: "away"},
    "L": {0: "away", 1: "middle", 2: "inside"},
}


def cell_phrase(cell: str, stand: str) -> str:
    """Name a cell the way a hitter would, given who is batting."""
    if cell == "UP":
        return "above the zone"
    if cell == "DN":
        return "below the zone"
    if cell in ("XL", "XR"):
        # XL is the third-base side of the plate, XR the first-base side.
        col = 0 if cell == "XL" else 2
        return "off the plate %s" % _COL_WORD.get(stand, _COL_WORD["R"])[col]
    if not (len(cell) == 3 and cell[0] == "Z"):
        return cell
    col, row = int(cell[1]), int(cell[2])
    horizontal = _COL_WORD.get(stand, _COL_WORD["R"])[col]
    vertical = _ROW_WORD[row]
    # COMMA-FREE, all of them. These phrases are dropped into the card's
    # written reads, which are held to one sentence and at most one comma -
    # so a location that spends the sentence's only comma on itself leaves
    # none for the clause that needs it.
    if horizontal == "middle" and vertical == "middle":
        return "middle-middle"
    if horizontal == "middle":
        return "%s over the middle" % vertical
    if vertical == "middle":
        return "thigh-high %s" % horizontal
    return "%s and %s" % (vertical, horizontal)


# Abbreviations for the pitch table, where the full phrase does not fit.
# The table column is about 150px of 10px mono; "up in the middle of the
# plate" overflowed it and clipped the whiff figure beside it.
_SHORT_ROW = {0: "low", 1: "mid", 2: "up"}
_SHORT_COL = {"R": {0: "in", 1: "mid", 2: "away"},
              "L": {0: "away", 1: "mid", 2: "in"}}


def cell_short(cell: str, stand: str) -> str:
    """The same cell, named for a narrow table column."""
    if cell == "UP":
        return "above zone"
    if cell == "DN":
        return "below zone"
    if cell in ("XL", "XR"):
        col = 0 if cell == "XL" else 2
        return "off %s" % _SHORT_COL.get(stand, _SHORT_COL["R"])[col]
    if not (len(cell) == 3 and cell[0] == "Z"):
        return cell
    col, row = int(cell[1]), int(cell[2])
    horizontal = _SHORT_COL.get(stand, _SHORT_COL["R"])[col]
    vertical = _SHORT_ROW[row]
    if horizontal == "mid" and vertical == "mid":
        return "middle-middle"
    return "%s-%s" % (vertical, horizontal)


def cell_box(cell: str) -> tuple[float, float, float, float]:
    """The cell's rectangle as (x0, z0, x1, z1) in normalised units.

    The ring bands are clipped to the drawn view rather than to their
    true extent, which is unbounded - see VIEW_* above.
    """
    if cell == "UP":
        return (-VIEW_X, 1.0, VIEW_X, VIEW_Z_HIGH)
    if cell == "DN":
        return (-VIEW_X, VIEW_Z_LOW, VIEW_X, 0.0)
    if cell == "XL":
        return (-VIEW_X, 0.0, -1.0, 1.0)
    if cell == "XR":
        return (1.0, 0.0, VIEW_X, 1.0)
    col, row = int(cell[1]), int(cell[2])
    x0 = -1.0 + col * (2.0 / 3.0)
    z0 = row / 3.0
    return (x0, z0, x0 + 2.0 / 3.0, z0 + 1.0 / 3.0)


def cell_at(norm_x: float, norm_z: float) -> str:
    """Which cell a normalised location falls in.

    The CASE order of matchup_zone_grid_cell, in Python. Exists so the
    render can put a pitch's centre in the right cell without a second
    query, and so a mismatch between the two implementations is a single
    obvious function rather than scattered comparisons.
    """
    if norm_z > 1:
        return "UP"
    if norm_z < 0:
        return "DN"
    if norm_x < -1:
        return "XL"
    if norm_x > 1:
        return "XR"
    col = min(2, max(0, int((norm_x + 1) * 1.5)))
    row = min(2, max(0, int(norm_z * 3)))
    return "Z%d%d" % (col, row)
