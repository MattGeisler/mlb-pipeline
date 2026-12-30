"""The pregame post: three matchups to watch, an hour before first pitch.

One post, three cards, when fans are scrolling before the game - and it
opens the game's thread, so the live cards reply under it (xthread).

THE THREE are the night's biggest plans: each starter against the
opposing lineup, scored by how far the hitter whiffs above league where
the pitcher's plan pitch lands (comment.pick / whiff_edge), at most two
per starter so both sides show. Lineups post a few hours before a
postseason game; when they are not out yet, the hitters with the most
plate appearances stand in. A thin matchup (widecard.thin_reason) never
qualifies. The starters come from the feed's probable pitchers; with none
named, there is no pregame post.
"""
from __future__ import annotations

import json
import urllib.request
from pathlib import Path

from . import comment, render, widecard, xpost, xthread

COUNT = 3
PER_STARTER = 2


def fetch_feed(game_pk: int) -> dict:
    from .watch import FEED_URL
    url = FEED_URL % game_pk
    req = urllib.request.Request(url, headers={"User-Agent": "mlb-pipeline/livecards"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read())


def _lineup(feed: dict, side: str, bundle: dict, team_id) -> list[int]:
    order = (((feed.get("liveData") or {}).get("boxscore") or {}).get("teams") or {}) \
        .get(side, {}).get("battingOrder") or []
    if order:
        return [int(b) for b in order]
    hitters = [v for v in bundle["batters"].values() if v.get("team") == team_id]
    return [int(v["id"]) for v in sorted(hitters, key=lambda v: -v.get("pa", 0))[:9]]


def pick_matchups(bundle: dict, feed: dict) -> list[dict]:
    game = feed.get("gameData") or {}
    probable = game.get("probablePitchers") or {}
    teams = game.get("teams") or {}
    candidates = []
    for pitch_side, bat_side in (("home", "away"), ("away", "home")):
        starter = (probable.get(pitch_side) or {}).get("id")
        if not starter or str(starter) not in bundle["pitchers"]:
            continue
        for batter in _lineup(feed, bat_side, bundle, (teams.get(bat_side) or {}).get("id")):
            key = "%d_%d" % (batter, starter)
            if key not in bundle["cards"] or widecard.thin_reason(bundle, batter, starter):
                continue
            proj = dict(zip(render.OUTCOMES, bundle["cards"][key]["t"]["1"]))
            plan, look = comment.pick(render.matchup_payload(bundle, batter, starter, 1, proj))
            edge = comment.whiff_edge(plan)
            # The live advice's bars (2026-10-11): a real edge, never
            # middle-middle, never where this hitter also does damage.
            if (edge is None or edge < comment.ADVICE_MIN_WHIFF_EDGE
                    or plan.get("cell") == comment.MIDDLE_CELL
                    or (comment.xba_edge(plan) or 0) >= comment.EXPECT_MIN_XBA_EDGE):
                continue
            candidates.append({"batter": batter, "pitcher": starter, "edge": edge,
                               "plan": plan, "look": look})
    chosen, per = [], {}
    for c in sorted(candidates, key=lambda c: -c["edge"]):
        if per.get(c["pitcher"], 0) >= PER_STARTER:
            continue
        chosen.append(c)
        per[c["pitcher"]] = per.get(c["pitcher"], 0) + 1
        if len(chosen) == COUNT:
            break
    return chosen


def closing_line() -> str:
    """What the pregame post promises about the live cards - which has to
    match what the watcher will actually do. "Live cards every at-bat" went
    out on 2026-10-04 (ATL@LAD) a day after posting had switched to
    high-leverage at-bats only."""
    from .. import config
    if config.CARDS_X_THREAD:
        return "Live cards in this thread 🧵"
    if config.CARDS_X_SELECT == "leverage":
        return "Live cards for the high-leverage at-bats ⚡"
    if config.CARDS_X_SELECT == "key":
        return "Live cards for the key at-bats ⚡"
    return "Live cards every at-bat ⚾"


def post_text(bundle: dict, feed: dict, picks: list[dict], series: str
              ) -> tuple[str, list[dict]]:
    """(text, the picks it names). Matchups are dropped from the end until
    the text fits, and the header counts what is left; the caller attaches
    a card only for a matchup the text names. The first version always said
    "3 matchups" and attached all three cards while naming two."""
    teams = (feed.get("gameData") or {}).get("teams") or {}
    away = (teams.get("away") or {}).get("abbreviation", "")
    home = (teams.get("home") or {}).get("abbreviation", "")
    names = [bundle["batters"][str(c["batter"])]["name"] for c in picks]
    lasts = [comment._last(n) for n in names]
    lines = []
    for c, full, last in zip(picks, names, lasts):
        # "S. Jones" when two of tonight's three share a last name.
        b = ("%s. %s" % (full[0], last)) if lasts.count(last) > 1 else last
        p = comment._last(bundle["pitchers"][str(c["pitcher"])]["name"])
        there = c["plan"]["batter_there"]
        # With the league beside it: "whiffs 18.2%" alone said nothing.
        lines.append("• %s vs %s: %s %s (whiffs %s, lg %s)" % (
            b, p, comment._pitch(c["plan"]["pitch"]), c["plan"]["location"],
            comment._pct(there["his_whiff_pct_per_swing"]),
            comment._pct(there["league_whiff_pct_per_swing"])))
    tail = closing_line()

    def compose(n):
        head = ("%d matchup%s to watch · %s @ %s" % (n, "" if n == 1 else "s", away, home)
                + (" · %s" % series if series else ""))
        return head + "\n\n" + "\n".join(lines[:n]) + "\n\n" + tail

    n = len(lines)
    while n > 1 and len(compose(n)) > widecard.POST_MAX_CHARS:
        n -= 1
    return compose(n), picks[:n]


def run(game_pk: int, bundle_path: Path, work_dir: Path, fonts_css: str,
        log=print) -> str | None:
    """Post the pregame cards and open the thread with them; the post's URL,
    or None when there was nothing to post. Raises on an X failure."""
    state = xthread.load(game_pk)
    if state.get("root"):
        log("[pregame] thread already open; nothing to do")
        return None
    bundle = json.loads(Path(bundle_path).read_text())
    feed = fetch_feed(game_pk)
    picks = pick_matchups(bundle, feed)
    if not picks:
        log("[pregame] no probable starters or no qualifying matchups; skipped")
        return None
    game = (feed.get("gameData") or {}).get("game") or {}
    text, picks = post_text(bundle, feed, picks, xthread.series_label(game_pk, game.get("type")))
    teams = (feed.get("gameData") or {}).get("teams") or {}
    situation = "%s @ %s · pregame" % ((teams.get("away") or {}).get("abbreviation", ""),
                                       (teams.get("home") or {}).get("abbreviation", ""))
    pngs = []
    for c in picks:
        html = widecard.build_html(bundle, c["batter"], c["pitcher"], 1, "Tonight",
                                   fonts_css, situation=situation, meetings=[])
        pngs.append(render.to_png(html, work_dir, "pregame_%d_%d_%d" % (
            game_pk, c["batter"], c["pitcher"]), width=widecard.WIDTH,
            height=widecard.HEIGHT, trim=False))
    url = xpost.post(text, pngs=pngs)
    state.update(root=xpost.post_id(url), last=xpost.post_id(url), pregame=url)
    xthread.save(game_pk, state)
    log("[pregame] posted %s" % url)
    return url
