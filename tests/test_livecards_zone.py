"""Tests for the card's zone picture and its written commentary.

No network, no Docker, no warehouse - same posture as test_livecards.py.
The one exception is deliberate: the commentary's HTTP path is exercised
against a real stub server on a loopback port, because it is live-path
code that runs once per plate appearance and mocking urlopen would test
the mock rather than the request.
"""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import re

import pytest

from mlb_pipeline.livecards import comment, render, widecard, zoneplot, zones

# The paragraph break the model is asked to separate its two notes with.
# Named rather than written inline so a stub reply reads clearly.
PARA = "\n\n"

# ---------------------------------------------------------------------
# The grid: handedness, geometry, and agreement with the SQL
# ---------------------------------------------------------------------


def test_column_zero_is_inside_to_a_righty_and_away_to_a_lefty():
    """The whole handedness contract, in one assertion.

    Column 0 is the third-base side always (CLAUDE.md fact #21), so it is
    the near side to a right-hander and the far side to a left-hander. If
    this ever flips, every card names its cells backwards while the
    picture stays unchanged - the prose and the drawing would disagree
    and nothing else would notice.
    """
    assert "inside" in zones.cell_phrase("Z01", "R")
    assert "away" in zones.cell_phrase("Z01", "L")
    assert "away" in zones.cell_phrase("Z21", "R")
    assert "inside" in zones.cell_phrase("Z21", "L")
    # The off-plate bands mirror the same way.
    assert "inside" in zones.cell_phrase("XL", "R")
    assert "away" in zones.cell_phrase("XL", "L")


def test_vertical_names_do_not_depend_on_handedness():
    for stand in ("L", "R"):
        assert zones.cell_phrase("UP", stand) == "above the zone"
        assert zones.cell_phrase("DN", stand) == "below the zone"
        assert "low" in zones.cell_phrase("Z10", stand)
        assert "up" in zones.cell_phrase("Z12", stand)


def test_middle_middle_is_named_once_not_twice():
    assert zones.cell_phrase("Z11", "R") == "middle-middle"
    assert zones.cell_short("Z11", "R") == "middle-middle"


def test_short_names_stay_short():
    """The table column is ~150px of 10px mono; long phrases clipped the
    whiff figure beside them on the first render."""
    for cell in zones.CELLS:
        for stand in ("L", "R"):
            assert len(zones.cell_short(cell, stand)) <= 13, (cell, stand)


@pytest.mark.parametrize("norm_x,norm_z,expected", [
    (0.0, 0.5, "Z11"),          # dead centre
    (-0.9, 0.05, "Z00"),        # bottom third-base corner
    (0.9, 0.95, "Z22"),         # top first-base corner
    (0.0, 1.4, "UP"),           # above, regardless of x
    (1.8, 1.4, "UP"),           # UP wins over XR - the CASE order
    (0.0, -0.3, "DN"),
    (-1.9, -0.3, "DN"),         # DN wins over XL
    (-1.5, 0.5, "XL"),
    (1.5, 0.5, "XR"),
    (-1.0, 0.5, "Z01"),         # the edge itself is in the zone
    (1.0, 0.5, "Z21"),
])
def test_cell_at_reproduces_the_sql_case_order(norm_x, norm_z, expected):
    """cell_at is a second implementation of matchup_zone_grid_cell.

    Two implementations of one partition is a real risk, and the ring's
    precedence is the part that matters: UP and DN are full-width bands,
    so a pitch high and wide is UP, not XR. Get that wrong and the drawn
    ring stops being the partition the numbers were computed on.
    """
    assert zones.cell_at(norm_x, norm_z) == expected


def test_every_cell_has_a_box_and_the_boxes_tile_the_zone():
    boxes = {c: zones.cell_box(c) for c in zones.CELLS}
    assert len(boxes) == 13
    # The nine in-zone cells must exactly cover [-1,1] x [0,1].
    area = 0.0
    for cell in zones.IN_ZONE:
        x0, z0, x1, z1 = boxes[cell]
        assert -1.0 - 1e-9 <= x0 < x1 <= 1.0 + 1e-9
        assert -1e-9 <= z0 < z1 <= 1.0 + 1e-9
        area += (x1 - x0) * (z1 - z0)
    assert area == pytest.approx(2.0)


def test_cell_box_agrees_with_cell_at_at_every_box_centre():
    """The strongest available check that the drawing and the
    classification describe the same grid: the centre of each drawn
    rectangle must classify back to that same cell."""
    for cell in zones.IN_ZONE:
        x0, z0, x1, z1 = zones.cell_box(cell)
        assert zones.cell_at((x0 + x1) / 2, (z0 + z1) / 2) == cell


# ---------------------------------------------------------------------
# The drawing
# ---------------------------------------------------------------------


def _bundle_with_zone():
    """A bundle carrying just the keys the zone picture reads."""
    league = {c: {"swing": 45.0, "whiff": 22.0, "xba": 0.330}
              for c in zones.CELLS}
    surface = {c: {"swings": 60, "read": True, "seen": 7.0, "swing": 46.0,
                   "whiff": 22.0, "xba": 0.330, "barrel": 6.0}
               for c in zones.CELLS}
    # One cell he cannot handle, one he punishes, one with no evidence.
    surface["DN"] = dict(surface["DN"], whiff=40.0)
    surface["Z11"] = dict(surface["Z11"], xba=0.450)
    surface["Z22"] = dict(surface["Z22"], read=False, swings=3)
    return {
        "zone": {"111": surface},
        "league_zone": league,
        "arrows": {"222_R": [
            # A right-hander's fastball: arm-side run is NEGATIVE in the
            # catcher's frame, and it rides.
            {"type": "FF", "name": "4-Seam Fastball", "group": "FB", "n": 500,
             "mix": 55.0, "cx": -0.2, "cz": 0.7, "bx": -0.9, "bz": 0.75,
             "sdx": 0.9, "sdz": 0.5, "velo": 95.0, "inzone": 45.0,
             "whiff": 25.0, "lg_whiff": 21.0},
            # ...and his sweeper goes the other way.
            {"type": "ST", "name": "Sweeper", "group": "BRK", "n": 200,
             "mix": 25.0, "cx": 0.6, "cz": 0.2, "bx": 1.0, "bz": -0.4,
             "sdx": 0.9, "sdz": 0.5, "velo": 82.0, "inzone": 38.0,
             "whiff": None, "lg_whiff": None},
        ]},
    }


def test_batter_cells_are_dense_even_when_the_bundle_is_empty():
    """A bundle frozen before the zone keys existed must render a card,
    not raise. The watcher reads a file written hours earlier."""
    cells = zoneplot.batter_cells({}, 111)
    assert len(cells) == 13
    assert all(not c["read"] for c in cells)


def test_batter_cells_flags_damage_and_missing_reads():
    cells = {c["cell"]: c for c in zoneplot.batter_cells(_bundle_with_zone(), 111)}
    assert cells["Z11"]["damage"] is True        # .450 against a .330 league
    assert cells["DN"]["damage"] is False
    assert cells["DN"]["delta"] == pytest.approx(18.0)
    assert cells["Z22"]["read"] is False


def test_arrows_are_numbered_by_usage_and_tagged_with_their_cell():
    arrows = zoneplot.ordered_arrows(_bundle_with_zone(), 222, "R")
    assert [a["idx"] for a in arrows] == [1, 2]
    assert arrows[0]["type"] == "FF"             # 55% before 25%
    assert arrows[0]["cell"] == zones.cell_at(-0.2, 0.7)


def test_arrow_is_drawn_from_no_movement_to_where_it_arrives():
    """The arrow's direction is the whole claim of the picture.

    A right-hander's fastball runs toward negative plate_x, which is
    screen LEFT, and rides upward, which is screen UP. So the tail must
    sit to the RIGHT of and BELOW the head. Drawn the other way the card
    is still perfectly legible and completely wrong - see CLAUDE.md fact
    #21 and assert_matchup_zone_break_frame.
    """
    bundle = _bundle_with_zone()
    fastball = bundle["arrows"]["222_R"][0]
    head_x, head_z = fastball["cx"], fastball["cz"]
    tail_x, tail_z = head_x - fastball["bx"], head_z - fastball["bz"]

    assert tail_x > head_x, "arm-side run must move the ball to screen left"
    assert zoneplot.sx(tail_x) > zoneplot.sx(head_x)
    assert tail_z < head_z, "a riding fastball must arrive above its tail"
    assert zoneplot.sz(tail_z) > zoneplot.sz(head_z)   # screen y is inverted


def test_svg_draws_every_cell_and_every_arrow():
    bundle = _bundle_with_zone()
    cells = zoneplot.batter_cells(bundle, 111)
    arrows = zoneplot.ordered_arrows(bundle, 222, "R")
    svg = zoneplot.svg(cells, arrows, "R")

    assert svg.startswith("<svg") and svg.endswith("</svg>")
    assert svg.count("<rect") >= 14               # 13 cells plus the zone
    assert "url(#noread)" in svg                  # the unreadable cell
    # Each pitch is a trail with its own fading gradient, ending in a
    # ball - the arrowheads went when the arrows became trajectories.
    assert svg.count("url(#tr1)") == 1 and svg.count("url(#tr2)") == 1
    assert svg.count("url(#cs1)") == 1            # the white casing under it
    assert 'class="badge">1<' in svg and 'class="badge">2<' in svg
    # Orientation cue, without which the box can be read backwards.
    assert "inside" in svg and "away" in svg


def test_svg_separates_cells_with_a_gap_not_a_border():
    """The sterility was the hairline rule around every cell, not the
    crispness - blurring the field was tried and was worse, because the
    cells are the data."""
    bundle = _bundle_with_zone()
    svg = zoneplot.svg(zoneplot.batter_cells(bundle, 111),
                       zoneplot.ordered_arrows(bundle, 222, "R"), "R")
    assert "feGaussianBlur" not in svg
    assert 'stroke="#e2e9ed"' not in svg           # the old per-cell rule


def test_svg_draws_a_plate_under_the_zone():
    """The one unmistakably baseball element, and what orients a reader
    as being behind the hitter looking out."""
    bundle = _bundle_with_zone()
    svg = zoneplot.svg(zoneplot.batter_cells(bundle, 111),
                       zoneplot.ordered_arrows(bundle, 222, "R"), "R")
    assert "plateglow" in svg
    # Its front edge sits below the bottom of the strike zone.
    assert zoneplot.HEIGHT - 20 > zoneplot.sz(0.0)


def test_svg_is_scaled_honestly_on_both_axes():
    """A foot horizontally and a foot vertically must be the same number
    of pixels, or the break arrows render at the wrong angle."""
    px_per_ft_x = zoneplot.PX_PER_X / zoneplot.FT_PER_X
    px_per_ft_z = zoneplot.PX_PER_Z / zoneplot.FT_PER_Z
    assert px_per_ft_x == pytest.approx(px_per_ft_z)


def test_badges_are_pushed_apart_when_pitches_share_a_location():
    """Three pitches to the same spot must not stack into one badge."""
    coincident = [(100.0, 100.0)] * 3
    spread = zoneplot._spread_badges(coincident, min_gap=18.0)
    for i in range(len(spread)):
        for j in range(i + 1, len(spread)):
            dx = spread[i][0] - spread[j][0]
            dy = spread[i][1] - spread[j][1]
            assert (dx * dx + dy * dy) ** 0.5 >= 17.0


def test_badge_spreading_is_deterministic():
    """Two renders of one card must produce identical bytes; a layout
    that depended on iteration order would change the PNG every time and
    make a diff of two cards meaningless."""
    points = [(50.0, 50.0), (50.0, 50.0), (55.0, 52.0)]
    assert zoneplot._spread_badges(list(points)) == \
        zoneplot._spread_badges(list(points))


def test_arrow_tails_are_clamped_inside_the_box():
    """A big break can put a tail off-canvas, where the line runs flush
    to the frame and reads as a clipping bug rather than a long arrow."""
    x, z = zoneplot._clamp_to_view(-9.0, 9.0)
    assert -zones.VIEW_X <= x <= zones.VIEW_X
    assert zones.VIEW_Z_LOW <= z <= zones.VIEW_Z_HIGH


# ---------------------------------------------------------------------
# The screenshot byte ceiling
# ---------------------------------------------------------------------


@pytest.mark.parametrize("height", [1200, 1500, 1800, 1950, 2200, 2400, 3000])
def test_screenshot_scale_stays_under_the_byte_ceiling(height):
    """The ceiling is real and measured (see render.MAX_SCREENSHOT_BYTES).

    Above it Chromium's compositor rejects the captured frame, the GPU
    process dies with exit_code=9, and Chromium exits 0 having written no
    file. A layout that grows taller must lose sharpness, never the
    render.
    """
    scale = render.screenshot_scale(640, height)
    assert 1.0 <= scale <= 2.0
    assert (640 * scale) * (height * scale) * 4 <= render.MAX_SCREENSHOT_BYTES


def test_screenshot_scale_prefers_sharpness_when_there_is_room():
    assert render.screenshot_scale(640, 1000) == 2.0
    # ...and gives it up as the card grows, monotonically.
    scales = [render.screenshot_scale(640, h)
              for h in (1000, 1500, 2000, 2500, 3000)]
    assert scales == sorted(scales, reverse=True)


# ---------------------------------------------------------------------
# The written commentary
# ---------------------------------------------------------------------


def _card_bundle(batter_name="Kyle Schwarber", pitcher_name="John Schreiber"):
    """The zone bundle plus everything build_html and the payload read."""
    bundle = _bundle_with_zone()
    bundle.update({
        "game_pk": 900002,
        "league": {"K": 22.0, "BB": 9.0, "GB": 21.0, "AIR": 24.0,
                   "HIT": 18.0, "HR": 3.0, "HBP": 1.0},
        "spread": {"K": 4.5, "BB": 2.9, "GB": 3.8, "AIR": 3.7,
                   "HIT": 5.3, "HR": 1.0},
        "batters": {"111": {
            "id": 111, "name": batter_name, "stand": "R", "pa": 640,
            "pitches": 2500,
            "line": {"K": 24.0, "BB": 13.0, "GB": 20.0, "AIR": 24.0,
                     "HIT": 17.0, "HR": 5.0, "HBP": 1.0}}},
        "pitchers": {"222": {
            "id": 222, "name": pitcher_name, "throws": "R", "bf": 229,
            "pitches": 1994, "gs": 0, "g": 62, "pen": True,
            "line": {"K": 17.0, "BB": 10.0, "GB": 22.0, "AIR": 24.0,
                     "HIT": 18.0, "HR": 3.0, "HBP": 1.0}}},
        "cards": {"111_222": {
            "t": {"1": [13.5, 14.1, 23.4, 26.6, 18.7, 2.4, 1.0],
                  "2": [13.5, 14.1, 23.4, 26.6, 18.7, 2.4, 1.0],
                  "3": [13.5, 14.1, 23.4, 26.6, 18.7, 2.4, 1.0]},
            "h2h": 0, "ok": True}},
    })
    return bundle


def _payload():
    bundle = _card_bundle()
    cells = zoneplot.batter_cells(bundle, 111)
    arrows = zoneplot.ordered_arrows(bundle, 222, "R")
    proj = {"K": 13.5, "BB": 14.1, "GB": 23.4, "AIR": 26.6,
            "HIT": 18.7, "HR": 2.4, "HBP": 1.0}
    return comment.build_payload(bundle, 111, 222, 2,
                                 proj, zoneplot.top_cells(cells), arrows)


def test_derived_prose_never_mangles_a_name():
    """str.capitalize() lowercases the whole remainder of the string and
    turned "John Schreiber" into "John schreiber" on the first render. A
    name is the one thing on a card that must survive intact."""
    _, pitcher_text = comment.derive(_payload())
    # The read uses the last name (the card prints the full one), and it
    # must arrive capitalised.
    assert "Schreiber" in pitcher_text
    assert "schreiber" not in pitcher_text


def test_derived_prose_is_two_non_empty_reads_ending_in_a_full_stop():
    for text in comment.derive(_payload()):
        assert text and text[0].isupper() and text.endswith(".")


def test_each_derived_read_is_exactly_one_sentence():
    """A card is read in a glance. Everything left out of these two
    sentences is already on the card somewhere a reader can scan faster
    than prose."""
    for text in comment.derive(_payload()):
        assert comment._one_sentence(text) == text, text
        assert len(comment._SENTENCE_SPLIT.split(text)) == 1, text


def test_a_decimal_point_does_not_end_a_sentence():
    """"0.363" must not read as two sentences."""
    assert comment._one_sentence("He hits 0.363 on contact.") ==         "He hits 0.363 on contact."


def test_a_second_sentence_is_trimmed_when_it_adds_nothing():
    kept = comment._one_sentence("Judge chases upstairs. He is dangerous.")
    assert kept == "Judge chases upstairs."


def test_a_second_sentence_carrying_a_figure_is_refused_not_trimmed():
    """Trimming would silently drop a number, which is worse than plain
    prose - so this falls back instead."""
    assert comment._one_sentence(
        "Judge chases upstairs. He misses 50.1% there.") is None


def test_derived_prose_cites_only_supported_numbers():
    """The fallback must pass the same guard the model's output does -
    otherwise the guard is only as good as the path it never checks."""
    payload = _payload()
    allowed = comment._allowed_numbers(payload)
    for text in comment.derive(payload):
        ok, offender = comment.numbers_are_supported(text, allowed)
        assert ok, "derived prose cited an unsupported number: %s" % offender


def test_numeric_guard_accepts_rounding():
    allowed = {64.7, 51.9, 0.397, 95.0}
    assert comment.numbers_are_supported("he misses 65% against 52%", allowed)[0]
    assert comment.numbers_are_supported("95 mph", allowed)[0]
    assert comment.numbers_are_supported("a .397 hitter on contact", allowed)[0]


def test_numeric_guard_rejects_a_plausible_invention():
    """Why the tolerance is RELATIVE and not absolute: an invented .320
    sits close to a real .397 in absolute terms and must still fail."""
    ok, offender = comment.numbers_are_supported("a .320 hitter", {0.397})
    assert not ok
    # Reported with its leading point, as written, so a log line names the
    # token a reader can find in the text.
    assert offender == ".320"


def test_numeric_guard_allows_the_trip_through_the_order():
    assert comment.numbers_are_supported("on his 2nd trip", set())[0]


# ---- the HTTP path, against a real stub ------------------------------


class _Stub(BaseHTTPRequestHandler):
    """Minimal OpenAI-compatible chat-completions endpoint."""

    reply = ""
    # Per-call replies, consumed in order before falling back to `reply`.
    replies: list = []
    seen: list = []

    def do_POST(self):                          # noqa: N802 - stdlib name
        length = int(self.headers.get("Content-Length", 0))
        _Stub.seen.append(json.loads(self.rfile.read(length)))
        body = json.dumps(
            {"choices": [{"message": {"content": _Stub.replies.pop(0)
                                      if _Stub.replies else _Stub.reply}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):               # keep the test output clean
        pass


@pytest.fixture
def stub():
    server = HTTPServer(("127.0.0.1", 0), _Stub)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    _Stub.seen = []
    _Stub.replies = []
    yield "http://127.0.0.1:%d" % server.server_port
    server.shutdown()
    server.server_close()


def _reworded(payload):
    """A stand-in for a faithful rewrite: different words, same figures.

    The stub replies have to keep every number the derived note carries,
    because that is now enforced - a reply of freely invented prose is
    rejected for dropping figures, which is correct behaviour and makes it
    useless for testing anything else.
    """
    batter_note, pitcher_note = comment.derive(payload)
    # Note two keeps its opening words (the opening guard), so its change
    # goes at the end.
    return ("Watch: " + batter_note, pitcher_note.rstrip(".") + " tonight.")


def test_model_prose_is_used_when_it_checks_out(stub):
    payload = _payload()
    batter_reply, pitcher_reply = _reworded(payload)
    _Stub.reply = batter_reply + PARA + pitcher_reply
    batter_text, pitcher_text, source = comment.generate(
        payload, url=stub, model="stub", timeout=10)
    assert source == "model"
    # The model's own wording came through, not the derived text.
    assert batter_text.startswith("Watch:")
    assert pitcher_text.endswith("tonight.")


def test_the_request_disables_thinking_and_sends_the_numbers(stub):
    _Stub.reply = "One.\n\nTwo."
    comment.generate(_payload(), url=stub, model="stub", timeout=10)
    sent = _Stub.seen[-1]
    assert sent["model"] == "stub"
    # A hybrid-reasoning model left in thinking mode wrecks both the
    # latency budget and the output shape. Sent two ways because the two
    # runtimes read different keys.
    assert sent["chat_template_kwargs"]["enable_thinking"] is False
    assert sent["enable_thinking"] is False
    assert sent["messages"][0]["role"] == "system"
    assert "Schwarber" in sent["messages"][1]["content"]


def test_an_invented_number_falls_back_rather_than_shipping(stub):
    """The failure this guard exists for: fluent prose carrying a
    statistic nobody measured, on a card made entirely of measured
    quantities."""
    _Stub.reply = ("He is hitting .412 against right-handers this year.\n\n"
                   "Schreiber has a 2.31 earned run average.")
    batter_text, _, source = comment.generate(
        _payload(), url=stub, model="stub", timeout=10)
    assert source.startswith("fallback:unsupported_number")
    assert ".412" not in batter_text
    assert batter_text == comment.derive(_payload())[0]


def test_wrong_shape_falls_back(stub):
    _Stub.reply = "Just the one paragraph, which is not what was asked for."
    _, _, source = comment.generate(_payload(), url=stub, model="stub", timeout=10)
    assert source == "fallback:shape"


def test_a_think_block_is_stripped_before_the_check(stub):
    payload = _payload()
    batter_reply, pitcher_reply = _reworded(payload)
    _Stub.reply = ("<think>The user wants two paragraphs. Let me consider "
                   "999999 irrelevant things.</think>\n"
                   + batter_reply + PARA + pitcher_reply)
    batter_text, _, source = comment.generate(
        payload, url=stub, model="stub", timeout=10)
    assert source == "model"
    assert "think" not in batter_text and "999999" not in batter_text


def test_an_unreachable_endpoint_still_produces_a_card():
    """The whole point of the ordering in comment.generate: a commentary
    section must never be able to block a card."""
    batter_text, pitcher_text, source = comment.generate(
        _payload(), url="http://127.0.0.1:1", model="stub", timeout=1)
    assert source.startswith("fallback:unreachable")
    assert batter_text and pitcher_text


def test_no_configured_endpoint_is_not_an_error():
    _, _, source = comment.generate(_payload(), url="", model="stub")
    assert source == "fallback:disabled"


# ---------------------------------------------------------------------
# The card as a whole
# ---------------------------------------------------------------------


def test_build_html_renders_all_five_sections():
    html = render.build_html(_card_bundle(), 111, 222, 2, "Top 5th · trip 2", "",
                             bat_today="1-for-2", pit_today="1.0 IP · 2 K",
                             commentary=("Batter read here.",
                                         "Pitcher read here.", "model"))
    assert "Kyle Schwarber" in html and "John Schreiber" in html   # 1 season
    assert "1-for-2" in html and "1.0 IP · 2 K" in html            # 2 tonight
    assert "<svg" in html and "4-Seam Fastball" in html            # 3 zone
    assert "Batter read here." in html                             # 4 the read
    assert "Pitcher read here." in html
    assert "Reaches base, any way" in html                         # 5 outcome
    # A model-written card carries no "derived" tag.
    assert ">derived<" not in html


def test_a_derived_card_says_so():
    html = render.build_html(_card_bundle(), 111, 222, 1, "Top 1st · trip 1", "",
                             commentary=("B.", "P.", "fallback:disabled"))
    assert ">derived<" in html


def test_build_html_needs_no_network_when_commentary_is_supplied(monkeypatch):
    """build_html is what a test and a --dry-run exercise; it must not be
    able to reach for the endpoint when the caller already has the text."""
    def explode(*args, **kwargs):
        raise AssertionError("build_html attempted a request")

    monkeypatch.setattr(comment, "generate", explode)
    html = render.build_html(_card_bundle(), 111, 222, 1, "s", "",
                             commentary=("B.", "P.", "model"))
    assert "B." in html


def test_numeric_guard_ignores_digits_inside_a_word():
    """Pitch names carry digits. The guard tripped on its own fallback
    prose - "the 4-seam fastball" - before the pattern excluded them."""
    assert comment.numbers_are_supported("he leads with the 4-Seam Fastball",
                                         set())[0]
    assert comment.numbers_are_supported("a 2-seam in on the hands", set())[0]


def test_comparisons_are_precomputed_for_the_model():
    """The model must never have to work out a direction.

    It got one backwards on the first real generation - "29.59% ... above
    the league average of 33.4%" - and the numeric guard passed it,
    because both numbers were real. The guard checks provenance, not
    claims, so the direction is computed here instead.
    """
    payload = _payload()
    cells = payload["batter"]["zone_cells"]
    assert cells, "no cells to check"
    for cell in cells:
        assert "his_whiff_vs_league" in cell
        phrase = cell["his_whiff_vs_league"]
        mine, league = cell["his_whiff_pct_per_swing"], cell["league_whiff_pct_per_swing"]
        if abs(mine - league) < 1.0:
            assert phrase == "about the same as league average"
        elif mine > league:
            assert "ABOVE" in phrase
        else:
            assert "BELOW" in phrase
    for pitch in payload["pitcher"]["pitches"]:
        assert "his_whiff_vs_league" in pitch


def test_versus_refuses_a_direction_it_cannot_support():
    assert comment._versus(None, 20.0) is None
    assert comment._versus(20.0, None) is None
    # Under a point is called level, not given a spurious direction.
    assert comment._versus(20.4, 20.0) == "about the same as league average"
    assert "ABOVE" in comment._versus(30.0, 20.0)
    assert "BELOW" in comment._versus(10.0, 20.0)


def test_the_prompt_asks_for_a_rewrite_not_an_analysis():
    """The model rewrites the derived notes rather than working from the
    numbers - see SYSTEM_PROMPT for the three failures that forced it."""
    assert "REWRITE ONLY" in comment.SYSTEM_PROMPT
    assert "Add nothing" in comment.SYSTEM_PROMPT
    assert "career" in comment.SYSTEM_PROMPT          # the fabrication it bans
    assert "Do not reinterpret" in comment.SYSTEM_PROMPT


def test_a_number_inside_a_precomputed_phrase_is_allowed():
    """The delta in "3.8 points ABOVE league average" was computed by this
    module and handed to the model, so quoting it is not invention.
    Walking only numeric fields rejected all three of the first real
    generations for exactly this."""
    payload = _payload()
    allowed = comment._allowed_numbers(payload)
    phrases = [c["his_whiff_vs_league"] for c in payload["batter"]["zone_cells"]
               if c["his_whiff_vs_league"] and "league average" in c["his_whiff_vs_league"]
               and "about the same" not in c["his_whiff_vs_league"]]
    assert phrases, "no directional phrases in the payload to check"
    for phrase in phrases:
        delta = float(phrase.split()[0])
        assert comment.numbers_are_supported("moves %.1f points" % delta, allowed)[0]


def test_the_model_is_handed_the_derived_notes_to_rewrite(stub):
    """The user message must be the derived prose, not the payload: the
    model's job is phrasing, and interpretation stays in Python."""
    _Stub.reply = "One.\n\nTwo."
    payload = _payload()
    comment.generate(payload, url=stub, model="stub", timeout=10)
    user = _Stub.seen[-1]["messages"][1]["content"]
    expected_batter, expected_pitcher = comment.derive(payload)
    assert expected_batter in user
    assert expected_pitcher in user
    # The raw payload JSON must NOT be what it reads.
    assert "zone_cells" not in user


def test_the_derived_batter_note_names_the_batter():
    """A note opening with a bare "he" left the rewrite guessing the
    subject, and it guessed wrong - describing the batter as throwing."""
    batter_text, _ = comment.derive(_payload())
    assert batter_text.startswith("Schwarber ")


def test_a_two_sentence_rewrite_with_a_split_number_falls_back(stub):
    # 40.0 is a real figure in this payload, so the numeric guard passes
    # and the length rule is what this exercises - the guard runs first and
    # would otherwise be the thing rejecting it.
    _Stub.reply = ("Judge chases upstairs. He misses 40.0% of them.\n\n"
                   "Gallen leads with the slider.")
    _, _, source = comment.generate(_payload(), url=stub, model="stub", timeout=10)
    assert source == "fallback:too_long"


def test_a_tidy_trailing_sentence_is_simply_trimmed(stub):
    payload = _payload()
    batter_note, pitcher_note = comment.derive(payload)
    # The trailing sentence carries no figure, so trimming it loses
    # nothing and the kept sentence still holds every number.
    _Stub.reply = (batter_note + " Watch for it."
                   + PARA + pitcher_note + " It plays.")
    batter_text, pitcher_text, source = comment.generate(
        payload, url=stub, model="stub", timeout=10)
    assert source == "model"
    assert batter_text == batter_note
    assert pitcher_text == pitcher_note


def _unreadable_payload():
    """A hitter every one of whose cells is below the evidence floor."""
    bundle = _card_bundle(batter_name="Rece Hinds")
    bundle["zone"]["111"] = {c: dict(bundle["zone"]["111"][c], read=False, swings=3)
                             for c in zones.CELLS}
    cells = zoneplot.batter_cells(bundle, 111)
    arrows = zoneplot.ordered_arrows(bundle, 222, "R")
    proj = {"K": 39.2, "BB": 7.5, "GB": 21.7, "AIR": 17.7,
            "HIT": 11.1, "HR": 1.7, "HBP": 1.0}
    return bundle, comment.build_payload(bundle, 111, 222, 1, proj,
                                         zoneplot.top_cells(cells), arrows)


def test_no_readable_cells_is_not_reported_as_no_weakness():
    """Absence of evidence is not evidence of absence.

    A hitter with 406 tracked pitches has every cell hatched on the card;
    saying he "has no clear hole in the zone" beside that empty grid
    asserts something nobody measured. Found on a real pushed card.
    """
    _, payload = _unreadable_payload()
    assert payload["batter"]["zone_cells"] == []
    batter_text, _ = comment.derive(payload)
    assert "too few tracked swings" in batter_text
    assert "no clear hole" not in batter_text


def test_a_readable_but_unremarkable_surface_still_says_no_hole():
    """The other branch must survive: a hitter WITH evidence and nothing
    unusual on it genuinely has no clear hole."""
    bundle = _card_bundle()
    flat = {c: dict(bundle["zone"]["111"][c], whiff=22.0, xba=0.330)
            for c in zones.CELLS}
    bundle["zone"]["111"] = flat
    cells = zoneplot.batter_cells(bundle, 111)
    payload = comment.build_payload(
        bundle, 111, 222, 1,
        {"K": 22.0, "BB": 9.0, "GB": 21.0, "AIR": 24.0, "HIT": 18.0,
         "HR": 3.0, "HBP": 1.0},
        zoneplot.top_cells(cells), zoneplot.ordered_arrows(bundle, 222, "R"))
    assert payload["batter"]["zone_cells"], "expected readable cells"
    batter_text, _ = comment.derive(payload)
    assert "no clear hot zone" in batter_text


def test_the_footnote_does_not_explain_shading_that_is_not_there():
    """An all-hatched box under a red-and-blue legend reads as a rendering
    fault rather than as an honest absence."""
    bundle, _ = _unreadable_payload()
    html = render.build_html(bundle, 111, 222, 1, "Bot 7th · trip 1", "",
                             commentary=("B.", "P.", "model"))
    assert "No cell has enough swings to shade" in html
    # ...and not the caption that describes a colour ramp.
    assert "Cell shade" not in html


def test_each_derived_read_spends_at_most_one_comma():
    """The card is glanced at beside the numbers it describes; a second
    comma is reliably a second clause the reader does not need."""
    for text in comment.derive(_payload()):
        assert text.count(",") <= comment.MAX_COMMAS, text


def test_no_location_phrase_spends_the_comma_on_itself():
    """A location carrying its own comma leaves none for the clause that
    needs it - "low, middle of the plate" was doing exactly that."""
    for cell in zones.CELLS:
        for stand in ("L", "R"):
            assert "," not in zones.cell_phrase(cell, stand), (cell, stand)
            assert "," not in zones.cell_short(cell, stand), (cell, stand)


def test_every_derived_branch_stays_within_the_comma_budget():
    """All four batter branches and all three pitcher branches, not just
    whichever the default fixture happens to hit."""
    payloads = [_payload(), _unreadable_payload()[1]]

    flat = _card_bundle()
    flat["zone"]["111"] = {c: dict(flat["zone"]["111"][c], whiff=22.0, xba=0.330)
                           for c in zones.CELLS}
    cells = zoneplot.batter_cells(flat, 111)
    payloads.append(comment.build_payload(
        flat, 111, 222, 1,
        {"K": 22.0, "BB": 9.0, "GB": 21.0, "AIR": 24.0, "HIT": 18.0,
         "HR": 3.0, "HBP": 1.0},
        zoneplot.top_cells(cells), zoneplot.ordered_arrows(flat, 222, "R")))

    # A pitcher with no arsenal on record, and one whose best whiff pitch
    # IS his most-thrown.
    bare = _card_bundle()
    bare["arrows"] = {}
    payloads.append(comment.build_payload(
        bare, 111, 222, 1,
        {"K": 22.0, "BB": 9.0, "GB": 21.0, "AIR": 24.0, "HIT": 18.0,
         "HR": 3.0, "HBP": 1.0},
        zoneplot.top_cells(zoneplot.batter_cells(bare, 111)), []))

    for payload in payloads:
        for text in comment.derive(payload):
            assert text.count(",") <= comment.MAX_COMMAS, text
            assert comment._one_sentence(text) == text, text


def test_a_rewrite_with_two_commas_falls_back(stub):
    _Stub.reply = ("Judge chases upstairs, misses often, and pays for it."
                   + PARA + "Gallen leads with the slider.")
    _, _, source = comment.generate(_payload(), url=stub, model="stub", timeout=10)
    assert source == "fallback:too_many_commas"


def test_a_two_comma_draft_is_retried_with_the_reason(stub):
    payload = _payload()
    batter_note, pitcher_note = comment.derive(payload)
    _Stub.replies = ["Judge chases upstairs, misses often, and pays for it."
                     + PARA + pitcher_note,
                     batter_note + PARA + pitcher_note]
    batter_text, _, source = comment.generate(payload, url=stub, model="stub",
                                              timeout=10)
    assert source == "model(retry)"
    assert batter_text == batter_note
    # The second request carries the bad draft and names what was wrong.
    retry = _Stub.seen[1]["messages"]
    assert retry[-2]["role"] == "assistant"
    assert "Note one has more than one comma" in retry[-1]["content"]


def test_a_second_bad_draft_still_falls_back(stub):
    _Stub.reply = ("Judge chases upstairs, misses often, and pays for it."
                   + PARA + "Gallen leads with the slider.")
    _, _, source = comment.generate(_payload(), url=stub, model="stub", timeout=10)
    assert source == "fallback:too_many_commas"
    assert len(_Stub.seen) == 2                     # one retry, no more


def test_a_rewrite_with_one_comma_is_accepted(stub):
    payload = _payload()
    batter_note, pitcher_note = comment.derive(payload)
    # Spend exactly one comma, so this is the budget being met rather
    # than avoided.
    pitcher_note = pitcher_note.replace(":", ",", 1)
    assert pitcher_note.count(",") == 1
    _Stub.reply = batter_note + PARA + pitcher_note
    _, _, source = comment.generate(payload, url=stub, model="stub", timeout=10)
    assert source == "model"


def test_the_prompt_states_the_comma_budget():
    assert "AT MOST ONE COMMA" in comment.SYSTEM_PROMPT


def test_a_rewrite_that_drops_a_league_figure_falls_back(stub):
    """The failure this guard exists for. Squeezed for brevity the model
    dropped a league figure and rewrote the remainder as a difference:
    "miss it 23.9% against a league 21.7%" came back as "miss it 23.9%
    more than the league average" - a 23.9-point gap claimed where the
    real gap is 2.2. Both surviving numbers were legitimate and the
    sentence was false."""
    payload = _payload()
    batter_note, pitcher_note = comment.derive(payload)
    # Keep the batter note intact so only the pitcher one is at fault.
    _Stub.reply = batter_note + PARA + "Batters miss it 23.9% more than league."
    _, _, source = comment.generate(payload, url=stub, model="stub", timeout=10)
    assert source.startswith("fallback:dropped_number")


def test_a_faithful_rewrite_keeping_every_number_is_accepted(stub):
    payload = _payload()
    batter_note, pitcher_note = comment.derive(payload)
    _Stub.reply = batter_note + PARA + pitcher_note
    _, _, source = comment.generate(payload, url=stub, model="stub", timeout=10)
    assert source == "model"


def test_reformatting_a_number_is_not_a_drop():
    """".418" for "0.418" is a legitimate reformat, not a lost figure."""
    assert comment._dropped_numbers("worth a 0.418 expected average",
                                    "worth a .418 expected average") == []


def test_dropped_numbers_names_what_went_missing():
    missing = comment._dropped_numbers(
        "miss it 23.9% against a league 21.7%", "miss it 23.9% more than league")
    assert missing == ["21.7"]


# ---------------------------------------------------------------------
# The 16:9 post card
# ---------------------------------------------------------------------


def test_wide_card_carries_both_stat_lines_beside_the_names():
    html = widecard.build_html(
        _card_bundle(), 111, 222, 2, "Bot 7th · trip 2", "",
        bat_today="1-for-2 · 2 RBI", pit_today="5.1 IP · 7 K")
    assert "Kyle Schwarber" in html and "John Schreiber" in html
    # season rates with the denominator behind them, and tonight's line
    assert "640 PA" in html and "229 BF" in html
    assert "1-for-2 · 2 RBI" in html and "5.1 IP · 7 K" in html
    assert "<svg" in html                       # the zone leads


def test_wide_card_is_authored_at_sixteen_by_nine():
    assert widecard.WIDTH / widecard.HEIGHT == 16 / 9
    html = widecard.build_html(_card_bundle(), 111, 222, 1, "s", "")
    assert "width: 1600px" in html and "height: 900px" in html


def test_wide_card_fits_the_screenshot_budget_at_full_size():
    """A fixed-height card still has to clear the ~14 MB bitmap cliff, or
    Chromium exits 0 having written nothing."""
    scale = render.screenshot_scale(widecard.WIDTH, widecard.HEIGHT)
    assert (widecard.WIDTH * scale) * (widecard.HEIGHT * scale) * 4 \
        <= render.MAX_SCREENSHOT_BYTES


def test_the_read_is_the_post_text_not_part_of_the_card(monkeypatch):
    """At a phone's 23% the read was 6.6px, so it left the image for the
    post's own text. The card must not reach for the commentary endpoint
    at all - a render is now nothing but numbers and markup."""
    def explode(*args, **kwargs):
        raise AssertionError("the Zone card asked for commentary")

    monkeypatch.setattr(comment, "generate", explode)
    html = widecard.build_html(_card_bundle(), 111, 222, 1, "s", "")
    assert ">derived<" not in html


def test_post_text_fits_a_post():
    assert widecard.post_text("  One   sentence.\n") == "One sentence."
    long = "word " * 80
    out = widecard.post_text(long)
    assert len(out) <= widecard.POST_MAX_CHARS and out.endswith("\u2026")


# ---------------------------------------------------------------------
# The template the design ships as
# ---------------------------------------------------------------------


def test_template_expands_a_repeat_once_per_item():
    from mlb_pipeline.livecards import zonetemplate
    markup = ('<ul><sc-for list="{{ rows }}" as="r"><li>{{ r.name }}</li>'
              '</sc-for></ul>')
    out = zonetemplate.expand(markup, {"rows": [{"name": "a"}, {"name": "b"}]})
    assert out == "<ul><li>a</li><li>b</li></ul>"


def test_template_repeat_over_nothing_leaves_nothing():
    """A pitcher with no arsenal on record must render a card, not a
    template artefact."""
    from mlb_pipeline.livecards import zonetemplate
    out = zonetemplate.expand(
        '<div><sc-for list="{{ rows }}" as="r"><b>{{ r.x }}</b></sc-for></div>',
        {"rows": []})
    assert out == "<div></div>"


def test_template_escapes_text_but_not_geometry():
    """Path data and colours are markup-safe by construction and must not
    have their quotes mangled; a player's name is not."""
    from mlb_pipeline.livecards import zonetemplate
    out = zonetemplate.expand(
        '<p>{{ name }}</p><path d="{{ d }}"/>',
        {"name": 'A & B "x"', "d": zonetemplate.raw("M 1 2 Q 3 4 5 6")})
    assert "A &amp; B" in out
    assert 'd="M 1 2 Q 3 4 5 6"' in out


def test_template_drops_an_unresolved_placeholder():
    """A literal "{{ leadPct }}" printed at 118px is a worse failure than
    a blank."""
    from mlb_pipeline.livecards import zonetemplate
    assert zonetemplate.expand("<i>{{ nope }}</i>", {}) == "<i></i>"


def test_the_shipped_template_is_the_one_being_rendered():
    """The artwork is the template, not a reimplementation - so the file
    has to exist and still carry its placeholders."""
    from mlb_pipeline.livecards import zonetemplate
    text = zonetemplate.TEMPLATE_PATH.read_text(encoding="utf-8")
    assert "%(fonts)s" in text
    # Twelve in the approved design; the two "tonight" lines and the
    # arsenal line are repeats over zero-or-one and one-to-three items,
    # the numbered pitch key is gone, and the balls became the name tags.
    # Plus the two zero-or-one season tiles beside the names and the
    # three trip boxes (2026-09-30).
    assert text.count("<sc-for") == 16
    assert "viewBox" in text and "sc-camel-view-box" not in text


def test_a_real_home_run_spike_still_leads():
    """A home-run rate moving 3.9 points off 6.4 is a bigger story than a
    strikeout rate moving 8 points off 30, and this is the case the
    absolute-deviation rule loses: it would lead with the 8-point
    strikeout move and bury a rate that has just gone half again."""
    proj = {"K": 22.2, "BB": 9.2, "GB": 15.6, "AIR": 20.7, "HIT": 20.8,
            "HR": 10.3, "HBP": 1.2}
    line = {"K": 30.2, "BB": 13.9, "GB": 17.1, "AIR": 17.1, "HIT": 13.9,
            "HR": 6.4, "HBP": 0.7}
    lead, minor, delta, colour = widecard._figures(proj, line)
    assert lead["key"] == "HR"
    assert len(minor) == 2
    assert delta.startswith("▲") and "3.9" in delta
    assert colour == "#b23a7a"


def test_a_falling_lead_figure_points_down():
    # HR collapsing 5.0 -> 0.5 is 4.5 sd of home-run movement and beats
    # a strikeout rate drifting 20 -> 25, which is under one. A figure
    # leads on the size of the move, not its direction.
    proj = {"K": 25.0, "BB": 9.0, "GB": 20.0, "AIR": 20.0, "HIT": 17.0,
            "HR": 0.5, "HBP": 1.0}
    line = {"K": 20.0, "BB": 10.0, "GB": 20.0, "AIR": 20.0, "HIT": 18.0,
            "HR": 5.0, "HBP": 1.0}
    lead, _minor, delta, _c = widecard._figures(proj, line)
    assert lead["key"] == "HR"
    assert delta.startswith("▼") and "4.5" in delta


def test_outcome_bar_is_the_same_three_parts_as_the_figures():
    """Strikeout / in play / on base - the whole plate appearance, in the
    terms the figures above it already use. "On base" is exactly the
    "reaches base" figure: home run and hit-by-pitch included."""
    proj = {"K": 22.2, "BB": 9.2, "GB": 15.6, "AIR": 20.7, "HIT": 20.8,
            "HR": 10.3, "HBP": 1.2}
    outcomes, legend = widecard._outcomes(proj)
    assert [o["inLabel"] for o in outcomes] == [
        "K 22.2%", "In play 36.3%", "On base 41.5%"]
    assert sum(float(o["pct"]) for o in outcomes) == pytest.approx(100.0, abs=0.2)
    assert legend == []
    lead, minor, _d, _c = widecard._figures(proj, proj)
    reach = [f for f in minor + [dict(label=lead["label"], pct="%.1f%%" % lead["pct"])]
             if f["label"] == "Reaches base"][0]
    assert reach["pct"] == "41.5%"


def test_a_very_low_strikeout_rate_moves_its_label_to_the_legend():
    proj = {"K": 8.0, "BB": 10.0, "GB": 30.0, "AIR": 25.0, "HIT": 22.0,
            "HR": 4.0, "HBP": 1.0}
    outcomes, legend = widecard._outcomes(proj)
    assert outcomes[0]["inLabel"] == ""
    assert [entry["legend"] for entry in legend] == ["K 8.0%"]


def test_ball_markers_do_not_stack():
    """Several pitches genuinely arrive within inches of each other; the
    trail keeps the true endpoint and only the marker moves."""
    bundle = _bundle_with_zone()
    # Two pitches to the same spot.
    bundle["arrows"]["222_R"][1] = dict(bundle["arrows"]["222_R"][0],
                                        type="ST", name="Sweeper", group="BRK")
    arrows = zoneplot.ordered_arrows(bundle, 222, "R")
    cells = widecard._cells(zoneplot.batter_cells(bundle, 111))
    trails = widecard._trails(arrows, "R", cells)
    assert len(trails) == 2
    a, b = trails
    gap = ((a["bx"] - b["bx"]) ** 2 + (a["by"] - b["by"]) ** 2) ** 0.5
    assert gap > 20, gap


# ---- which figure gets the 118px hero -----------------------------------
# Ranked on the geometric mean of the raw gap and its standardised size,
# because every simpler rule fails somewhere: see widecard.deviation_scale
# for the measured comparison across 1,347 real card-trips.

def test_the_hero_is_not_a_trivial_move():
    """The card that prompted this: Basallo's home-run chance fell 1.0
    point and led at 118px while a 3.9-point drop in reaching base sat
    small beside it. Standardising alone does not fix it - HR scores 1.01
    against on-base's 1.00, a lead decided in the third decimal."""
    proj = {"K": 28.9, "BB": 5.2, "GB": 24.8, "AIR": 21.3, "HIT": 15.2,
            "HR": 3.6, "HBP": 1.0}
    # His season line, with the four reach classes summing to the 28.9%
    # the card printed beside the projected 25.0%.
    line = {"K": 26.3, "BB": 7.4, "GB": 23.0, "AIR": 21.8, "HIT": 15.9,
            "HR": 4.6, "HBP": 1.0}
    lead, _minor, delta, _colour = widecard._figures(proj, line)
    assert lead["key"] == "OB"
    assert "3.9" in delta and delta.startswith("▼")


def test_the_hero_prefers_the_bigger_gap_when_two_are_equally_unusual():
    """Two figures a hair apart in standardised terms must not be split
    on rounding - the bigger raw move wins, which is what a reader is
    being shown."""
    # HR 1.0pp on a 1.0 spread, on-base 3.9pp on a 3.9 spread: both
    # exactly one standard move.
    proj = {"K": 20.0, "BB": 8.0, "GB": 22.0, "AIR": 22.0, "HIT": 15.0,
            "HR": 3.0, "HBP": 1.0}
    line = {"K": 20.0, "BB": 9.0, "GB": 22.0, "AIR": 22.0, "HIT": 17.9,
            "HR": 4.0, "HBP": 1.0}
    scale = {"HR": 1.0, "K": 5.7, "OB": 3.9}
    lead, _m, _d, _c = widecard._figures(proj, line, scale)
    assert lead["key"] == "OB"


def test_the_spread_is_measured_from_the_bundle():
    """The scale is the bundle's own spread, so it tracks the projection
    rather than a constant that goes stale."""
    bundle = _card_bundle()
    # One card is far too thin to estimate from, so the fallback stands
    # in rather than a near-zero denominator picking the lead at random.
    scale = widecard.deviation_scale(bundle)
    assert scale == widecard.FALLBACK_DEVIATION_SD

    line = bundle["batters"]["111"]["line"]
    cards, batters = {}, {"111": bundle["batters"]["111"]}
    for i in range(widecard.MIN_ROWS_TO_MEASURE_SD):
        # Home-run rate spread wide, strikeout rate pinned: a measured
        # scale must see the difference a constant cannot.
        row = [line["K"], 9.0, 20.0, 24.0, 17.0, float(i), 1.0]
        cards["111_%d" % i] = {"t": {"1": row, "2": row, "3": row},
                               "h2h": 0, "ok": True}
    measured = widecard.deviation_scale(
        {"cards": cards, "batters": batters})
    assert measured["HR"] > 5 * widecard.FALLBACK_DEVIATION_SD["HR"]
    assert measured["K"] == widecard.FALLBACK_DEVIATION_SD["K"]   # no spread


def test_the_scale_is_computed_once_per_bundle():
    """Seventy renders a night must not each walk every card."""
    bundle = _card_bundle()
    widecard.deviation_scale(bundle)
    assert "_deviation_sd" in bundle
    bundle["_deviation_sd"] = {"HR": 99.0, "K": 99.0, "OB": 99.0}
    assert widecard.deviation_scale(bundle)["HR"] == 99.0


def test_every_hero_headline_is_english():
    """The hero's headline is its own phrasing, not the tile label with
    "chance tonight" bolted on - that produced "reaches base chance
    tonight", which on-base now leads often enough to matter."""
    proj = {"K": 25.0, "BB": 8.0, "GB": 22.0, "AIR": 22.0, "HIT": 16.0,
            "HR": 4.0, "HBP": 1.0}
    line = {"K": 25.0, "BB": 8.0, "GB": 22.0, "AIR": 22.0, "HIT": 16.0,
            "HR": 4.0, "HBP": 1.0}
    # Force each figure to lead in turn by moving only that one.
    wanted = {"HR": "home run chance tonight",
              "K": "strikeout chance tonight",
              "OB": "reaches base tonight"}
    for key, moved in (("HR", {"HR": 9.0}), ("K", {"K": 40.0}),
                       ("OB", {"HIT": 30.0})):
        lead, _m, _d, _c = widecard._figures({**proj, **moved}, line)
        assert lead["key"] == key
        assert lead["headline"] == wanted[key]
        assert "base chance" not in lead["headline"]


# ---- the 2026-09-22 design review: things that made the card wrong ------

def test_red_is_where_he_is_hot():
    """Every broadcast hot/cold chart paints the hitter's strength red, so
    a cell where he misses LESS than the league is red and one where he
    misses more is blue. Drawn the other way round, a fan read his
    weakness as his strength."""
    misses_less, misses_more = widecard._ramp(-10.0), widecard._ramp(10.0)
    assert misses_less.startswith("rgba(192,68,42")      # red
    assert misses_more.startswith("rgba(47,111,179")     # blue
    # The tall card's surface must agree, or the fallback card contradicts
    # the one that goes out.
    assert zoneplot._shade(-10.0).startswith("rgba(192,68,42")
    assert zoneplot._shade(10.0).startswith("rgba(47,111,179")
    # And an average cell is still the paper, not a tint.
    assert widecard._ramp(0.0).endswith(",0.000)")


def test_the_legend_and_title_say_what_the_colours_mean():
    html = widecard.build_html(_card_bundle(), 111, 222, 1, "s", "")
    # Red at the "misses less" end of the key.
    assert "linear-gradient(90deg, #c0442a, #fffffe 50%, #2f6fb3)" in html
    # The unit, so "28" cannot be read as a .280 average.
    # The title carries the unit; "damage" said nothing about what the dot
    # meant, so the key says it in words.
    assert "His whiff % by zone · shaded vs league" in html
    assert "misses less than league" in html and "hits it hard" in html


def _thin(bundle, pa):
    bundle["batters"]["111"]["pa"] = pa
    bundle.pop("_deviation_sd", None)
    return bundle


def test_a_thin_hitter_is_compared_with_the_league_not_his_noise():
    """19 PA made a "47.4% season strikeout rate" out of 9 strikeouts, and
    the card led with a 24-point drop against it."""
    bundle = _thin(_card_bundle(), 19)
    html = widecard.build_html(bundle, 111, 222, 1, "s", "")
    assert "vs league" in html and "vs season" not in html
    assert ">league " in html and ">season " not in html


def test_an_established_hitter_is_still_compared_with_his_season():
    bundle = _thin(_card_bundle(), widecard.MIN_PA_FOR_SEASON_BASE)
    html = widecard.build_html(bundle, 111, 222, 1, "s", "")
    assert "vs season" in html and ">season " in html


def test_thin_hitters_do_not_widen_the_spread():
    """Their season-based deviations are noise; left in, one 19-PA hitter
    inflates the strikeout spread for everybody else in the game."""
    bundle = _card_bundle()
    line = bundle["batters"]["111"]["line"]
    cards, batters = {}, {}
    for i in range(widecard.MIN_ROWS_TO_MEASURE_SD):
        bid = str(1000 + i)
        batters[bid] = dict(bundle["batters"]["111"], pa=19)
        row = [line["K"] + 40.0, 9.0, 20.0, 24.0, 17.0, 3.0, 1.0]
        cards["%s_222" % bid] = {"t": {"1": row, "2": row, "3": row}}
    scale = widecard.deviation_scale({"cards": cards, "batters": batters})
    assert scale == widecard.FALLBACK_DEVIATION_SD


@pytest.mark.parametrize("label,pct,fits", [
    # "Ground out 19.4" printed "round out 19." on 2026-09-22: a share
    # threshold is not a width test. At 26px each glyph is 16.6px.
    ("K 8.0%", 8.0, False),
    ("K 12.5%", 12.5, False),           # needs 133px, gets 115
    ("K 15.0%", 15.0, True),
    ("In play 36.3%", 36.3, True),
    ("On base 22.0%", 22.0, False),
    ("On base 26.0%", 26.0, True),
])
def test_a_strip_label_goes_inside_only_when_it_fits(label, pct, fits):
    assert widecard._label_fits(label, pct, 3) is fits


def test_every_pitch_is_named_in_words():
    """FF, SI and ST had to be asked about: a code is a data-entry key, not
    a language. Each marker is a tag with the pitch's broadcast name, the
    line under the pitcher uses the same words, and only those are drawn."""
    bundle = _card_bundle()
    template = bundle["arrows"]["222_R"][0]
    codes = ["FF", "ST", "SI", "CU", "CH"]
    bundle["arrows"]["222_R"] = [
        dict(template, type=code, name="Pitch %s" % code, mix=mix)
        for code, mix in zip(codes, [30.0, 25.0, 20.0, 15.0, 8.0])]
    html = widecard.build_html(bundle, 111, 222, 1, "s", "")
    tags = re.findall(r'border-radius: 999px; padding: 4px 9px 5px;[^>]*>([^<]+)</div>', html)
    key = re.findall(r'color: #ffffff;">([^<]+)</span><span>', html)
    # Every pitch at 10% or more, up to five - the 8% changeup is not drawn.
    assert tags == key == ["4-Seam", "Sweeper", "Sinker", "Curve"]
    assert " mph" not in html.split("TONIGHT")[0].split("throws")[-1]   # no room past three
    for code in codes:
        assert ">%s<" % code not in html


def test_an_unlisted_pitch_falls_back_to_its_statcast_name():
    assert widecard.pitch_name({"type": "ZZ", "name": "Gyroball"}) == "Gyroball"
    assert widecard.pitch_name({"type": "ST"}) == "Sweeper"


def test_pitch_tags_stay_off_each_other_and_the_numbers():
    """Three pitches thrown to one spot: the tags spread apart and clear of
    every cell value; the trails still end at the true point."""
    bundle = _card_bundle()
    template = bundle["arrows"]["222_R"][0]
    bundle["arrows"]["222_R"] = [
        dict(template, type=code, mix=30.0 - i * 5) for i, code in enumerate(("FF", "CH", "KC"))]
    cells = widecard._cells(zoneplot.batter_cells(bundle, 111))
    arrows = zoneplot.ordered_arrows(bundle, 222, "R")
    tags = widecard._trails(arrows, "R", cells)
    hw = [(len(t["label"]) * widecard.TAG_CHAR_PX + widecard.TAG_PAD_PX) / 2 for t in tags]
    for i in range(len(tags)):
        for j in range(i + 1, len(tags)):
            apart_x = abs(tags[i]["bx"] - tags[j]["bx"]) >= hw[i] + hw[j]
            apart_y = abs(tags[i]["by"] - tags[j]["by"]) >= 2 * widecard.TAG_HALF_HEIGHT
            assert apart_x or apart_y



def test_long_names_are_fitted_not_clipped():
    """Christian Encarnacion-Strand ran off the canvas at 68px. The fit
    runs in the page, where the real glyph widths are, so this pins that
    both names are marked for it and the script is there."""
    html = widecard.build_html(
        _card_bundle(batter_name="Christian Encarnacion-Strand"),
        111, 222, 1, "s", "")
    assert html.count("data-fit") >= 3            # two names + the script
    assert "createRange" in html


def test_legend_entries_wrap_whole_not_mid_label():
    """Measured widths send more labels to the legend - six on a card
    where only the strikeout fits - and squeezed into one row each entry
    broke into "Air out" over "18.2". Entries stay whole; the row wraps."""
    html = widecard.build_html(_card_bundle(), 111, 222, 1, "s", "")
    assert "flex-wrap: wrap; gap: 6px 24px" in html
    assert "gap: 8px; white-space: nowrap;" in html



# ---- the 2026-09-22 review, items 5-9: what makes it spread ------------

def test_each_name_carries_its_club():
    """A fan scrolling past could not tell which man was theirs."""
    bundle = _card_bundle()
    bundle["batters"]["111"]["team"] = 110
    bundle["pitchers"]["222"]["team"] = 141
    html = widecard.build_html(bundle, 111, 222, 1, "s", "")
    assert "#df4601" in html and ">BAL</div>" in html
    assert "#134a8e" in html and ">TOR</div>" in html


@pytest.mark.parametrize("colour,ink", [
    ("#fdb827", "#16212b"),   # Pittsburgh gold: white on it is 1.7:1
    ("#df4601", "#ffffff"),   # Baltimore orange
    ("#134a8e", "#ffffff"),   # Toronto blue
    ("#00a3e0", "#16212b"),   # Miami blue is light enough to need ink
])
def test_a_club_chip_picks_the_ink_that_reads(colour, ink):
    assert widecard._ink_on(colour) == ink


def test_an_unknown_club_still_renders():
    chip = widecard._team(None)
    assert chip["abbr"] == "" and str(chip["bg"]).startswith("#")


def test_the_empty_tonight_lines_are_dropped():
    """"First plate appearance tonight" said nothing on every first trip,
    in the card's prime space."""
    html = widecard.build_html(_card_bundle(), 111, 222, 1, "s", "",
                               bat_today=render.NO_PA_YET,
                               pit_today=render.NO_BF_YET)
    assert "TONIGHT" not in html
    html = widecard.build_html(_card_bundle(), 111, 222, 1, "s", "",
                               bat_today="1-for-2", pit_today=render.NO_BF_YET)
    assert html.count("TONIGHT") == 1 and "1-for-2" in html


def test_the_brand_is_the_handle_when_one_is_set(monkeypatch):
    from mlb_pipeline import config
    monkeypatch.setattr(config, "CARDS_HANDLE", "@example")
    assert ">@example</div>" in widecard.build_html(_card_bundle(), 111, 222, 1, "s", "")
    monkeypatch.setattr(config, "CARDS_HANDLE", "")
    assert ">Matchup Scorecard</div>" in widecard.build_html(
        _card_bundle(), 111, 222, 1, "s", "")


def test_the_status_bar_carries_the_game_not_the_trip():
    html = widecard.build_html(_card_bundle(), 111, 222, 1, "Bottom 1st", "",
                               situation="TOR 2 – BAL 1 · 1 out · runner on 2nd")
    assert "TOR 2 – BAL 1 · 1 out · runner on 2nd" in html
    assert "through the order" not in html


@pytest.mark.parametrize("stand,left,right", [("R", "inside", "away"),
                                               ("L", "away", "inside")])
def test_inside_and_away_follow_the_batter(stand, left, right):
    """Catcher's view: a right-hander stands screen left, so inside is left
    for him and right for a left-hander. Hard-coded from the mock, every
    lefty's card contradicted its own read - "whiffs up and away" beside
    a 28 drawn under the word "inside"."""
    bundle = _card_bundle()
    bundle["batters"]["111"]["stand"] = stand
    html = widecard.build_html(bundle, 111, 222, 1, "s", "")
    found = re.findall(r'letter-spacing: \.06em;[^"]*">(inside|away)</div>', html)
    assert found == [left, right]


# ---- the batter's shadow --------------------------------------------------

def test_the_batter_stands_on_his_own_side():
    """Catcher's view: a right-hander screen left, a left-hander mirrored
    to screen right - the same rule the inside/away labels follow."""
    assert "scale(-1 1)" not in widecard._batter_shadow("R")
    assert "translate(%d 0) scale(-1 1)" % widecard.ZONE_W in widecard._batter_shadow("L")


def test_the_batter_never_covers_the_zone():
    """He may shade his own side band and the bands above and below it,
    never the 3x3 the card is about - checked along the whole outline,
    not just its vertices."""
    from mlb_pipeline.livecards.batter_silhouette import OUTLINE
    s, ox, oy = widecard._batter_placement()
    left, right = widecard.sx(-1.0), widecard.sx(1.0)
    top, bottom = widecard.sy(1.0), widecard.sy(0.0)
    inside = [(x, y) for x, y in widecard._dense(OUTLINE)
              if left < x * s + ox < right and top < y * s + oy < bottom]
    assert inside == []


def test_the_batter_is_aligned_with_the_zone():
    """The rulebook zone on the man himself: the middle of his torso on the
    zone's top edge, the hollow of his knee on its bottom edge. Sizing him
    to fit the frame instead put the zone from his belt to above his head."""
    from mlb_pipeline.livecards.batter_silhouette import KNEE_HOLLOW_Y, MID_TORSO_Y
    s, _ox, oy = widecard._batter_placement()
    assert MID_TORSO_Y * s + oy == pytest.approx(widecard.sy(1.0))
    assert KNEE_HOLLOW_Y * s + oy == pytest.approx(widecard.sy(0.0))


def test_the_batter_stands_on_the_canvas():
    """Aligned, his far side may crop off the edge of the frame; his feet
    and his head must not."""
    from mlb_pipeline.livecards.batter_silhouette import BBOX
    s, _ox, oy = widecard._batter_placement()
    assert BBOX[3] * s + oy <= widecard.ZONE_H          # cleats on the canvas
    assert 150 * s + oy >= 0                            # top of the helmet too


def test_the_outline_is_one_closed_figure():
    from mlb_pipeline.livecards.batter_silhouette import BBOX, OUTLINE
    assert len(OUTLINE) > 100
    assert all(BBOX[0] <= x <= BBOX[2] and BBOX[1] <= y <= BBOX[3] for x, y in OUTLINE)


def test_the_shadow_is_one_flattened_layer():
    """Group opacity on a single path: nothing inside it can stack darker."""
    svg = widecard._batter_shadow("R")
    assert svg.startswith('<g opacity="%.2f"' % widecard.BATTER_OPACITY)
    assert svg.count("opacity") == 1 and svg.count("<path") == 1


def _dodgers_payload(batter_team=119, pitcher_team=135):
    bundle = _card_bundle(batter_name="Freddie Freeman")
    bundle["batters"]["111"]["team"] = batter_team
    bundle["pitchers"]["222"]["team"] = pitcher_team
    cells = zoneplot.batter_cells(bundle, 111)
    arrows = zoneplot.ordered_arrows(bundle, 222, "R")
    proj = {"K": 13.5, "BB": 14.1, "GB": 23.4, "AIR": 26.6,
            "HIT": 18.7, "HR": 2.4, "HBP": 1.0}
    return comment.build_payload(bundle, 111, 222, 2,
                                 proj, zoneplot.top_cells(cells), arrows)


def test_a_dodgers_card_gets_the_dodgers_voice_and_nothing_else_changes():
    """The voice is appended to the rules, never in place of any, and only
    a card with a Dodger on it gets it."""
    payload = _dodgers_payload()
    assert payload["audience"] == 119
    assert payload["batter"]["name"] == "Freddie"
    prompt = comment.system_prompt(119)
    assert prompt.startswith(comment.SYSTEM_PROMPT)
    assert "Never 'we'" in prompt
    assert comment.system_prompt(None) == comment.SYSTEM_PROMPT
    other = _dodgers_payload(batter_team=147, pitcher_team=135)
    assert other["audience"] is None
    assert other["batter"]["name"] == "Freddie Freeman"


def test_the_opponent_keeps_his_full_name_on_a_dodgers_card():
    payload = _dodgers_payload(batter_team=135, pitcher_team=119)
    assert payload["audience"] == 119
    assert payload["batter"]["name"] == "Freddie Freeman"   # he is not a Dodger here


def test_the_club_id_never_licenses_a_number():
    """generate() drops the audience before the guard walks the payload,
    so "119" in a read is still an invented figure."""
    payload = _dodgers_payload()
    b, p, source = comment.generate(payload, url="")
    assert source == "fallback:disabled"
    assert b.startswith("Freddie ")
    stripped = dict(payload)
    stripped.pop("audience")
    assert 119.0 not in comment._allowed_numbers(stripped)

def test_a_running_process_keeps_the_template_it_started_with(tmp_path, monkeypatch):
    """A deploy mid-game must not swap the markup under running code: that
    blanked every pitch tag on four live cards on 2026-09-22."""
    from mlb_pipeline.livecards import zonetemplate
    first = tmp_path / "t1.html"
    first.write_text("<p>{{ a }}</p>", encoding="utf-8")
    monkeypatch.setattr(zonetemplate, "TEMPLATE_PATH", first)
    monkeypatch.setattr(zonetemplate, "_TEMPLATE", None)
    assert zonetemplate.render({"a": "one"}, "") == "<p>one</p>"
    first.write_text("<p>{{ b }}</p>", encoding="utf-8")      # the deploy
    assert zonetemplate.render({"a": "one"}, "") == "<p>one</p>"


def test_a_jr_or_an_initial_does_not_end_the_sentence():
    # 2026-09-30: every draft for a Jr. was refused as two sentences.
    text = ("George Lombard Jr. misses 27.7% of his swings up over the middle "
            "against a league 18.9%.")
    assert comment._one_sentence(text) == text
    text = "J.P. Crawford hits .360 low and away."
    assert comment._one_sentence(text) == text
    # A real second sentence carrying a figure is still refused.
    assert comment._one_sentence("Soto Jr. waits. He hits .400 inside.") is None


def test_the_season_tile_sits_beside_a_name_only_when_the_bundle_has_one():
    bundle = _card_bundle()
    html = widecard.build_html(bundle, 111, 222, 1, "s", "")
    assert "2026 SEASON" not in html
    bundle["batters"]["111"]["std"] = dict(v1=".237", l1="AVG", v2="7", l2="HR",
                                           v3="22", l3="RBI", v4=".699", l4="OPS")
    html = widecard.build_html(bundle, 111, 222, 1, "s", "")
    assert html.count("2026 SEASON") == 1 and ".699" in html and "OPS" in html


def test_thin_reason_names_what_is_missing(monkeypatch):
    bundle = _card_bundle()
    b, p = bundle["batters"]["111"], bundle["pitchers"]["222"]
    monkeypatch.setattr(zoneplot, "batter_cells",
                        lambda *a: [dict(read=True)] * widecard.MIN_READ_CELLS_TO_POST)
    monkeypatch.setattr(zoneplot, "ordered_arrows", lambda *a: [{}])
    b["pa"], p["bf"] = 400, 400
    assert widecard.thin_reason(bundle, 111, 222) is None
    b["pa"] = 60
    assert "60 PA" in widecard.thin_reason(bundle, 111, 222)
    b["pa"] = 400
    monkeypatch.setattr(zoneplot, "batter_cells", lambda *a: [dict(read=False)] * 13)
    assert "0 readable" in widecard.thin_reason(bundle, 111, 222)
    monkeypatch.setattr(zoneplot, "batter_cells",
                        lambda *a: [dict(read=True)] * widecard.MIN_READ_CELLS_TO_POST)
    p["bf"] = 4
    assert "4 BF" in widecard.thin_reason(bundle, 111, 222)
    p["bf"] = 400
    monkeypatch.setattr(zoneplot, "ordered_arrows", lambda *a: [])
    assert "no pitches" in widecard.thin_reason(bundle, 111, 222)


def test_trip_boxes_mark_now_and_show_what_already_happened():
    card = {"t": {"1": [26.0, 0, 0, 0, 0, 0, 0], "2": [24.0, 0, 0, 0, 0, 0, 0],
                  "3": [22.0, 0, 0, 0, 0, 0, 0]}}
    first = widecard._trips(card, 1, [])
    assert [b["mark"] for b in first] == ["NOW", "", ""]
    assert [b["k"] for b in first] == ["26.0% K", "24.0% K", "22.0% K"]
    third = widecard._trips(card, 3, ["K", "1B"])
    assert [b["mark"] for b in third] == ["K", "1B", "NOW"]
    assert third[2]["label"] == "3RD+"


def test_trip_line_says_what_to_expect_and_nothing_else():
    card = {"t": {"1": [14.0, 0, 0, 0, 0, 0, 0], "2": [12.7, 0, 0, 0, 0, 0, 0],
                  "3": [13.5, 0, 0, 0, 0, 0, 0]}}
    assert widecard.trip_line("Max Fried", 1, card) is None
    assert (widecard.trip_line("Max Fried", 2, card)
            == "2nd time facing Fried · strikeout chance 14.0% → 12.7%")
    # Under a point of movement is not a story; a 4th look reads trip 3.
    assert widecard.trip_line("Lance McCullers Jr.", 4, card) == "4th time facing McCullers"


def test_the_trip_line_gives_way_before_the_read_is_cut():
    read = "x" * 200
    text = widecard.tweet_text(read, "Top 4th · BOS 0 – NYY 0 · 2 outs", "2nd time facing Fried · " + "y" * 60)
    assert read in text and "Fried" not in text


def test_trip_title_names_the_pitcher():
    html = widecard.build_html(_card_bundle(), 111, 222, 2, "s", "", meetings=["K"])
    assert "2ND TIME FACING" in html and ">NOW<" in html


def test_the_trip_line_rides_under_the_situation():
    line = "2nd time facing Gray tonight · earlier: strikeout"
    text = widecard.tweet_text("A read.", "Top 3rd · 1 out", line)
    assert text == "A read.\n\nTop 3rd · 1 out\n" + line


def _expect_payload(pitches):
    return {"batter": {"name": "Caleb Durbin", "season_strikeout_pct": 13.4,
                       "zone_cells": []},
            "pitcher": {"name": "Max Fried", "pitches": pitches}}


def _pitch(name, share, where, whiff=None, lg_whiff=None, xba=None, lg_xba=None):
    there = None if whiff is None else {
        "his_whiff_pct_per_swing": whiff, "league_whiff_pct_per_swing": lg_whiff,
        "his_xba_on_contact": xba, "league_xba_on_contact": lg_xba}
    return {"pitch": name, "share_of_his_pitches_pct": share, "velocity_mph": 92.0,
            "location": where, "batter_there": there}


def test_the_read_names_where_he_attacks_and_what_the_hitter_wants():
    batter, pitcher = comment.derive(_expect_payload([
        _pitch("Cutter", 28.0, "low and away", 30.4, 17.1, 0.250, 0.300),
        _pitch("4-Seam", 18.0, "up over the middle", 15.0, 18.0, 0.391, 0.310),
        _pitch("Curveball", 16.0, "below the zone", 40.0, 38.0, 0.200, 0.210),
    ]))
    assert pitcher == ("Expect Fried to work the cutter low and away: "
                       "Durbin whiffs 30.4% there (league 17.1%).")
    assert batter == ("Durbin is looking for the 4-seam up over the middle: "
                      ".391 xBA there (league .310).")
    for text in (batter, pitcher):
        assert text.count(",") <= comment.MAX_COMMAS
        assert comment._one_sentence(text) == text


def test_a_pitch_he_rarely_throws_is_not_the_plan():
    _, pitcher = comment.derive(_expect_payload([
        _pitch("Sinker", 60.0, "low and inside", 10.0, 11.0, 0.300, 0.300),
        _pitch("Splitter", 5.0, "below the zone", 60.0, 30.0, 0.100, 0.200),
    ]))
    assert "lean on the sinker" in pitcher and "splitter" not in pitcher


def test_a_late_reliever_card_has_no_trip_boxes():
    html = widecard.build_html(_card_bundle(), 111, 222, 1, "s", "", meetings=[],
                               show_trips=False)
    assert "TIME FACING" not in html and ">NOW<" not in html


def test_a_pitch_starts_from_its_own_release_point_when_known():
    # Sonny Gray releases at x0 -0.55, not the league right-hander's -1.71.
    own = zoneplot.release_point("R", (-0.55, 5.50))
    assert own == pytest.approx((-0.55 / zoneplot.FT_PER_X,
                                 (5.50 - zoneplot.ZONE_BOT_FT) / zoneplot.FT_PER_Z))
    league = zoneplot.release_point("R")
    assert zoneplot.release_point("R", (None, None)) == league
    assert own != league
    # And the drawn path's start moves with it.
    a = zoneplot.trajectory((0.2, 0.5), (0.1, 0.2), "R")
    b = zoneplot.trajectory((0.2, 0.5), (0.1, 0.2), "R", (-0.55, 5.50))
    assert a[0] != b[0] and a[2] == b[2]          # same landing spot, new start


def test_each_pitch_line_carries_its_speed_for_the_video():
    html = widecard.build_html(_card_bundle(), 111, 222, 1, "s", "")
    assert re.search(r'data-ball data-velo="\d+\.\d"', html)


# --- relabelled statistics (2026-10-01) ------------------------------------
# Notes built from the test payload's own figures (.450, 55.0, 95.0), so the
# numeric guards pass and only the label guard under test can refuse.

def _guarded(batter_reply, pitcher_reply, batter_note, pitcher_note):
    return comment._check(batter_reply + PARA + pitcher_reply, _payload(),
                          (batter_note, pitcher_note))


def test_a_whiff_rate_restated_as_of_the_time_is_refused():
    note = "Expect Schreiber to work the 4-seam up: Schwarber whiffs 55.0% there."
    reads, reason, correction = _guarded(
        "Schwarber is looking for the ball middle-middle with a .450 xBA.",
        "Expect Schreiber to work the 4-seam up where Schwarber whiffs 55.0% of the time.",
        "Schwarber is looking for the ball middle-middle: .450 xBA there.", note)
    assert reads is None and reason == "fallback:relabelled_whiff"
    assert "per swing" in correction


def test_a_share_of_pitches_may_say_of_the_time():
    reads, reason, _ = _guarded(
        "Schwarber is looking for the ball middle-middle with a .450 xBA.",
        "Expect Schreiber to throw the 4-seam up 55.0% of the time at 95.0 mph.",
        "Schwarber is looking for the ball middle-middle: .450 xBA there.",
        "Expect Schreiber to lean on the 4-seam up: 55.0% of his pitches at 95.0 mph.")
    assert reads is not None, reason


def test_an_xba_restated_as_what_he_has_hit_is_refused():
    reads, reason, _ = _guarded(
        "Schwarber is looking for the ball middle-middle where he's hit .450.",
        "Expect Schreiber to throw the 4-seam up 55.0% of the time at 95.0 mph.",
        "Schwarber is looking for the ball middle-middle: .450 xBA there.",
        "Expect Schreiber to lean on the 4-seam up: 55.0% of his pitches at 95.0 mph.")
    assert reads is None and reason == "fallback:relabelled_xba"


def test_expected_batting_average_spelled_out_passes():
    reads, reason, _ = _guarded(
        "Schwarber is looking for the ball middle-middle with a .450 expected batting average.",
        "Expect Schreiber to throw the 4-seam up 55.0% of the time at 95.0 mph.",
        "Schwarber is looking for the ball middle-middle: .450 xBA there.",
        "Expect Schreiber to lean on the 4-seam up: 55.0% of his pitches at 95.0 mph.")
    assert reads is not None, reason


def test_the_prompt_no_longer_forbids_the_expectation_it_asks_for():
    """'no predictions' made the model drop 'Expect ...' in 14 of 20 real
    matchups; the rule is narrowed to forecasting the RESULT."""
    prompt = comment.system_prompt(119)
    assert "no predictions" not in prompt
    assert "forecast of the result" in prompt


def test_a_rewrite_too_long_for_the_post_is_refused():
    """Over MAX_READ_CHARS, tweet_text cuts the read mid-sentence and the
    league figure goes with it (2026-10-01)."""
    padding = " and that is worth knowing as the plate appearance begins" * 3
    reads, reason, correction = _guarded(
        "Schwarber is looking for the ball middle-middle with a .450 xBA" + padding + ".",
        "Expect Schreiber to throw the 4-seam up 55.0% of the time at 95.0 mph.",
        "Schwarber is looking for the ball middle-middle: .450 xBA there.",
        "Expect Schreiber to lean on the 4-seam up: 55.0% of his pitches at 95.0 mph.")
    assert reads is None and reason == "fallback:too_long_for_post"
    assert "Cut words, not figures" in correction


def test_a_rewrite_as_long_as_its_derived_note_is_never_refused_for_length():
    """The cap is never tighter than the fallback - the model cannot be
    held to a length the derived text itself does not meet."""
    long_note = ("Schwarber is looking for the ball middle-middle: .450 xBA there"
                 + " in this spot" * 20 + ".")
    reads, reason, _ = _guarded(
        long_note.replace(": .450 xBA there", " with a .450 xBA there"),
        "Expect Schreiber to throw the 4-seam up 55.0% of the time at 95.0 mph.",
        long_note,
        "Expect Schreiber to lean on the 4-seam up: 55.0% of his pitches at 95.0 mph.")
    assert reason != "fallback:too_long_for_post"


# --- the same plan, said differently (2026-10-01) ---------------------------

def test_the_derived_pitcher_read_opens_differently_from_recent_posts():
    payload = _payload()
    said = []
    for _ in range(4):
        read = comment.derive(payload, [comment._opening(r) for r in said[-2:]])[1]
        said.append(read)
    openings = [comment._opening(r) for r in said]
    # never the same opening twice running, and never one of the last two
    assert len(set(openings[:3])) == 3
    assert openings[3] == openings[0]
    for r in said:
        assert "expect" in r.lower()                # the guard's word survives
        assert "55.0%" in r and "95.0 mph" in r     # and so do the figures
        assert "again" not in r.lower()


def test_the_model_is_told_the_opening_to_keep():
    user = {}

    class Capture(Exception):
        pass

    import urllib.request as ur
    real = ur.urlopen

    def fake(request, timeout=None):
        user["body"] = request.data.decode()
        raise Capture()
    ur.urlopen = fake
    try:
        comment._request(_payload(), "http://x", "m", 5,
                         derived=("Note A.", "The 4-seam up is what to expect from Schreiber."))
    except Capture:
        pass
    finally:
        ur.urlopen = real
    assert 'Begin your note two with these exact words: \\"The 4-seam up\\"' in user["body"]


def test_a_draft_that_swaps_the_opening_back_is_refused():
    reads, reason, correction = comment._check(
        "Schwarber is looking for the ball middle-middle with a .450 xBA."
        + PARA + "Expect Schreiber to lean on the 4-seam up at 95.0 mph with 55.0% of his pitches.",
        _payload(),
        ("Schwarber is looking for the ball middle-middle: .450 xBA there.",
         "The 4-seam up is what to expect from Schreiber: 55.0% of his pitches at 95.0 mph."))
    assert reads is None and reason == "fallback:changed_opening"
    assert '"The 4-seam up"' in correction


def test_a_draft_keeping_the_opening_passes():
    reads, reason, _ = comment._check(
        "Schwarber is looking for the ball middle-middle with a .450 xBA."
        + PARA + "The 4-seam up is what to expect from Schreiber with 55.0% of his pitches at 95.0 mph.",
        _payload(),
        ("Schwarber is looking for the ball middle-middle: .450 xBA there.",
         "The 4-seam up is what to expect from Schreiber: 55.0% of his pitches at 95.0 mph."))
    assert reads is not None, reason


# --- THE LOOK (2026-10-01) ----------------------------------------------------

def test_the_look_is_two_fixed_lines_under_a_heading():
    hitter, pitcher, source = comment.look(_payload())
    assert source == "look"
    assert pitcher.startswith("Schreiber: 4-seam ")
    assert hitter.startswith("Schwarber wants: ")
    text = widecard.expectation((hitter, pitcher, source))
    assert text.splitlines() == [pitcher] + hitter.splitlines()
    assert not text.startswith("The Look")


def test_the_look_keeps_its_lines_in_the_post():
    read = "The Look\nNola: knuckle curve below the zone, followed by the 4-seam\nDubón: wants the ball low and away"
    text = widecard.tweet_text(read, "Bot 2nd · PHI 0 – ATL 3 · 1 out · bases empty")
    assert text.startswith(read + "\n\n")
    assert widecard.post_text("  The Look\n Nola:  x \n") == "The Look\nNola: x"


def _trap_payload():
    """A strike pitch in the zone and a chase pitch below it, 13 mph apart."""
    payload = _payload()
    payload["pitcher"]["pitches"] = [
        dict(pitch="Sinker", share_of_his_pitches_pct=40.0, velocity_mph=92.0,
             location="low over the middle", in_zone_pct=55.0, cell="Z10",
             batter_there={}),
        dict(pitch="Knuckle Curve", share_of_his_pitches_pct=35.0, velocity_mph=79.0,
             location="below the zone", in_zone_pct=30.0, cell="DN",
             batter_there={}),
    ]
    payload["batter"]["bats"] = "left"
    return payload


LEAGUE = {"DN": {"swing": 34.0, "whiff": 40.0}, "Z10": {"swing": 70.0, "whiff": 12.0}}


def test_the_look_names_the_trap_when_he_chases_where_the_bait_goes():
    surface = {"DN": {"read": True, "swing": 51.2, "whiff": 51.1},
               "Z10": {"read": True, "swing": 71.0, "whiff": 12.0}}
    hitter, pitcher, _ = comment.look(_trap_payload(), surface, LEAGUE)
    assert pitcher == ("Schreiber: sinker for strikes, knuckle curve below the zone "
                       "to chase, 13 mph slower")
    assert hitter.splitlines()[0] == ("Schwarber: chases below the zone 51% "
                                      "(lg 34%), misses 51% there")


def test_a_hitter_who_chases_like_the_league_is_not_called_a_chaser():
    surface = {"DN": {"read": True, "swing": 35.0, "whiff": 41.0},
               "Z10": {"read": True, "swing": 71.0, "whiff": 12.5}}
    hitter, _, _ = comment.look(_trap_payload(), surface, LEAGUE)
    assert "chases" not in hitter


def test_a_pitch_whose_usual_spot_is_in_the_zone_is_never_the_chase_pitch():
    payload = _trap_payload()
    payload["pitcher"]["pitches"][1].update(cell="Z10", location="low over the middle")
    _, pitcher, _ = comment.look(payload, {}, LEAGUE)
    assert "to chase" not in pitcher


def test_the_look_always_fits_the_post():
    surface = {"DN": {"read": True, "swing": 51.2, "whiff": 51.1}}
    payload = _trap_payload()
    payload["pitcher"]["name"] = "Bartholomew Encarnacion-Strandberg"
    payload["batter"]["name"] = "Christopherson Encarnacion-Strandquist"
    hitter, pitcher, _ = comment.look(payload, surface, LEAGUE)
    assert len("%s\n%s" % (pitcher, hitter)) <= comment.LOOK_MAX_CHARS


def test_a_side_cell_is_never_compared_with_the_pooled_league():
    """The league surface pools both batter sides, so "off the plate inside"
    for a right-hander is measured against a mix of inside and away."""
    payload = _trap_payload()
    surface = {"XL": {"read": True, "swing": 49.0, "whiff": 17.0}}
    league = dict(LEAGUE, XL={"swing": 30.2, "whiff": 25.0})
    hitter, _, _ = comment.look(payload, surface, league)
    assert "off the plate" not in hitter


def test_the_look_carries_a_second_tendency_and_the_wants_figure_when_it_fits():
    surface = {"DN": {"read": True, "swing": 51.2, "whiff": 51.1},
               "Z11": {"read": True, "swing": 76.0, "whiff": 20.0},
               "Z10": {"read": True, "swing": 71.0, "whiff": 12.0}}
    league = dict(LEAGUE, Z11={"swing": 76.0, "whiff": 11.5})
    hitter, _, _ = comment.look(_trap_payload(), surface, league, max_chars=240)
    lines = hitter.splitlines()
    assert lines[0].startswith("Schwarber: chases below the zone")
    assert lines[1] == "Also whiffs 20% middle-middle (lg 12%)"
    assert lines[-1].startswith("Schwarber wants: ")
    # with room to spare, the wants line carries its figure too
    rich, _, _ = comment.look(_trap_payload(), surface, league, max_chars=300)
    assert "xBA, lg" in rich.splitlines()[-1]


def test_a_tight_score_line_drops_the_second_tendency_not_the_post():
    surface = {"DN": {"read": True, "swing": 51.2, "whiff": 51.1},
               "Z11": {"read": True, "swing": 76.0, "whiff": 20.0}}
    league = dict(LEAGUE, Z11={"swing": 76.0, "whiff": 11.5})
    roomy = comment.look(_trap_payload(), surface, league, max_chars=240)
    tight = comment.look(_trap_payload(), surface, league, max_chars=150)
    assert "Also" in roomy[0] and "Also" not in tight[0]
    assert len("%s\n%s" % (tight[1], tight[0])) <= 150


# --- THE ADVICE: one sentence each, from the game state (2026-10-03) --------

TRAP_SURFACE = {"DN": {"read": True, "swing": 51.2, "whiff": 51.1},
                "Z10": {"read": True, "swing": 71.0, "whiff": 12.0}}


def test_a_runner_on_third_with_one_out_asks_for_the_strikeout_on_the_chase_pitch():
    hitter, pitcher, source = comment.advice(
        _trap_payload(), TRAP_SURFACE, LEAGUE,
        state={"outs": 1, "bases": ["3B"], "lead": 0, "inning": 4}, max_chars=260)
    assert source == "advice"
    # The chase rate is said once, in the batter's sentence (it went out on
    # both lines of the Snell/Harris post).
    assert pitcher == "Schreiber: go for the strikeout with the knuckle curve below the zone."
    assert hitter.startswith("Schwarber: lay off the knuckle curve below the zone (chases 51%, lg 34%)")
    assert hitter.endswith("; a fly ball can score the run.")


def _edge_pitch(name, cell, location, share, whiff=None, lg_whiff=None, xba=None, lg_xba=None,
                in_zone=60.0):
    there = None
    if whiff is not None or xba is not None:
        there = {"his_whiff_pct_per_swing": whiff, "league_whiff_pct_per_swing": lg_whiff,
                 "his_xba_on_contact": xba, "league_xba_on_contact": lg_xba}
    return dict(pitch=name, share_of_his_pitches_pct=share, velocity_mph=93.0, location=location,
                in_zone_pct=in_zone, cell=cell, batter_there=there, his_whiff_pct_per_swing=25.0)


def test_the_pitcher_is_never_sent_where_the_hitter_does_damage():
    # Vesia/Olson, 2026-10-07: the 4-seam up over the middle had BOTH a
    # whiff edge and an xBA edge, and the post told each side to go there.
    payload = _payload()
    payload["pitcher"]["pitches"] = [
        _edge_pitch("4-Seam Fastball", "Z10", "up over the middle", 50.0, 28.0, 19.0, .362, .327),
        _edge_pitch("Slider", "Z20", "low and away", 30.0, 30.0, 18.0, .300, .330),
    ]
    hitter, pitcher, _ = comment.advice(payload, {}, {}, max_chars=400)
    assert "slider low and away" in pitcher and "misses 30% of swings (lg 18%)" in pitcher
    assert "4-seam" not in pitcher
    assert "hunt the 4-seam up over the middle" in hitter


def test_the_pitcher_is_never_told_to_throw_middle_middle_or_a_pitch_he_barely_throws():
    payload = _payload()
    payload["pitcher"]["pitches"] = [
        _edge_pitch("4-Seam Fastball", "Z11", "middle-middle", 50.0, 19.0, 11.0, .330, .353),
        _edge_pitch("Sinker", "XL", "off the plate inside", 5.0, 40.0, 20.0, .200, .250),
    ]
    _, pitcher, _ = comment.advice(payload, {}, {}, max_chars=400)
    assert "4-seam" not in pitcher and "sinker" not in pitcher


def test_a_small_edge_or_a_usage_share_is_never_given_as_the_reason():
    payload = _payload()
    payload["pitcher"]["pitches"] = [
        _edge_pitch("Changeup", "Z20", "low and away", 40.0, 21.0, 19.0, .300, .330),
    ]
    _, pitcher, _ = comment.advice(payload, {}, {}, max_chars=400)
    assert "of the time" not in pitcher and "misses" not in pitcher
    assert pitcher.startswith("Schreiber: ")


def test_two_shrugs_are_not_a_post():
    assert comment.advice_is_empty("Lara: no clear zone read; a hit can score a run.",
                                   "Phillips: no clear edge on Lara.")
    assert not comment.advice_is_empty("Lara: lay off pitches above the zone (chases 40%, lg 31%).",
                                       "Phillips: no clear edge on Lara.")
    assert not comment.advice_is_empty("Lara: no clear zone read.",
                                       "Phillips: get ahead with the 4-seam up and away.")


def test_with_nothing_to_attack_with_the_pitcher_is_told_where_not_to_go():
    payload = _payload()
    payload["pitcher"]["pitches"] = [
        _edge_pitch("Sinker", "Z11", "middle-middle", 56.0, 12.0, 11.0, .409, .353),
    ]
    hitter, pitcher, _ = comment.advice(payload, {}, {}, max_chars=400)
    assert pitcher == "Schreiber: don't give Schwarber anything middle-middle."
    assert "hunt the sinker middle-middle (.409 xBA, lg .353)" in hitter


def test_a_runner_on_first_asks_for_a_ground_ball_with_a_low_pitch():
    _, pitcher, _ = comment.advice(_trap_payload(), {}, LEAGUE,
                                   state={"outs": 0, "bases": ["1B"], "lead": 2, "inning": 2})
    assert pitcher.startswith("Schreiber: get the ground ball with the sinker low over the middle")


def test_late_the_batter_is_named_as_the_tying_run():
    hitter, _, _ = comment.advice(_trap_payload(), TRAP_SURFACE, LEAGUE,
                                  state={"outs": 2, "bases": ["1B"], "lead": -2, "inning": 8})
    assert hitter.endswith("; he is the tying run.")


def test_no_state_still_gives_both_sentences_and_varies_the_verb():
    hitter, pitcher, _ = comment.advice(_trap_payload(), TRAP_SURFACE, LEAGUE)
    assert pitcher.startswith("Schreiber: work the") and hitter.startswith("Schwarber: ")
    _, again, _ = comment.advice(_trap_payload(), TRAP_SURFACE, LEAGUE,
                                 recent=[pitcher + "\n" + hitter])
    assert again.startswith("Schreiber: lean on the")


def test_the_advice_always_fits_the_room_it_is_given():
    payload = _trap_payload()
    payload["pitcher"]["name"] = "Bartholomew Encarnacion-Strandberg"
    state = {"outs": 1, "bases": ["3B"], "lead": -1, "inning": 9}
    for room in (120, 160, 200, 240):
        hitter, pitcher, _ = comment.advice(payload, TRAP_SURFACE, LEAGUE, state=state,
                                            max_chars=room)
        assert len(pitcher) + 1 + len(hitter) <= max(room, 120) or room == 120


def test_game_goals_follow_the_outs_and_runners():
    goals = comment.game_goals
    assert goals({"outs": 2, "bases": ["3B"], "lead": 0, "inning": 3})["pitcher"] == "escape"
    assert goals({"outs": 0, "bases": [], "lead": 0, "inning": 3}) == {"pitcher": None,
                                                                      "batter": None}
    assert goals({"outs": 0, "bases": [], "lead": 0, "inning": 9})["batter"] == \
        "he is the go-ahead run"
    assert goals(None) == {"pitcher": None, "batter": None}


def test_the_advice_rewrite_must_keep_names_and_every_figure():
    from mlb_pipeline.livecards import writer
    derived = ("Cole: go for the strikeout with the slider below the zone, where Judge chases 41% (lg 34%).\n"
               "Judge: lay off the slider below the zone (chases 41%, lg 34%).")
    good = ("Cole: chase the strikeout with the slider below the zone, where Judge chases 41% (lg 34%).\n"
            "Judge: lay off that slider below the zone (chases 41%, lg 34%).")
    assert writer.check_advice(good, derived, 260) is None
    assert writer.check_advice(good.replace("(lg 34%).\nJudge", "(lg 34%). Judge"),
                               derived, 260).startswith("shape")
    assert writer.check_advice(good.replace("Judge: lay", "He should lay"),
                               derived, 260) == "lost_the_name"
    assert writer.check_advice(good.replace(" (lg 34%)", "").replace(", lg 34%", ""),
                               derived, 260).startswith("dropped_number")
    assert writer.check_advice(good + " He will strike out", derived, 300) is not None
    assert writer.check_advice(good.replace("chase the", "go for his nasty"),
                               derived, 260) == "judgement_not_in_facts(nasty)"


def test_the_advice_rewrite_must_keep_the_situation():
    from mlb_pipeline.livecards import writer
    derived = ("Bednar: make him chase the splitter below the zone, which he throws 38% of the time.\n"
               "Díaz: hunt the ball middle-middle; a hit can score a run.")
    dropped = ("Bednar: make him chase the splitter below the zone, which he throws 38% of the time.\n"
               "Díaz: hunt the ball middle-middle.")
    assert writer.check_advice(dropped, derived, 260) == "dropped_situation(a hit can score)"


def test_a_take_clause_and_a_look_clause_on_the_same_spot_are_not_both_said():
    payload = _trap_payload()
    payload["pitcher"]["pitches"] = payload["pitcher"]["pitches"][:1]
    payload["batter"]["zone_cells"] = [dict(where="low over the middle", his_xba_on_contact=0.400,
                                            league_xba_on_contact=0.300)]
    surface = {"Z10": {"read": True, "swing": 50.0, "whiff": 12.0}}
    hitter, _, _ = comment.advice(payload, surface, LEAGUE, max_chars=400)
    assert hitter.count("low over the middle") == 1


def test_a_rewrite_that_reverses_the_advice_is_refused():
    from mlb_pipeline.livecards import writer
    derived = ("Kelly: work the changeup low and away, where Jones misses 25% of swings (lg 17%).\n"
               "Jones: lay off pitches below the zone (chases 43%, lg 34%).")
    flipped = ("Kelly: attack the changeup low and away, where Jones misses 25% of swings (lg 17%).\n"
               "Jones: expand below the zone, he chases 43% (lg 34%).")
    assert writer.check_advice(flipped, derived, 260) == "changed_advice(lay off)"
    unit = derived.replace("25% of swings", "25%")
    assert writer.check_advice(unit, derived, 260) == "changed_advice(of swings)"
