"""DUE UP: one post in the break between half-innings (account owner,
2026-10-06).

At the third out, the three hitters due up in the next half against the
pitcher who will face them, each with the ONE thing that matters most in
his at-bat, and the matchup to watch marked and attached as its card:

    Due up vs Sale · Bot 7th · ATL 2 – LAD 3

    👀 Ohtani: whiffs 41.2% on the slider low and away (lg 30.1%)
    • Betts, tying run: .412 xBA on the 4-seam up over the middle (lg .330)
    • Freeman

    #Dodgers

WHY A BREAK POST. An at-bat card has to beat a pitch; this has the whole
break.

THE ONE THING per hitter is the larger, RELATIVE to league, of the two
edges the card already computes (comment.pick): the pitcher's PLAN (the
pitch he throws often into a spot where this hitter whiffs more than the
league) and the hitter's LOOK (the pitch thrown often into a spot where his
expected average beats the league's). Relative, because the two are in
different units: 41% against 30% and .412 against .330 are both about a
third over league. A hitter with neither, or too thin a sample to say
(widecard.thin_reason), is named with nothing after him - he is still due
up. The matchup to watch is the largest edge of the three.

THE STAKES are arithmetic, not judgement, and only from the 7th (the same
line comment.game_goals draws): with the bases empty to start a half, the
k-th hitter up is his side's k-th run if everyone ahead of him reaches, so
he is the tying run when his side trails by k and the go-ahead run when it
trails by k - 1.

All of it is computed here; no model writes a word of it.

CUT BACK 2026-10-11, after a week of them repeated themselves. So now: the
7th inning on, in a game within CLOSE_RUNS; an edge only when it clears the
bar the at-bat advice uses (comment.ADVICE_MIN_*); a line already posted in
this game is not posted again; and a leadoff hitter whose own card is about
to go out is not the matchup to watch.
"""
from __future__ import annotations

from . import comment, render, widecard

# Due-up posts start here, and only while the game is within CLOSE_RUNS.
FIRST_INNING = 7
CLOSE_RUNS = 3
STAKES_INNING = 7
POSTSEASON = {"F", "D", "L", "W"}


def next_half(half: str, inning: int) -> tuple[str, int]:
    """The half-inning after ``half`` of ``inning`` ("top"/"bottom")."""
    return ("bottom", inning) if half == "top" else ("top", inning + 1)


def skip_reason(half: str, inning: int, away: int, home: int) -> str | None:
    """Why the coming half gets no post, or None. ``half``/``inning`` are
    the half about to START; the score is as it stands at the third out."""
    if half == "bottom" and inning >= 9 and home > away:
        return "game over"
    if inning < FIRST_INNING:
        return "before the %s" % _ordinal(FIRST_INNING)
    if abs(away - home) > CLOSE_RUNS:
        return "not close (%d-%d)" % (away, home)
    return None


def _ordinal(n: int) -> str:
    return "%d%s" % (n, "th" if 10 <= n % 100 <= 20 else
                     {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th"))


def stakes(k: int, deficit: int, inning: int) -> str | None:
    """"tying run" / "go-ahead run" for the k-th hitter (1-based) of a half
    starting with the bases empty, his side trailing by ``deficit``."""
    if inning < STAKES_INNING:
        return None
    if deficit == k:
        return "tying run"
    if deficit == k - 1:
        return "go-ahead run"
    return None


def _lift(mine, league) -> float | None:
    if mine is None or not league:
        return None
    return (mine - league) / league


def key_fact(bundle: dict, batter: int, pitcher: int, tto: int) -> dict | None:
    """The one thing in this matchup: {"kind": "plan"|"look", "text",
    "lift"}, or None when the card has no story to tell."""
    key = "%d_%d" % (batter, pitcher)
    card = bundle["cards"].get(key)
    if not card or widecard.thin_reason(bundle, batter, pitcher):
        return None
    proj = dict(zip(render.OUTCOMES, card["t"][str(min(max(tto, 1), 3))]))
    plan, look = comment.pick(render.matchup_payload(bundle, batter, pitcher, tto, proj))
    # The at-bat advice's bars, not pick()'s: "whiffs 13.6% (lg 11.3%)" is noise.
    if (comment.whiff_edge(plan) or 0) < comment.ADVICE_MIN_WHIFF_EDGE:
        plan = None
    if (comment.xba_edge(look) or 0) < comment.ADVICE_MIN_XBA_EDGE:
        look = None
    options = []
    if plan:
        there = plan["batter_there"]
        lift = _lift(there.get("his_whiff_pct_per_swing"),
                     there.get("league_whiff_pct_per_swing"))
        if lift is not None:
            options.append({"kind": "plan", "lift": lift, "text": (
                "whiffs %.1f%% on the %s %s (lg %.1f%%)" % (
                    there["his_whiff_pct_per_swing"], comment._pitch(plan["pitch"]),
                    plan["location"], there["league_whiff_pct_per_swing"]))})
    if look:
        there = look["batter_there"]
        lift = _lift(there.get("his_xba_on_contact"), there.get("league_xba_on_contact"))
        if lift is not None:
            options.append({"kind": "look", "lift": lift, "text": (
                "%s xBA on the %s %s (lg %s)" % (
                    comment._avg(there["his_xba_on_contact"]), comment._pitch(look["pitch"]),
                    look["location"], comment._avg(there["league_xba_on_contact"])))})
    return max(options, key=lambda o: o["lift"], default=None)


def lines_for(bundle: dict, hitters: list[int], pitcher: int, tto: dict,
              deficit: int, inning: int, names: dict | None = None,
              posted=(), not_watch=()) -> tuple[list[dict], int | None]:
    """One entry per hitter due up, and the index of the matchup to watch
    (the largest edge), or None when no hitter has one. ``names`` (id ->
    full name, from the feed) covers a hitter the bundle has no row for -
    a September call-up, say - who is still due up. A fact whose text is in
    ``posted`` (this game's earlier due-up lines) is left off, and a hitter
    in ``not_watch`` (one whose own card is about to post) is never the
    matchup to watch."""
    out, fulls = [], []
    for k, batter in enumerate(hitters, start=1):
        b = bundle["batters"].get(str(batter)) or {}
        full = b.get("name") or (names or {}).get(batter) or ""
        fulls.append(full)
        fact = key_fact(bundle, batter, pitcher, tto.get(batter, 1))
        if fact and fact["text"] in posted:
            fact = None
        out.append({"batter": batter, "name": comment._last(full) or "?",
                    "stakes": stakes(k, deficit, inning), "fact": fact})
    # "C. Montgomery" when two of the three share a last name (CWS, 2026).
    lasts = [e["name"] for e in out]
    for e, full in zip(out, fulls):
        if lasts.count(e["name"]) > 1 and full:
            e["name"] = "%s. %s" % (full[0], e["name"])
    scored = [(e["fact"]["lift"], i) for i, e in enumerate(out)
              if e["fact"] and e["batter"] not in not_watch]
    return out, (max(scored)[1] if scored else None)


def compose(entries: list[dict], watch: int | None, pitcher_name: str, half: str,
            inning: int, away_abbr: str, away: int, home_abbr: str, home: int,
            tag: str = "", max_chars: int = widecard.POST_MAX_CHARS) -> str:
    """The post. Over the limit, the league figures go first, then the
    facts of the hitters furthest from the plate (the in-the-hole hitter's
    first) - the leadoff man's is the one most sure to matter - and the
    watched matchup's last of all."""
    head = "Due up vs %s · %s %s · %s %d – %s %d" % (
        comment._last(pitcher_name), "Top" if half == "top" else "Bot", _ordinal(inning),
        away_abbr, away, home_abbr, home)

    def line(i, e, kept, league):
        name = e["name"] + (", %s" % e["stakes"] if e["stakes"] else "")
        mark = "👀" if i == watch else "•"
        text = (e["fact"] or {}).get("text") if i in kept else None
        if text and not league:
            text = text.rsplit(" (lg ", 1)[0]
        return "%s %s%s" % (mark, name, ": %s" % text if text else "")

    def build(kept, league):
        body = "\n".join(line(i, e, kept, league) for i, e in enumerate(entries))
        return head + "\n\n" + body + ("\n\n" + tag if tag else "")

    drop = [i for i in reversed(range(len(entries))) if i != watch]
    drop += [watch] if watch is not None else []
    kept = set(range(len(entries)))
    attempts = [(set(kept), True)]
    for i in drop:
        attempts.append((set(kept), False))
        kept.discard(i)
    attempts.append((set(), False))
    for kept, league in attempts:
        text = build(kept, league)
        if len(text) <= max_chars:
            return text
    return text[:max_chars]
