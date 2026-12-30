"""Turn one bundled matchup into a PNG.

FIVE SECTIONS, and the order carries the argument:

  1. Season form for both men, as a comparable grid of labelled rates.
  2. Tonight - what each has actually done in this game so far.
  3. The zone picture: the hitter's 13-cell surface with the pitcher's
     pitches drawn over it as break arrows (see zoneplot.py).
  4. The written read - what to look for from each man (comment.py).
  5. How the plate appearance projects, which is the model's estimate.

Settled facts first, the estimate last. A reader arriving in the eighth
inning learns who these two are and what they have done tonight before
being asked to weigh a projection, and the projection comes last because
it is the only part of the card that could be wrong in a way the rest of
the card cannot correct.

Sections 1, 2 and 5 are the numbers the earlier single-column design
already carried, regrouped. Sections 3 and 4 are new, and they read from
bundle keys the earlier bundles do not have - a bundle frozen before
those keys existed renders a card with an empty zone box rather than
crashing, but it should be rebuilt.

RENDERING RUNS IN A CONTAINER. burrow is a headless server: every Chromium
system library is absent (libnss3, libgbm, libpango, the lot) and
cannot be installed there. Docker is already running there, so a throwaway
zenika/alpine-chrome container does the screenshot and nothing is
installed on the host.

FONTS ARE EMBEDDED, not linked. A card rendered during a game must not
depend on fonts.googleapis.com resolving; fonts.css holds both faces as
base64 woff2, fetched once by scripts/fetch_card_fonts.py.
"""
from __future__ import annotations

import html
import json
import shutil
import subprocess
from pathlib import Path

from .. import config
from . import comment, zoneplot

CHROME_IMAGE = config.CARDS_CHROME_IMAGE


class RenderFailed(RuntimeError):
    """One card could not be rendered.

    Distinct from RenderUnavailable: the host is fine and the next card
    will probably work, so the caller should lose this plate appearance
    rather than the rest of the game.
    """


class RenderUnavailable(RuntimeError):
    """Docker or the Chromium image is missing.

    Its own type because this is a setup problem with a known fix, not a
    bug in a card - the watcher should be able to say so plainly rather
    than surfacing a CalledProcessError from a shell-out.
    """


def preflight(pull: bool = True) -> None:
    """Fail early and legibly if this host cannot render a card.

    Called once at watcher start rather than on the first plate appearance:
    discovering mid-game that the image was never pulled is the worst time
    to find out.

    Pulls the image if it is absent, because the alternative is a rebuilt
    host that looks healthy and silently sends no cards. Docker itself is
    not something this can install, so that stays an error.
    """
    if shutil.which("docker") is None:
        raise RenderUnavailable(
            "docker is not on PATH. Cards render inside a container because "
            "this host has no Chromium system libraries; install Docker or "
            "set MLB_CARDS_CHROME_IMAGE to an image on a host that has it.")

    if _image_present():
        return
    if not pull:
        raise RenderUnavailable(
            "the Chromium image %s is not present. Pull it before a game: "
            "docker pull %s" % (CHROME_IMAGE, CHROME_IMAGE))

    print("[preflight] %s missing; pulling (~670 MB, one time)" % CHROME_IMAGE,
          flush=True)
    pulled = subprocess.run(["docker", "pull", CHROME_IMAGE],
                            capture_output=True, timeout=900)
    if not _image_present():
        raise RenderUnavailable(
            "could not pull %s: %s" % (
                CHROME_IMAGE,
                (pulled.stderr or b"").decode("utf-8", "replace")[-400:]))
    print("[preflight] image ready", flush=True)


def _image_present() -> bool:
    probe = subprocess.run(["docker", "image", "inspect", CHROME_IMAGE],
                           capture_output=True, timeout=60)
    return probe.returncode == 0

OUTCOMES = ["K", "BB", "GB", "AIR", "HIT", "HR", "HBP"]
LABELS = {"K": "Strikeout", "BB": "Walk", "GB": "Ground out", "AIR": "Air out",
          "HIT": "Hit", "HR": "Home run", "HBP": "Hit by pitch"}
COLOR = {"K": "#c0442a", "GB": "#00918a", "AIR": "#c2891a", "BB": "#3d6db8",
         "HIT": "#4f9a3c", "HR": "#b23a7a"}
STRIP_ORDER = ["K", "GB", "AIR", "BB", "HIT", "HR"]
GROUP = {"FB": "Fastball", "BRK": "Breaking", "OFF": "Offspeed"}
REGION = {"IN": "zone", "SH": "edge", "CH": "chase"}

# Below this a deviation is not worth a headline however unusual it looks
# once divided by a small spread.
MIN_MOVE_PP = 1.0


def _sgn(v: float) -> str:
    return ("+" if v > 0 else "−") + "%.1f" % abs(v)


def _last(name: str) -> str:
    return name.split()[-1]


# What the two "tonight" lines say before there is anything to say. Named
# so the Zone card can recognise them and drop the line - on a timeline it
# is prime space spent on nothing, every first trip of the night.
NO_PA_YET = "First plate appearance tonight"
NO_BF_YET = "Just in — no batters faced yet"


def batter_today(stats: dict | None) -> str:
    """Tonight's line for a hitter, from the live boxscore."""
    if not stats:
        return NO_PA_YET
    pa = stats.get("plateAppearances") or 0
    if not pa:
        return NO_PA_YET
    ab = stats.get("atBats") or 0
    hits = stats.get("hits") or 0
    # A walk is not an at-bat, so a 0-for-0 with a walk is a real state and
    # must not read as "hasn't batted".
    parts = ["%d-for-%d" % (hits, ab)] if ab else ["0-for-0"]
    for count, label in ((stats.get("homeRuns"), "HR"),
                         (stats.get("rbi"), "RBI"),
                         (stats.get("baseOnBalls"), "BB"),
                         (stats.get("strikeOuts"), "K")):
        count = count or 0
        if count:
            parts.append("%s%s" % ("%d " % count if count > 1 else "", label))
    return " · ".join(parts)


def pitcher_today(stats: dict | None) -> str:
    """Tonight's line for a pitcher, from the live boxscore."""
    if not stats or not (stats.get("battersFaced") or 0):
        return NO_BF_YET
    bits = ["%s IP" % stats.get("inningsPitched", "0.0")]
    for count, label in ((stats.get("hits"), "H"),
                         (stats.get("earnedRuns"), "ER"),
                         (stats.get("baseOnBalls"), "BB"),
                         (stats.get("strikeOuts"), "K")):
        bits.append("%d %s" % (count or 0, label))
    pitches = stats.get("numberOfPitches") or 0
    if pitches:
        bits.append("%d P" % pitches)
    return " · ".join(bits)


def commentary_for(bundle: dict, batter_id: int, pitcher_id: int, tto: int,
                   proj: dict, max_chars: int | None = None,
                   state: dict | None = None, recent=()) -> tuple[str, str, str]:
    """Generate the two written reads for one matchup.

    Exposed separately from build_html so the caller can generate once,
    log which path produced it, and hand the result in - rather than
    build_html silently reaching for the network and the watcher having
    no idea whether a night's cards were written by the model or derived.
    Assembling the payload needs the same cells and arrows the picture is
    drawn from, which is why it lives here and not in the watcher.
    """
    # THE ADVICE (2026-10-03): one sentence on what the pitcher should do,
    # one on what the batter should do, from the numbers and the game state
    # (comment.advice). It replaced THE LOOK's fixed lines in the post;
    # comment.look is kept for anything that still wants that shape.
    return comment.advice(matchup_payload(bundle, batter_id, pitcher_id, tto, proj),
                          surface=(bundle.get("zone") or {}).get(str(batter_id)),
                          league=bundle.get("league_zone"), state=state,
                          max_chars=max_chars, recent=recent)


def matchup_payload(bundle: dict, batter_id: int, pitcher_id: int, tto: int,
                    proj: dict) -> dict:
    """The numbers behind one matchup's read - also what the watcher asks
    which pitch is the plan, for choosing posts and checking them after."""
    b = bundle["batters"].get(str(batter_id)) or bundle["batters"][batter_id]
    trip = min(max(tto, 1), 3)
    cells = zoneplot.batter_cells(bundle, batter_id)
    arrows = zoneplot.ordered_arrows(bundle, pitcher_id, b["stand"])
    return comment.build_payload(bundle, batter_id, pitcher_id, trip, proj,
                                 zoneplot.top_cells(cells), arrows, cells)


def build_html(bundle: dict, batter_id: int, pitcher_id: int, tto: int,
               state: str, fonts_css: str,
               bat_today: str | None = None,
               pit_today: str | None = None,
               commentary: tuple[str, str, str] | None = None) -> str:
    """The card as a standalone HTML document.

    FIVE SECTIONS, in this order, and the order is the argument: season
    form, then tonight, then the zone picture, then the written read,
    then the projection. It moves from what is settled to what is
    contested. A reader arriving mid-game knows who these two are and
    what they have done tonight before being asked to weigh a model's
    estimate, and the estimate lands last because it is the only part
    that could be wrong in a way the rest cannot correct.

    ``bat_today``/``pit_today`` are tonight's lines from the live feed -
    the one part of the card that is not a pregame projection, which is
    why they get a section of their own rather than a line of small text.

    ``commentary`` is (batter read, pitcher read, source). Passed in
    rather than generated here when the caller wants one generation per
    at-bat, or none at all: build_html must stay callable with no
    network, since that is what a test and a --dry-run exercise.
    """
    b = bundle["batters"][str(batter_id)] if str(batter_id) in bundle["batters"] \
        else bundle["batters"][batter_id]
    p = bundle["pitchers"][str(pitcher_id)] if str(pitcher_id) in bundle["pitchers"] \
        else bundle["pitchers"][pitcher_id]
    card = bundle["cards"]["%d_%d" % (batter_id, pitcher_id)]

    trip = str(min(max(tto, 1), 3))
    proj = dict(zip(OUTCOMES, card["t"][trip]))
    self_line = b["line"]
    league = bundle["league"]
    spread = bundle["spread"]
    stand = b["stand"]

    # ---- section 3's data, needed early: the commentary reads it -------
    cells = zoneplot.batter_cells(bundle, batter_id)
    arrows = zoneplot.ordered_arrows(bundle, pitcher_id, stand)
    interesting = zoneplot.top_cells(cells)

    if commentary is None:
        payload = comment.build_payload(bundle, batter_id, pitcher_id,
                                        min(max(tto, 1), 3), proj,
                                        interesting, arrows)
        commentary = comment.generate(payload)
    bat_read, pit_read, comment_source = commentary

    # ---- section 5: the projection ------------------------------------
    # THE HEADLINE is the biggest standardised deviation, not the biggest
    # probability: the modal outcome is an out on nearly every card, so
    # leading with it would say nothing about this matchup in particular.
    ranked = sorted(
        ({"k": k, "proj": proj[k], "move": proj[k] - self_line[k],
          "sigma": abs(proj[k] - self_line[k]) / spread[k]}
         for k in spread if abs(proj[k] - self_line[k]) >= MIN_MOVE_PP),
        key=lambda d: -d["sigma"])
    call = ranked[0] if ranked else None

    if call:
        callout = (
            '<b style="color:%s">%.1f%%</b><span class="cs">%s — %s %.1f on his own '
            '%.1f%% season rate</span>' % (
                COLOR[call["k"]], call["proj"], LABELS[call["k"]].lower(),
                "up" if call["move"] > 0 else "down", abs(call["move"]),
                self_line[call["k"]]))
    else:
        callout = ('<b>—</b><span class="cs">nothing here departs much '
                   'from his season line</span>')

    # THE ANCHOR - one metric on every card, so two cards stay comparable
    # even when their headlines are about different outcomes.
    reach_p = sum(proj[k] for k in ("BB", "HIT", "HR", "HBP"))
    reach_s = sum(self_line[k] for k in ("BB", "HIT", "HR", "HBP"))
    reach_l = sum(league[k] for k in ("BB", "HIT", "HR", "HBP"))

    # Outcome strip. "Other" is whatever the seven classes leave over.
    total = sum(proj[k] for k in STRIP_ORDER)
    other = max(100 - total - proj["HBP"], 0) + proj["HBP"]
    denom = total + other
    strip = "".join(
        '<i style="width:%.2f%%;background:%s"></i>' % (proj[k] / denom * 100, COLOR[k])
        for k in STRIP_ORDER)
    strip += '<i style="width:%.2f%%;background:#b0bac1"></i>' % (other / denom * 100)
    strip_labels = "".join(
        '<span style="width:%.2f%%">%s</span>' % (proj[k] / denom * 100,
                                                  "%s %.1f" % (LABELS[k], proj[k]))
        for k in STRIP_ORDER)

    # Deviation from the batter's own season line, biggest movers first.
    devs = sorted(({"k": k, "proj": proj[k], "self": proj[k] - self_line[k],
                    "lg": proj[k] - league[k]} for k in STRIP_ORDER),
                  key=lambda d: -abs(d["self"]))
    span = max(1, int(max(abs(d["self"]) for d in devs)) + 1)
    drows = []
    for d in devs:
        pct = abs(d["self"]) / span * 50
        style = ("left:50%%;width:%.1f%%" % pct) if d["self"] >= 0 \
            else ("right:50%%;width:%.1f%%" % pct)
        s = "+" if d["self"] > 0 else "−" if d["self"] < 0 else "±"
        drows.append(
            '<div class="devrow%s"><div class="lab">%s</div>'
            '<div class="devtrack"><span class="zero"></span>'
            '<i style="%s;background:%s"></i></div>'
            '<div class="devnum"><span class="proj">%.1f%%</span>'
            '<span class="cmp"><em>%s%.1f</em> vs %s</span>'
            '<span class="cmp"><em>%s</em> vs league</span></div></div>' % (
                " flagged" if abs(d["self"]) >= 2 else "", LABELS[d["k"]],
                style, COLOR[d["k"]], d["proj"], s, abs(d["self"]),
                html.escape(_last(b["name"])), _sgn(d["lg"])))

    if p["id"] == bundle.get("probable_pitcher_id"):
        tag = "Probable starter"
    elif p["pen"]:
        tag = "Bullpen · %d relief apps" % p["g"]
    else:
        tag = "%d starts · %dG" % (p["gs"], p["g"])

    h2h = card["h2h"]
    met = ("The two have met %d time%s this season — none of these numbers "
           "comes from those." % (h2h, "" if h2h == 1 else "s")) if h2h else \
          ("They have not met this season; none of these numbers would come "
           "from it if they had.")

    qualified = "" if card["ok"] else (
        '<div class="warn">Below the evidence threshold — one or both players '
        'have thinner data than this model wants. Read it as a prior, not a '
        'read.</div>')

    # ---- section 1: season form ---------------------------------------
    # Reach-base is on both sides because it is the one rate that means
    # the same thing to a hitter and to a pitcher, which makes the two
    # columns comparable rather than merely parallel.
    def season_block(line: dict, denom_label: str, denom_value: int) -> str:
        reach = sum(line[k] for k in ("BB", "HIT", "HR", "HBP"))
        figures = [("Strikeout", line["K"]), ("Walk", line["BB"]),
                   ("Home run", line["HR"]), ("Reaches base", reach)]
        out = "".join(
            '<div class="fig"><div class="fl">%s</div>'
            '<div class="fv">%.1f%%</div></div>' % (label, value)
            for label, value in figures)
        return out + ('<div class="fig"><div class="fl">%s</div>'
                      '<div class="fv sm">%s</div></div>'
                      % (denom_label, "{:,}".format(denom_value)))

    # ---- section 3: the zone picture ----------------------------------
    zone_svg = zoneplot.svg(cells, arrows, stand, p["throws"])
    prows = zoneplot.pitch_rows(arrows, stand)
    drawn_mix = sum(a["mix"] for a in arrows)
    # A hitter can have NO readable cell at all - a September call-up with
    # a few hundred tracked pitches has every one of the thirteen below the
    # evidence floor, and the box comes out entirely hatched. Explaining a
    # red-and-blue ramp underneath a picture that contains neither reads as
    # a rendering fault rather than as the honest absence it is. Seen on a
    # real pushed card: Rece Hinds, 406 tracked pitches.
    # SHORT. This ran to six lines and dominated the section it was meant
    # to annotate - on a card read in a glance, a caption longer than the
    # picture is a caption nobody reads. The colour key lives in the
    # legend row; this says only what the legend cannot.
    if any(c["read"] for c in cells):
        zone_note = (
            "Cell shade: his whiff rate against the league's there, red "
            "where he misses less, blue more; the number is his own. Lines trace each pitch in, "
            "curve exaggerated. Catcher's view; hatched cells lack swings.")
    else:
        zone_note = (
            "No cell has enough swings to shade, so none is coloured. "
            "Lines trace each pitch in, curve exaggerated. Catcher's view.")
    zone_head = "What %s sees — %.0f%% of %s's pitches to a %s-hander" % (
        html.escape(_last(b["name"])), drawn_mix, html.escape(_last(p["name"])),
        "right" if stand == "R" else "left")

    # A card whose commentary came from the derived path says so. Not an
    # apology - the derived text is the floor the card is built on - but a
    # reader comparing two nights' cards should be able to tell why the
    # prose changed register.
    # Just the word; the template owns the pill markup, and a script at
    # the end removes the pill entirely when this is empty.
    source_note = "" if (comment_source or "").startswith("model") else "derived"

    return _DOC % dict(
        fonts=fonts_css,
        state=html.escape(state),
        bat_name=html.escape(b["name"]),
        pit_name=html.escape(p["name"]),
        bat_hand="Bats %s" % ("right" if stand == "R" else "left"),
        pit_hand="Throws %s" % ("right" if p["throws"] == "R" else "left"),
        bat_season=season_block(self_line, "Plate appearances", b["pa"]),
        pit_season=season_block(p["line"], "Batters faced", p["bf"]),
        tag=html.escape(tag),
        bat_today=html.escape(bat_today or "First plate appearance tonight"),
        pit_today=html.escape(pit_today or "Just in — no batters faced yet"),
        zone_head=zone_head,
        zone_svg=zone_svg,
        prows=prows,
        zone_note=zone_note,
        bat_read=html.escape(bat_read),
        pit_read=html.escape(pit_read),
        source_note=source_note,
        hero_lbl="Most unusual outcome · trip %s" % trip,
        callout=callout,
        reach_p=reach_p, reach_s=reach_s, reach_l=reach_l,
        reach_d=_sgn(reach_p - reach_s),
        strip=strip, strip_labels=strip_labels,
        dev_scale="less likely ← %s's season rate → more likely"
                  % html.escape(_last(b["name"])),
        drows="".join(drows),
        h2h=h2h,
        bat_pitches="{:,}".format(b["pitches"]),
        pit_pitches="{:,}".format(p["pitches"]),
        bat_last=html.escape(_last(b["name"])),
        pit_last=html.escape(_last(p["name"])),
        met=met, qualified=qualified)


# The screenshot bitmap has a hard size ceiling, and exceeding it is THE
# cause of the exit_code=9 failures this module retries against - not
# contention, not host memory, which is what they were originally put down
# to. Chromium's compositor returns the captured frame over Mojo, and an
# oversized frame is rejected in deserialisation:
#
#   Invalid message: VALIDATION_ERROR_DESERIALIZATION_FAILED
#   Message rejected by interface viz.mojom.CopyOutputResultSender
#   GPU process exited unexpectedly: exit_code=9
#
# ...whereupon Chromium exits 0 having written no file, which is why
# to_png checks for the FILE and not the exit code.
#
# MEASURED on burrow, 4 trials per configuration against a real card:
#
#   scale  window      device px    bytes    succeeded
#   2      640x1200    1280x2400    12.3 MB    4/4
#   2      640x1400    1280x2800    14.3 MB    1/4
#   2      640x1500    1280x3000    15.4 MB    0/4
#   2      640x1600    1280x3200    16.4 MB    0/4
#   1.5    640x2000     960x3000    11.5 MB    4/4
#   1.5    640x2400     960x3600    13.8 MB    4/4
#   1      640x3000     640x3000     7.7 MB    4/4
#
# The cliff is the BYTE COUNT, around 14 MB, and it is sharp. Note that
# neither height nor pixel count predicts it: 960x3600 succeeds four
# times out of four while the smaller-area 1280x2800 fails three times
# out of four. Only width * height * 4 orders these correctly.
#
# This is also the explanation for the old design's flakiness. At
# 1280x3000 it sat just the wrong side of the cliff, which is why one
# game needed ten retries; it was never random.
MAX_SCREENSHOT_BYTES = 13_000_000


def screenshot_scale(width: int, height: int) -> float:
    """The sharpest device scale factor that stays under the byte ceiling.

    Derived rather than pinned, so a layout that grows taller loses
    crispness instead of silently losing its last section. Pinning 2 is
    what broke the five-section card: it renders at about 1,950 CSS px,
    which at 2x is 15.0 MB and failed every single attempt.

    Capped at 2 because beyond that is wasted bytes on a phone, and
    floored at 1 because below it the card stops being readable - if a
    future card cannot fit at 1x, the honest fix is a shorter card or a
    two-pass stitched render, not a blurrier one.
    """
    ceiling = (MAX_SCREENSHOT_BYTES / (width * height * 4)) ** 0.5
    # Quantised to 0.05 so the value in the log is a round number and two
    # cards of similar length render identically.
    return max(1.0, min(2.0, int(ceiling * 20) / 20))


def to_png(html_text: str, work_dir: Path, name: str, width: int = 640,
           height: int = 2400, trim: bool = True) -> Path:
    """Screenshot ``html_text`` via a throwaway Chromium container.

    HEIGHT IS AN UPPER BOUND for a card that grows with its content, and
    _trim_bottom cuts the dead space off afterwards. Pass trim=False when
    the height is fixed on purpose, as the 16:9 post card's is. It has to exceed the tallest card the
    layout can produce, because Chromium silently truncates at the window
    and a card that overflows loses its last section with no error. 1500
    was enough for the single-column design and is NOT enough for the
    five-section one: the first five-section render came back with the
    final deviation row cut in half and the whole provenance footer
    missing. Measured at 640px wide, a card with a full five-arrow pitch
    table and six deviation rows runs to about 1,950 CSS px; 2,400 leaves
    room for a longer commentary without another silent truncation.
    """
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    src = work_dir / ("%s.html" % name)
    png = work_dir / ("%s.png" % name)
    src.write_text(html_text, encoding="utf-8")
    if png.exists():
        png.unlink()

    # Chromium can exit 0 and still write nothing - seen live on
    # 2026-09-15 at ab59, with the HTML present and no PNG beside it, on a
    # box with 13 GB free. So the exit code is not the check; the file is.
    # One retry, because the failure was transient and the alternative is
    # losing that plate appearance.
    scale = screenshot_scale(width, height)
    argv = [
        "docker", "run", "--rm", "--network", "none",
        "-v", "%s:/data" % work_dir, CHROME_IMAGE,
        "--no-sandbox", "--headless", "--disable-gpu", "--hide-scrollbars",
        "--force-device-scale-factor=%s" % scale,
        "--default-background-color=FFFFFEFF",
        "--screenshot=/data/%s.png" % name,
        "--window-size=%d,%d" % (width, height),
        "/data/%s.html" % name,
    ]
    last_stderr = b""
    for attempt in (1, 2):
        try:
            done = subprocess.run(argv, check=False, capture_output=True, timeout=120)
            last_stderr = done.stderr or b""
        except subprocess.TimeoutExpired:
            last_stderr = b"chromium timed out after 120s"
        if png.exists():
            break
        if attempt == 1:
            print("[warn] no PNG for %s on attempt 1; retrying" % name, flush=True)

    if not png.exists():
        raise RenderFailed(
            "chromium produced no PNG for %s after 2 attempts. Last stderr: %s"
            % (name, last_stderr.decode("utf-8", "replace")[-400:]))
    # trim=False for any card whose height IS the design - the 16:9 post
    # card would otherwise be cropped by this, and then cropped again by
    # the timeline whose shape it exists to satisfy.
    if trim:
        _trim_bottom(png)
    return png


_WARNED_NO_PILLOW = False


def _trim_bottom(png: Path, pad: int = 24) -> None:
    """Crop the dead space below the card.

    The window has to be taller than the card, because a card that
    overflows it is silently cut off mid-section and a fixed height cannot
    fit both a six-row arsenal and a three-row one. So render tall and cut
    back: scan up from the bottom for the first row that is not uniformly
    the page background. Cheap, and it means a notification shows the card
    rather than the card plus a screen of white.
    """
    try:
        from PIL import Image
    except ImportError:              # pragma: no cover - Pillow is on burrow
        # Say so once. Degrading silently here produces a card padded with
        # a screen of white in every notification, which looks like a
        # layout bug rather than a missing optional dependency.
        global _WARNED_NO_PILLOW
        if not _WARNED_NO_PILLOW:
            print("[warn] Pillow not installed; cards will not be cropped. "
                  "pip install -e '.[cards]'", flush=True)
            _WARNED_NO_PILLOW = True
        return

    with Image.open(png) as im:
        im = im.convert("RGB")
        width, height = im.size
        px = im.load()
        bg = px[width - 2, height - 2]
        # Sample every 4th column: a stray antialiased pixel is not worth a
        # full-width scan of a 1280px image a hundred times a night.
        last = height - 1
        while last > 0 and all(px[x, last] == bg for x in range(0, width, 4)):
            last -= 1
        bottom = min(height, last + pad)
        if bottom < height:
            im.crop((0, 0, width, bottom)).save(png)


def load_bundle(path: Path) -> dict:
    return json.loads(Path(path).read_text())


# The document. Single card, no picker, sized to a phone notification.
# --network none is passed to the container, so every byte must be inline.
#
# The five sections are marked in the body below. Their order is the
# design - settled facts first, the model's estimate last - and is
# argued for in build_html's docstring.
_DOC = """<!doctype html>
<html><head><meta charset="utf-8"><style>
%(fonts)s
:root{--paper:#f6f7f5;--card:#fffffe;--ink:#16212b;--ink-2:#3d4d5c;--muted:#77868f;
--rule:#cfd9df;--rule-soft:#e4eaee;--grid:#dde5ea;--well:#f1f4f6;--hot:#c0442a;}
*{box-sizing:border-box;}
body{margin:0;background:var(--card);color:var(--ink);
 font-family:"Archivo",system-ui,sans-serif;-webkit-font-smoothing:antialiased;width:640px;}
.card{background:var(--card);padding:0 0 18px;
 background-image:linear-gradient(to right,var(--grid) 1px,transparent 1px),
 linear-gradient(to bottom,var(--grid) 1px,transparent 1px);
 background-size:31px 31px;background-position:-1px -1px;}
.status{background:var(--ink);color:var(--card);padding:8px 20px;display:flex;
 justify-content:space-between;align-items:center;gap:14px;
 font-family:"IBM Plex Mono",monospace;font-size:10.5px;font-weight:600;
 letter-spacing:.14em;text-transform:uppercase;}
.status .live::before{content:"";display:inline-block;width:6px;height:6px;
 border-radius:50%%;background:#c0442a;margin-right:7px;vertical-align:1px;}
.pad{padding:0 20px;}
h2{font-family:"IBM Plex Mono",monospace;font-size:10px;font-weight:600;
 letter-spacing:.13em;text-transform:uppercase;color:var(--muted);margin:20px 0 9px;
 padding-bottom:5px;border-bottom:1px solid var(--rule);}
h2 .csrc{float:right;text-transform:none;letter-spacing:.04em;font-weight:600;
 color:var(--muted);border:1px solid var(--rule);border-radius:2px;
 padding:0 4px;font-size:8.5px;}

/* ---- 1. SEASON ---------------------------------------------------- */
.duel{display:grid;grid-template-columns:1fr 1fr;gap:0;
 border-bottom:2px solid var(--ink);}
.who{padding:14px 20px 12px;}
.who + .who{border-left:1px solid var(--rule-soft);}
.who .role{font-family:"IBM Plex Mono",monospace;font-size:9.5px;font-weight:600;
 letter-spacing:.13em;text-transform:uppercase;color:var(--muted);}
.who .name{font-size:25px;font-weight:800;letter-spacing:-.025em;line-height:1.04;
 margin-top:2px;}
.who .hand{font-family:"IBM Plex Mono",monospace;font-size:9.5px;color:var(--ink-2);
 margin-top:3px;}
.penTag{display:inline-block;font-family:"IBM Plex Mono",monospace;font-size:8.5px;
 font-weight:700;letter-spacing:.1em;text-transform:uppercase;padding:1px 5px;
 border-radius:2px;background:var(--well);color:var(--ink-2);
 border:1px solid var(--rule);margin-top:5px;}
/* The season figures. A grid rather than a run-on line: this is the
   section the reader is meant to be able to compare across, and five
   labelled figures in two columns compare far better than two
   paragraphs of mono text ever did. */
.figs{display:grid;grid-template-columns:1fr 1fr;gap:6px 10px;margin-top:10px;}
.fig{border-top:1px solid var(--rule-soft);padding-top:4px;}
.fig .fl{font-family:"IBM Plex Mono",monospace;font-size:8.5px;font-weight:600;
 letter-spacing:.08em;text-transform:uppercase;color:var(--muted);}
.fig .fv{font-family:"IBM Plex Mono",monospace;font-size:15px;font-weight:700;
 font-variant-numeric:tabular-nums;letter-spacing:-.02em;margin-top:1px;}
.fig .fv.sm{font-size:12px;font-weight:600;color:var(--ink-2);}

/* ---- 2. TONIGHT --------------------------------------------------- */
/* Full ink weight and its own band, because this is the one part of the
   card that is NOT a pregame projection - a reader must be able to tell
   at a glance what was computed hours ago from what is true right now. */
.tonight{display:grid;grid-template-columns:1fr 1fr;
 border-bottom:1px solid var(--rule);background:var(--well);}
.tcell{padding:9px 20px;}
.tcell + .tcell{border-left:1px solid var(--rule-soft);}
.tcell .tl{font-family:"IBM Plex Mono",monospace;font-size:8.5px;font-weight:600;
 letter-spacing:.12em;text-transform:uppercase;color:var(--muted);}
.tcell .tv{font-family:"IBM Plex Mono",monospace;font-size:11.5px;font-weight:600;
 color:var(--ink);margin-top:2px;line-height:1.4;}

/* ---- 3. ZONE ------------------------------------------------------ */
.zwrap{display:grid;grid-template-columns:auto 1fr;gap:14px;align-items:start;}
.zbox{border:1px solid var(--rule);background:#fbfcfb;line-height:0;}
text.zn{font-family:"IBM Plex Mono",monospace;font-size:10px;font-weight:700;
 fill:#16212b;text-anchor:middle;}
text.zn.zdim{fill:#9aa7b0;font-weight:600;}
text.badge{font-family:"IBM Plex Mono",monospace;font-size:9px;font-weight:700;
 fill:#fffffe;text-anchor:middle;}
text.axis{font-family:"IBM Plex Mono",monospace;font-size:8.5px;font-weight:600;
 fill:#77868f;letter-spacing:.08em;text-transform:uppercase;}
.plist{display:flex;flex-direction:column;gap:5px;}
.phead{font-family:"IBM Plex Mono",monospace;font-size:8.5px;font-weight:600;
 letter-spacing:.08em;text-transform:uppercase;color:var(--muted);
 padding-bottom:4px;border-bottom:1px solid var(--rule-soft);
 display:flex;justify-content:space-between;gap:8px;}
.prow{display:grid;grid-template-columns:16px 1fr auto;gap:5px 7px;
 align-items:baseline;font-family:"IBM Plex Mono",monospace;font-size:10px;
 padding-bottom:5px;border-bottom:1px solid var(--rule-soft);}
.pbadge{grid-row:span 2;width:16px;height:16px;border-radius:50%%;color:#fffffe;
 font-size:9px;font-weight:700;display:flex;align-items:center;
 justify-content:center;}
.pname{font-weight:700;color:var(--ink);}
.pmix{font-weight:700;color:var(--ink);font-variant-numeric:tabular-nums;
 text-align:right;}
.pvelo{grid-column:2;color:var(--muted);font-variant-numeric:tabular-nums;}
.pvelo::after{content:" mph";}
.ploc{grid-column:2;color:var(--ink-2);}
.pwhiff{grid-column:3;color:var(--muted);font-variant-numeric:tabular-nums;
 text-align:right;}
.pwhiff em,.ploc em{font-style:normal;font-weight:700;}
.pwhiff .hot{color:var(--hot);}
.pwhiff .dim{color:var(--muted);font-weight:600;}
.pnone{font-family:"IBM Plex Mono",monospace;font-size:10px;color:var(--muted);
 line-height:1.5;}
.zlegend{display:flex;flex-wrap:wrap;gap:4px 12px;margin-top:9px;
 font-family:"IBM Plex Mono",monospace;font-size:9.5px;color:var(--ink-2);}
.zlegend span{display:flex;align-items:center;gap:5px;}
.zsw{width:9px;height:9px;border-radius:2px;flex-shrink:0;}

/* ---- 4. THE READ -------------------------------------------------- */
.read{display:flex;flex-direction:column;gap:10px;}
.rblock{border-left:3px solid var(--rule);padding-left:11px;}
.rblock.bat{border-left-color:#4f9a3c;}
.rblock.pit{border-left-color:#3d6db8;}
.rblock .rl{font-family:"IBM Plex Mono",monospace;font-size:9px;font-weight:600;
 letter-spacing:.12em;text-transform:uppercase;color:var(--muted);
 margin-bottom:3px;}
.rblock p{margin:0;font-size:12.5px;line-height:1.55;color:var(--ink-2);}

/* ---- 5. OUTCOME --------------------------------------------------- */
.hero-head{display:flex;align-items:baseline;justify-content:space-between;gap:12px;
 margin-bottom:9px;}
.hero-lbl{font-family:"IBM Plex Mono",monospace;font-size:10px;font-weight:600;
 letter-spacing:.13em;text-transform:uppercase;color:var(--muted);}
.hero-k{display:flex;align-items:baseline;gap:8px;}
.hero-k b{font-family:"IBM Plex Mono",monospace;font-size:36px;font-weight:700;
 line-height:.9;letter-spacing:-.03em;font-variant-numeric:tabular-nums;}
.cs{font-size:12px;color:var(--ink-2);max-width:20ch;line-height:1.3;}
.anchor{display:flex;align-items:baseline;gap:9px;margin:0 0 11px;padding-bottom:10px;
 border-bottom:1px solid var(--rule-soft);}
.anchor .ttl{font-family:"IBM Plex Mono",monospace;font-size:10px;font-weight:600;
 letter-spacing:.13em;text-transform:uppercase;color:var(--muted);}
.anchor .big{font-family:"IBM Plex Mono",monospace;font-size:21px;font-weight:700;
 font-variant-numeric:tabular-nums;letter-spacing:-.02em;}
.anchor .cmp{font-family:"IBM Plex Mono",monospace;font-size:10.5px;color:var(--muted);
 font-variant-numeric:tabular-nums;}
.anchor .cmp em{font-style:normal;font-weight:700;}
.strip{display:flex;height:32px;gap:2px;}
.strip i{display:block;height:100%%;border-radius:1px;}
.strip i:first-child{border-radius:3px 1px 1px 3px;}
.strip i:last-child{border-radius:1px 3px 3px 1px;}
.strip-labels{display:flex;gap:2px;margin-top:5px;
 font-family:"IBM Plex Mono",monospace;font-size:9.5px;color:var(--ink-2);}
.strip-labels span{overflow:hidden;white-space:nowrap;font-variant-numeric:tabular-nums;}
.legend{display:flex;flex-wrap:wrap;gap:4px 14px;margin-top:10px;
 font-family:"IBM Plex Mono",monospace;font-size:10px;color:var(--ink-2);}
.legend span{display:flex;align-items:center;gap:5px;}
.sw{width:9px;height:9px;border-radius:2px;flex-shrink:0;}
.colhead{font-family:"IBM Plex Mono",monospace;font-size:9px;font-weight:600;
 letter-spacing:.09em;text-transform:uppercase;color:var(--muted);padding-bottom:5px;
 margin-bottom:3px;border-bottom:1px solid var(--rule-soft);}
.colhead>span:last-child{text-align:right;}
.dev{display:flex;flex-direction:column;gap:6px;}
.devrow{display:grid;grid-template-columns:84px 1fr 130px;align-items:center;gap:10px;}
.devrow .lab{font-family:"IBM Plex Mono",monospace;font-size:10.5px;color:var(--ink-2);
 white-space:nowrap;}
.devtrack{position:relative;height:17px;background:var(--well);border-radius:2px;}
.devtrack .zero{position:absolute;left:50%%;top:-3px;bottom:-3px;width:1px;
 background:var(--rule);z-index:1;}
.devtrack i{position:absolute;top:2px;bottom:2px;border-radius:2px;}
.devnum{font-family:"IBM Plex Mono",monospace;text-align:right;
 font-variant-numeric:tabular-nums;white-space:nowrap;line-height:1.35;}
.devnum .proj{font-size:14px;font-weight:700;color:var(--ink);display:block;}
.devnum .cmp{font-size:9.5px;color:var(--muted);display:block;}
.devnum .cmp em{font-style:normal;font-weight:700;}
.colhead.devrow>span:nth-child(2){text-align:center;}
.flagged .lab{color:var(--ink);font-weight:600;}
.foot-note{margin:7px 0 0;font-family:"IBM Plex Mono",monospace;font-size:9.5px;
 color:var(--muted);line-height:1.5;}
.hist{display:flex;border:1px solid var(--rule);margin-top:14px;}
.hist div{flex:1;padding:9px 12px;border-left:1px solid var(--rule-soft);}
.hist div:first-child{border-left:0;}
.hist .lbl{font-family:"IBM Plex Mono",monospace;font-size:9px;font-weight:600;
 letter-spacing:.1em;text-transform:uppercase;color:var(--muted);}
.hist .val{font-family:"IBM Plex Mono",monospace;font-size:17px;font-weight:700;
 margin-top:2px;font-variant-numeric:tabular-nums;}
.hist .sub{font-size:9.5px;color:var(--muted);margin-top:1px;}
.warn{margin-top:12px;padding:8px 10px;border:1px solid var(--rule);
 border-left:3px solid var(--hot);background:var(--well);
 font-family:"IBM Plex Mono",monospace;font-size:10px;color:var(--ink-2);
 line-height:1.5;}
.foot{margin-top:13px;padding-top:10px;border-top:1px solid var(--rule);
 font-family:"IBM Plex Mono",monospace;font-size:9.5px;color:var(--muted);
 line-height:1.55;}
.foot b{color:var(--ink-2);font-weight:600;}
</style></head><body>
<div class="card">
  <div class="status"><span class="live">%(state)s</span><span>Matchup Scorecard</span></div>

  <!-- 1. SEASON -->
  <div class="duel">
    <div class="who"><div class="role">At the plate</div>
      <div class="name">%(bat_name)s</div>
      <div class="hand">%(bat_hand)s</div>
      <div class="figs">%(bat_season)s</div></div>
    <div class="who"><div class="role">On the mound</div>
      <div class="name">%(pit_name)s</div>
      <div class="hand">%(pit_hand)s</div>
      <div><span class="penTag">%(tag)s</span></div>
      <div class="figs">%(pit_season)s</div></div>
  </div>

  <!-- 2. TONIGHT -->
  <div class="tonight">
    <div class="tcell"><div class="tl">Tonight</div>
      <div class="tv">%(bat_today)s</div></div>
    <div class="tcell"><div class="tl">Tonight</div>
      <div class="tv">%(pit_today)s</div></div>
  </div>

  <div class="pad">
    <!-- 3. ZONE -->
    <h2>%(zone_head)s</h2>
    <div class="zwrap">
      <div class="zbox">%(zone_svg)s</div>
      <div>
        <div class="phead"><span>What he throws, and where</span><span>share</span></div>
        <div class="plist">%(prows)s</div>
        <div class="zlegend">
          <span><i class="zsw" style="background:#1a2733"></i>Fastball</span>
          <span><i class="zsw" style="background:#a3237e"></i>Breaking</span>
          <span><i class="zsw" style="background:#b8690f"></i>Offspeed</span>
          <span><i class="zsw" style="background:#1d7a33;border-radius:50%%"></i>Damage cell</span>
          <span>&plusmn;n = whiff vs league</span>
        </div>
      </div>
    </div>
    <p class="foot-note">%(zone_note)s</p>

    <!-- 4. THE READ -->
    <h2>What to look for<span class="csrc">%(source_note)s</span></h2>
    <div class="read">
      <div class="rblock bat"><div class="rl">From the batter</div>
        <p>%(bat_read)s</p></div>
      <div class="rblock pit"><div class="rl">From the pitcher</div>
        <p>%(pit_read)s</p></div>
    </div>

    <!-- 5. OUTCOME -->
    <h2>How this plate appearance projects</h2>
    <div class="hero-head"><div class="hero-lbl">%(hero_lbl)s</div>
      <div class="hero-k">%(callout)s</div></div>
    <div class="anchor"><span class="ttl">Reaches base, any way</span>
      <span class="big">%(reach_p).1f%%</span>
      <span class="cmp">his season %(reach_s).1f%% · <em>%(reach_d)s</em>
        · league %(reach_l).1f%%</span></div>
    <div class="strip">%(strip)s</div>
    <div class="strip-labels">%(strip_labels)s</div>
    <div class="legend">
      <span><i class="sw" style="background:#c0442a"></i>Strikeout</span>
      <span><i class="sw" style="background:#00918a"></i>Ground out</span>
      <span><i class="sw" style="background:#c2891a"></i>Air out</span>
      <span><i class="sw" style="background:#3d6db8"></i>Walk</span>
      <span><i class="sw" style="background:#4f9a3c"></i>Hit</span>
      <span><i class="sw" style="background:#b23a7a"></i>Home run</span>
    </div>
    <div class="colhead devrow" style="margin-top:16px"><span>Outcome</span>
      <span>%(dev_scale)s</span><span>This matchup</span></div>
    <div class="dev">%(drows)s</div>
    <div class="hist">
      <div><div class="lbl">Faced before</div><div class="val">%(h2h)d</div>
        <div class="sub">plate appearances in 2026</div></div>
      <div><div class="lbl">Behind the batter</div><div class="val">%(bat_pitches)s</div>
        <div class="sub">pitches tracked</div></div>
      <div><div class="lbl">Behind the pitcher</div><div class="val">%(pit_pitches)s</div>
        <div class="sub">pitches tracked</div></div>
    </div>
    %(qualified)s
    <div class="foot"><b>How this is built.</b> %(bat_last)s's swing-and-contact
      surface convolved against %(pit_last)s's arsenal, walked forward as a
      12-state count chain. %(met)s <b>Level with</b> a Log5 blend of the two
      season lines on held-out data, and 1.5%% better than league average.
      Not a betting model.</div>
  </div>
</div>
<script>
  // Blank the strip labels that do not fit their own segment, MEASURED
  // rather than estimated from a character width. Without this, narrow
  // segments run their labels into the neighbouring one and the last one
  // clips mid-word ("Home ru"). Chromium runs this before --screenshot
  // fires, so the static render gets the same treatment the interactive
  // card does.
  // Measured with a Range, NOT with scrollWidth: these spans are
  // overflow:hidden, which clamps scrollWidth to clientWidth for anything
  // that fits, so `scrollWidth > clientWidth - slack` is true for every
  // label and blanks the row entirely. A Range over the text reports its
  // real width whether or not it overflows.
  //
  // The 8px slack matters too: a label that merely fits ends flush against
  // its neighbour's first character and the row reads as one run-on string
  // ("Walk 6.8Hit 19.0").
  document.querySelectorAll(".strip-labels span").forEach(function (el) {
    var range = document.createRange();
    range.selectNodeContents(el);
    if (range.getBoundingClientRect().width > el.clientWidth - 8) {
      el.textContent = "";
    }
  });
  // An empty source tag must not leave an empty bordered pill floating in
  // the heading.
  document.querySelectorAll("h2 .csrc").forEach(function (el) {
    if (!el.textContent.trim()) { el.remove(); }
  });
</script>
</body></html>
"""
