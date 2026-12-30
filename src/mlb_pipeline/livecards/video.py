"""The Zone card as a short video: the hitter's zone, then every pitch
tracing its path at once over 1.5 seconds, then the whole card held.

Video travels further on X than a still, and nobody else posts this.

HOW IT IS DRAWN. The card is the same HTML as the still, rendered once in
a headless Chrome that this module then drives over the DevTools protocol:
for each frame it sets how far along its path every pitch line is drawn
(SVG stroke-dashoffset on the paths the template marks ``data-trail``),
fades the pitch tags (``data-tag``) in at the end, and takes a
screenshot. That is ~0.1s a frame, where launching Chrome per frame - the
first version, one frame per pitch - cost ~3s each and could not have
made the 45 frames a smooth 1.5-second trace needs (account owner,
2026-09-30: "smoother, following the line over ~1.5 seconds", all pitches
at once).

Chrome runs in the same zenika/alpine-chrome container the stills use, on
the host network: new-headless Chrome only listens on 127.0.0.1, so a
published port would not reach it. It listens on a random localhost port
and is removed when the video is done.

ffmpeg comes from the imageio-ffmpeg wheel, a static build, because burrow
has no system ffmpeg and the deploy user has no sudo to install one.

Everything here is optional to the card: any failure returns None and the
post goes out with the still image, as it always did.
"""
from __future__ import annotations

import base64
import json
import socket
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

from . import render, widecard

FPS = 30
FIRST_HOLD = 0.5          # the bare zone
TRACE_SECONDS = 1.5       # every pitch drawing its path, together
TAG_SECONDS = 0.3         # the pitch names fading in
LAST_HOLD = 3.5           # the whole card, long enough to read
W, H = widecard.WIDTH, widecard.HEIGHT

# Injected into the card. Draws every trail to fraction t of its length,
# puts a baseball at the head of each pitch's line (``data-ball`` marks
# the coloured line, not its white casing) and sets the tags' opacity -
# the ball fades as the names arrive, so it never sits under a tag. A
# zero-length dash with round caps still paints a dot, so a trail at t=0
# is hidden outright.
#
# THE SPIN IS THE PITCH'S OWN. Seen from behind the plate, a spinning
# ball's visible face moves the way the spin pushes the ball - up for a
# four-seamer's backspin, down and glove-side for a curveball's topspin -
# so the seams scroll across the ball in the direction of that pitcher's
# measured break for that pitch (``data-spx/spy``, catcher's frame) at a
# speed proportional to his spin rate (``data-rpm``). Stylised: a real
# ball turns ~35 times a second, far past what 30 frames can show, so
# 2400 rpm is drawn as one seam pass every four frames. Gyro ("bullet")
# spin, which would show as the ball turning flat, needs active-spin data
# this pipeline does not have and is not drawn.
_DRIVER = """
var SVGNS = 'http://www.w3.org/2000/svg';
var SEAM_PERIOD = 28, PX_PER_FRAME_AT_2400 = 7;
window.__n = 0;
// SPEED IS RELATIVE. u runs 0..1 over the trace; each pitch covers its
// path at a rate proportional to its velocity, so the slowest pitch takes
// the whole trace and a 95 mph fastball beats a 78 mph curve home by the
// ratio of their speeds. Eased per pitch: quick out of the hand, settling
// into the zone.
var __vmin = null;
function __progress(el, u) {
  if (__vmin === null) {
    var vs = Array.prototype.map.call(document.querySelectorAll('[data-ball]'),
      function (p) { return parseFloat(p.dataset.velo || '0'); }).filter(function (v) { return v > 0; });
    __vmin = vs.length ? Math.min.apply(null, vs) : 0;
  }
  var v = parseFloat(el.dataset.velo || '0');
  var x = Math.min(1, u * ((v > 0 && __vmin > 0) ? v / __vmin : 1));
  return 1 - Math.pow(1 - x, 3);
}
function __el(name, attrs, parent) {
  var e = document.createElementNS(SVGNS, name);
  for (var k in attrs) { e.setAttribute(k, attrs[k]); }
  if (parent) { parent.appendChild(e); }
  return e;
}
function __ball(path, i) {
  if (path.__ball) { return path.__ball; }
  var svg = path.ownerSVGElement;
  var defs = svg.querySelector('defs') || __el('defs', {}, null);
  if (!defs.parentNode) { svg.insertBefore(defs, svg.firstChild); }
  var clip = __el('clipPath', {id: 'ballclip' + i}, defs);
  __el('circle', {r: 11}, clip);
  var g = __el('g', {}, svg);
  __el('circle', {r: 11, fill: '#fffffe'}, g);
  // Seams in a frame where the surface moves along +x, then turned to
  // the pitch's break direction.
  var sx = parseFloat(path.dataset.spx || '0'), sy = parseFloat(path.dataset.spy || '0');
  var angle = Math.atan2(sy, sx) * 180 / Math.PI;
  var face = __el('g', {'clip-path': 'url(#ballclip' + i + ')'}, g);
  var turned = __el('g', {transform: 'rotate(' + angle + ')'}, face);
  var scroll = __el('g', {}, turned);
  [-2, -1, 0, 1, 2].forEach(function (k) {
    var c = k * SEAM_PERIOD;
    [c - 6.5, c + 6.5].forEach(function (x, j) {
      var bow = j === 0 ? 4 : -4;
      __el('path', {d: 'M ' + x + ' -9 Q ' + (x + bow) + ' 0 ' + x + ' 9', fill: 'none',
                    stroke: '#c0392b', 'stroke-width': 1.8, 'stroke-linecap': 'round'}, scroll);
    });
  });
  __el('circle', {r: 11, fill: 'none', stroke: '#16212b', 'stroke-width': 1.8}, g);
  var rpm = parseFloat(path.dataset.rpm || '0');
  path.__ball = {g: g, scroll: scroll,
                 speed: (sx || sy) ? PX_PER_FRAME_AT_2400 * rpm / 2400 : 0};
  return path.__ball;
}
window.__frame = function (u, tags) {
  window.__n += 1;
  document.querySelectorAll('[data-ball]').forEach(function (p, i) {
    var t = __progress(p, u);
    var at = p.getPointAtLength(p.getTotalLength() * t);
    var b = __ball(p, i);
    b.g.setAttribute('transform', 'translate(' + at.x + ' ' + at.y + ')');
    var shift = (window.__n * b.speed) % SEAM_PERIOD;
    b.scroll.setAttribute('transform', 'translate(' + shift + ' 0)');
    b.g.style.opacity = t > 0 ? String(1 - tags) : '0';
  });
  document.querySelectorAll('[data-trail]').forEach(function (p) {
    var t = __progress(p, u);
    var len = p.getTotalLength();
    p.style.strokeDasharray = len + ' ' + len;
    p.style.strokeDashoffset = String(len * (1 - t));
    p.style.visibility = t > 0 ? 'visible' : 'hidden';
  });
  document.querySelectorAll('[data-tag]').forEach(function (e) {
    if (e.dataset.base === undefined) {
      e.dataset.base = getComputedStyle(e).opacity;
    }
    e.style.opacity = String(parseFloat(e.dataset.base) * tags);
  });
  return 1;
};
"""


def _ffmpeg() -> str:
    import imageio_ffmpeg                 # imported late: only videos need it
    return imageio_ffmpeg.get_ffmpeg_exe()


def timeline() -> list[tuple[float, float, float]]:
    """(trace progress u, tag opacity, seconds on screen) for each frame.
    u is linear; each pitch eases and scales it by its own speed (the
    injected __progress)."""
    step = 1.0 / FPS
    frames = [(0.0, 0.0, FIRST_HOLD)]
    n = round(TRACE_SECONDS * FPS)
    frames += [(i / n, 0.0, step) for i in range(1, n + 1)]
    m = round(TAG_SECONDS * FPS)
    frames += [(1.0, i / m, step) for i in range(1, m + 1)]
    frames[-1] = (1.0, 1.0, LAST_HOLD)
    return frames


class _DevTools:
    """Just enough of the DevTools protocol: send a command, wait for its
    reply, and wait for the page's load event."""

    def __init__(self, ws_url: str):
        from websockets.sync.client import connect
        self.ws = connect(ws_url, max_size=None, open_timeout=15)
        self.next_id = 0

    def call(self, method: str, timeout: float = 30, **params) -> dict:
        self.next_id += 1
        my_id = self.next_id
        self.ws.send(json.dumps({"id": my_id, "method": method, "params": params}))
        deadline = time.monotonic() + timeout
        while True:
            msg = json.loads(self.ws.recv(timeout=max(0.1, deadline - time.monotonic())))
            if msg.get("id") == my_id:
                if "error" in msg:
                    raise RuntimeError("%s: %s" % (method, msg["error"]))
                return msg.get("result") or {}

    def wait_event(self, method: str, timeout: float = 30) -> None:
        deadline = time.monotonic() + timeout
        while True:
            msg = json.loads(self.ws.recv(timeout=max(0.1, deadline - time.monotonic())))
            if msg.get("method") == method:
                return

    def close(self) -> None:
        self.ws.close()


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _start_chrome(work_dir: Path) -> tuple[str, int]:
    port = _free_port()
    cid = subprocess.run(
        ["docker", "run", "-d", "--rm", "--network", "host",
         "-v", "%s:/data" % Path(work_dir).resolve(), render.CHROME_IMAGE,
         "--no-sandbox", "--headless", "--disable-gpu", "--hide-scrollbars",
         "--remote-debugging-port=%d" % port, "--force-device-scale-factor=1",
         # No --default-background-color: it is a "headless command", and
         # Chrome refuses those with remote debugging ("Headless commands
         # are not compatible with remote debugging") - the card paints its
         # own background anyway.
         "--window-size=%d,%d" % (W, H), "about:blank"],
        check=True, capture_output=True, text=True, timeout=60).stdout.strip()
    deadline = time.monotonic() + 20
    while True:
        try:
            with urllib.request.urlopen("http://127.0.0.1:%d/json/version" % port, timeout=2):
                return cid, port
        except OSError:
            if time.monotonic() > deadline:
                subprocess.run(["docker", "rm", "-f", cid], capture_output=True)
                raise RuntimeError("chrome did not open its DevTools port")
            time.sleep(0.3)


def capture(html: str, work_dir: Path, stem: str) -> list[tuple[Path, float]]:
    """Render the card once and screenshot every frame of the timeline."""
    work_dir = Path(work_dir)
    page = work_dir / (stem + ".html")
    page.write_text(html.replace("</body>", "<script>%s</script></body>" % _DRIVER),
                    encoding="utf-8")
    cid, port = _start_chrome(work_dir)
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/json/list" % port, timeout=5) as r:
            target = next(t for t in json.loads(r.read()) if t.get("type") == "page")
        dt = _DevTools(target["webSocketDebuggerUrl"])
        try:
            dt.call("Page.enable")
            dt.call("Page.navigate", url="file:///data/%s" % page.name)
            dt.wait_event("Page.loadEventFired")
            # The faces are embedded @font-face data; wait for them, then
            # once more for the name-fitting script that runs on them.
            dt.call("Runtime.evaluate", expression="document.fonts.ready.then(() => 1)",
                    awaitPromise=True)
            dt.call("Runtime.evaluate", expression="typeof fitNames === 'function' && fitNames()")
            frames = []
            for i, (t, tags, hold) in enumerate(timeline()):
                dt.call("Runtime.evaluate", expression="window.__frame(%.4f, %.3f)" % (t, tags))
                # JPEG at high quality and optimizeForSpeed: the frames
                # are re-encoded to H.264 anyway, and PNG doubled the time.
                shot = dt.call("Page.captureScreenshot", format="jpeg", quality=92,
                               optimizeForSpeed=True)
                path = work_dir / ("%s_f%03d.jpg" % (stem, i))
                path.write_bytes(base64.b64decode(shot["data"]))
                frames.append((path, hold))
            return frames
        finally:
            dt.close()
    finally:
        subprocess.run(["docker", "rm", "-f", cid], capture_output=True, timeout=30)


def build(bundle: dict, batter_id: int, pitcher_id: int, tto: int, state: str,
          fonts_css: str, work_dir: Path, stem: str, **card_kw) -> Path | None:
    """Render and encode; the MP4's path, or None if anything failed."""
    frames: list[tuple[Path, float]] = []
    try:
        html = widecard.build_html(bundle, batter_id, pitcher_id, tto, state, fonts_css,
                                   **card_kw)
        frames = capture(html, work_dir, stem)
        return encode(frames, Path(work_dir) / (stem + ".mp4"))
    except Exception:                                     # noqa: BLE001
        return None
    finally:
        for path, _ in frames:
            path.unlink(missing_ok=True)


def encode(frames: list[tuple[Path, float]], out: Path) -> Path | None:
    """Join (frame, seconds) pairs into an H.264 MP4 X accepts."""
    if not frames:
        return None
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as lst:
        for png, hold in frames:
            lst.write("file '%s'\nduration %.4f\n" % (Path(png).resolve(), hold))
        # The concat demuxer ignores the last duration unless the last
        # file is listed again.
        lst.write("file '%s'\n" % Path(frames[-1][0]).resolve())
    cmd = [_ffmpeg(), "-y", "-loglevel", "error", "-f", "concat", "-safe", "0",
           "-i", lst.name,
           "-vf", "fps=%d,scale=%d:%d,format=yuv420p" % (FPS, W, H),
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
           "-movflags", "+faststart", str(out)]
    try:
        subprocess.run(cmd, check=True, timeout=120)
    finally:
        Path(lst.name).unlink(missing_ok=True)
    return out if out.exists() and out.stat().st_size > 0 else None
