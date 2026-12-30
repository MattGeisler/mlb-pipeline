"""One X thread per game, and which at-bats are worth a post in it.

WHY THIS EXISTS. On 2026-09-30 the account posted every at-bat from both
sides, which floods a timeline. Every reply in a thread still counts as a
post, so a thread alone does not reduce volume. Both halves live here:

- THE THREAD. The game opens with one post ("Live: BOS @ NYY · Wild Card
  Series · Game 3"), and every card after it is a reply to the one before.
  Followers see one item in their timeline; the thread is the place to
  send people. Its ids are kept in a small JSON file beside the bundle, so
  a restarted watcher carries on the same thread rather than opening a
  second one.
- THE SELECTION. A card goes to X only when the at-bat has a reason to
  matter (see ``reasons``), and never more than MAX_POSTS_PER_GAME, paced
  by inning so the late innings - where the close games are decided -
  still have room. Every card still goes to the phone over ntfy.

What each posted card expected (the plan pitch and the pitch the hitter
was looking for, with their grid cells) is recorded too, for the postgame
recap to check against what was actually thrown.
"""
from __future__ import annotations

import json
import math
import os
import urllib.request
from pathlib import Path

from .. import config

# 0 = no cap.
# Twelve a game since posts are chosen by leverage (10 on 2026-10-03, 12
# from 10-04): a wild game can have twenty high-leverage at-bats. A card
# replaced after a pitching change no longer counts (Watcher._thread_post
# deletes it), which is what spent four of SD@MIL's ten on 2026-10-04.
# Paced by inning (budget).
MAX_POSTS_PER_GAME = int(os.environ.get("MLB_CARDS_X_MAX_POSTS", "12"))

_hour_lock = __import__("threading").Lock()
_hour_posts: list[float] = []


def hourly_slot(now: float | None = None) -> bool:
    """Claim one of config.CARDS_X_MAX_PER_HOUR account-wide posts in the
    rolling hour; False when the hour is full. Shared by every watcher
    thread in the process (cards daily runs them all in one)."""
    import time
    now = time.time() if now is None else now
    with _hour_lock:
        while _hour_posts and now - _hour_posts[0] > 3600:
            _hour_posts.pop(0)
        if config.CARDS_X_MAX_PER_HOUR > 0 and len(_hour_posts) >= config.CARDS_X_MAX_PER_HOUR:
            return False
        _hour_posts.append(now)
        return True
# From this inning a one-run, two-run or three-run game is "close".
LATE_INNING = 7
CLOSE_RUNS = 3
# A plan this many whiff points over league is worth posting on its own.
BIG_PLAN_EDGE = 8.0

SERIES = {"F": "Wild Card Series", "D": "Division Series",
          "L": "League Championship Series", "W": "World Series"}


# ---- state ------------------------------------------------------------------

def state_path(game_pk: int) -> Path:
    return Path(config.CARDS_ROOT) / ("x_thread_%d.json" % game_pk)


def load(game_pk: int) -> dict:
    path = state_path(game_pk)
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    return {"root": None, "last": None, "posts": []}


def save(game_pk: int, state: dict) -> None:
    path = state_path(game_pk)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state), encoding="utf-8")
    os.replace(tmp, path)


# ---- selection -----------------------------------------------------------------

def budget(inning: int | None) -> int:
    """How many posts the game may have used by this inning, rising in step
    with the innings so the 8th and 9th keep a share: with the cap at 12,
    3 by the 1st, 8 by the 5th, 11 by the 7th, all 12 from the 8th.

    The pacing before 2026-10-04 (2 + 1.5 an inning) allowed the whole cap
    by the 6th, and SD@MIL held four leverage-2.1-to-2.5 at-bats in the 7th
    and 8th - Turang against Mason Miller among them - because the 7th had
    already spent the night's posts. Leverage peaks late; the budget should
    too."""
    if MAX_POSTS_PER_GAME <= 0:
        return 10 ** 6
    innings = min(max(inning or 1, 1), 9)
    return min(MAX_POSTS_PER_GAME, math.ceil(MAX_POSTS_PER_GAME * innings / 9) + 1)


def reasons(feed: dict, *, idx: int, tto: int, starter: bool,
            plan_edge: float | None) -> list[str]:
    """Why this at-bat is worth a public post, or [] when it is not."""
    live = feed.get("liveData") or {}
    line = live.get("linescore") or {}
    about = ((live.get("plays") or {}).get("currentPlay") or {}).get("about") or {}
    inning = about.get("inning") or line.get("currentInning") or 0
    runs = line.get("teams") or {}
    diff = abs(((runs.get("away") or {}).get("runs") or 0)
               - ((runs.get("home") or {}).get("runs") or 0))
    offense = line.get("offense") or {}

    why = []
    if idx == 0:
        why.append("first at-bat")
    if offense.get("second") or offense.get("third"):
        why.append("runners in scoring position")
    if inning >= LATE_INNING and diff <= CLOSE_RUNS:
        why.append("late and close")
    if starter and tto >= 3:
        why.append("3rd look at the starter")
    if plan_edge is not None and plan_edge >= BIG_PLAN_EDGE:
        why.append("big plan edge")
    return why


# ---- featured: the few at-bats that also go out at the top level ----------------

# Most-telling first: the reason a featured post leads with.
FEATURE_ORDER = ("late and close", "3rd look at the starter", "big plan edge",
                 "runners in scoring position")
MAX_FEATURED_PER_GAME = int(os.environ.get("MLB_CARDS_X_MAX_FEATURED", "8"))
# At-bats between featured posts, so two in a row cannot crowd a timeline -
# waived late and close, where consecutive at-bats are the story.
FEATURE_GAP = 3


def featured(feed: dict, why: list[str], idx: int, inning: int | None,
             state: dict) -> str | None:
    """The reason this at-bat also goes out at the top level, or None.

    "A few impactful at-bats" (account owner, 2026-10-03), so it is held
    to a pace: at most MAX_FEATURED_PER_GAME, no more than one per inning
    plus one by any inning (a busy 1st cannot spend the night's), and
    FEATURE_GAP at-bats apart unless late and close. Runners in scoring
    position alone counts only in a game within CLOSE_RUNS - in a rout it
    is most at-bats and tells no one anything.
    """
    line = (feed.get("liveData") or {}).get("linescore") or {}
    runs = line.get("teams") or {}
    diff = abs(((runs.get("away") or {}).get("runs") or 0)
               - ((runs.get("home") or {}).get("runs") or 0))
    reasons = [r for r in FEATURE_ORDER if r in why
               and (r != "runners in scoring position" or diff <= CLOSE_RUNS)]
    if not reasons:
        return None
    done = state.get("featured") or []
    if len(done) >= min(MAX_FEATURED_PER_GAME, 1 + max(inning or 1, 1)):
        return None
    if done and reasons[0] != "late and close" and idx - done[-1]["idx"] < FEATURE_GAP:
        return None
    return reasons[0]


# One hashtag, the club's plain nickname, on top-level posts only (featured
# and called-it). Never in the thread cards, where it would repeat seventy
# times a night. Plain nicknames on purpose (2026-10-06, account owner):
# the curated fan tags (#RepBX, #ForTheA, ...) were written from memory and
# never checked against what each club uses; the nickname is certain.
CLUB_TAGS = {108: "#Angels", 109: "#Dbacks", 110: "#Orioles", 111: "#RedSox",
             112: "#Cubs", 113: "#Reds", 114: "#Guardians", 115: "#Rockies",
             116: "#Tigers", 117: "#Astros", 118: "#Royals", 119: "#Dodgers",
             120: "#Nationals", 121: "#Mets", 133: "#Athletics", 134: "#Pirates",
             135: "#Padres", 136: "#Mariners", 137: "#SFGiants", 138: "#STLCards",
             139: "#Rays", 140: "#Rangers", 141: "#BlueJays", 142: "#MNTwins",
             143: "#Phillies", 144: "#Braves", 145: "#WhiteSox", 146: "#Marlins",
             147: "#Yankees", 158: "#Brewers"}


def team_tag(*team_ids) -> str:
    """The first of these clubs with a tag that the account posts for -
    with all of MLB posting (config.CARDS_ALL_GAMES), any club; callers
    pass the batter's club first."""
    for tid in team_ids:
        if not (config.CARDS_ALL_GAMES or tid in config.CARDS_TWEET_TEAM_IDS):
            continue
        if tid in CLUB_TAGS:
            return CLUB_TAGS[tid]
    return ""


def feature_label(reason: str, pitcher: str) -> str:
    """What a fan reads in place of the selection reason. The reasons are
    the code's own names; "big plan edge" went out verbatim on 2026-10-03
    and meant nothing to anyone."""
    return {"3rd look at the starter": "3rd time facing %s" % pitcher,
            "big plan edge": "the matchup to watch"}.get(reason, reason)


def edge_line(pitcher: str, batter: str, plan: dict | None) -> str | None:
    """The fact behind "the matchup to watch": the pitcher's plan pitch, its
    spot, and this hitter's whiff rate there against the league's. Without
    it the featured post promised an edge and then never said what it was."""
    from . import comment
    there = (plan or {}).get("batter_there") or {}
    w, lw = there.get("his_whiff_pct_per_swing"), there.get("league_whiff_pct_per_swing")
    if not plan or w is None or lw is None:
        return None
    return "%s's %s %s: %s whiffs %d%% there (lg %d%%)" % (
        pitcher, comment._pitch(plan["pitch"]), plan.get("location") or "", batter,
        round(w), round(lw))


def feature_text(reason: str, batter: str, pitcher: str, read: str, tag: str = "",
                 plan: dict | None = None) -> str:
    """The featured post's own words, names first: in a feed the first line
    is all most people read, and the names are what fans search. Then a
    fan-facing reason (feature_label), the line that backs it - the edge
    itself for "the matchup to watch", otherwise the read's first line - and
    the club tag. Different from the thread post's text by construction,
    which X's duplicate check needs."""
    lead = (edge_line(pitcher, batter, plan) if reason == "big plan edge" else None) \
        or (read.splitlines()[0] if read else "")
    text = "%s vs %s \u00b7 %s\n%s" % (batter, pitcher, feature_label(reason, pitcher), lead)
    return (text + ("\n" + tag if tag else ""))[:280]


# ---- called it: a quote when the card's chase pitch got the strikeout ------------

MAX_CALLED_PER_GAME = int(os.environ.get("MLB_CARDS_X_MAX_CALLED", "4"))


# ---- big moments: quote the card when its at-bat ends in one ------------------

# A quote posted the moment it happens catches that.
MAX_MOMENTS_PER_GAME = int(os.environ.get("MLB_CARDS_X_MAX_MOMENTS", "6"))
_RUNS = {1: "solo", 2: "2-run", 3: "3-run", 4: "grand slam"}


def moment(play: dict, before: tuple[int, int] | None) -> str | None:
    """"homer", "go-ahead" or "tie" for a finished play, else None.
    ``before`` is (away, home) runs entering the play; the play's own result
    carries the score after it."""
    result = play.get("result") or {}
    if result.get("eventType") == "home_run":
        return "homer"
    if before is None:
        return None
    after = (result.get("awayScore"), result.get("homeScore"))
    if None in after or after == before:
        return None
    batting_home = (play.get("about") or {}).get("halfInning") == "bottom"
    lead_before = (before[1] - before[0]) if batting_home else (before[0] - before[1])
    lead_after = (after[1] - after[0]) if batting_home else (after[0] - after[1])
    if lead_before <= 0 < lead_after:
        return "go-ahead"
    if lead_before < 0 == lead_after:
        return "tie"
    return None


# WHAT A PLAY WAS, in words a fan uses (StatsAPI result.eventType). The
# model-written versions these replaced (2026-10-11) said "Lowe fielded a
# sinker" for a fielder's choice, "Murakami walked off Messick" for a
# bases-loaded walk in the 3rd, and misspelled "Antonacci". Anything not
# listed is said by StatsAPI's own event name.
EVENT_VERBS = {
    "single": "singles", "double": "doubles", "triple": "triples",
    "walk": "walks", "intent_walk": "is walked intentionally",
    "hit_by_pitch": "is hit by a pitch", "sac_fly": "hits a sacrifice fly",
    "sac_bunt": "lays down a sacrifice bunt", "field_out": "drives in a run with an out",
    "force_out": "drives in a run on a force out",
    "fielders_choice": "reaches on a fielder's choice",
    "fielders_choice_out": "drives in a run on a fielder's choice",
    "field_error": "reaches on an error",
    "grounded_into_double_play": "drives in a run on a double play",
    "double_play": "drives in a run on a double play",
    "catcher_interf": "reaches on catcher's interference",
}
# Only a ball he hit can be "the pitch he was hunting".
HIT_EVENTS = ("single", "double", "triple", "home_run")


def said(text: str | None, phrase: str) -> bool:
    """Whether the posted text said ``phrase`` - the only test of what "the
    card had". A Called It went out on 2026-10-08 for a chase pitch the
    post never named (it told Megill to work the 4-seam middle-middle)."""
    return bool(text) and phrase.lower() in " ".join(text.split()).lower()


def score_line(away: str, a, home: str, h) -> str:
    """"CWS 0 – CLE 2", the order and dash every card's header uses."""
    return "%s %s – %s %s" % (away, a, home, h)


def moment_text(kind: str, play: dict, entry: dict, batter: str, pitcher: str,
                away: str, home: str, tag: str = "") -> str | None:
    """What happened, the score, and the card - only when the post itself
    can be quoted as right. Built from the play log, never by a model.

    A home run always gets a post (with the pitch it came on); a hit that
    ties the game or takes the lead only when it came on the pitch the
    post told the hitter to hunt. Otherwise None: the account does not
    announce its own misses ("Card flagged it as pitcher's edge")."""
    from . import comment
    result = play.get("result") or {}
    about = play.get("about") or {}
    batting = home if about.get("halfInning") == "bottom" else away
    score = score_line(away, result.get("awayScore"), home, result.get("homeScore"))
    event = result.get("eventType") or ""
    if kind == "homer":
        rbi = result.get("rbi") or 1
        what = "%s hits a %s off %s. %s." % (
            batter, "grand slam" if rbi == 4 else _RUNS.get(rbi, "solo") + " homer", pitcher, score)
    else:
        verb = EVENT_VERBS.get(event) or "with a %s" % (result.get("event") or "hit").lower()
        walk_off = (kind == "go-ahead" and about.get("halfInning") == "bottom"
                    and (about.get("inning") or 0) >= 9)
        outcome = ("walks it off" if walk_off else
                   "takes the lead" if kind == "go-ahead" else "ties it")
        what = "%s %s off %s and %s %s. %s." % (batter, verb, pitcher, batting, outcome, score)
    pitches = [e for e in play.get("playEvents") or [] if e.get("isPitch")]
    last = ((pitches[-1].get("details") or {}).get("type") or {}) if pitches else {}
    code, name = last.get("code"), (last.get("description") or "").lower()
    look = entry.get("look") or {}
    hunted = "hunt the %s %s" % (comment._pitch(look.get("pitch") or ""), look.get("location") or "")
    if (code and code == look.get("type") and event in HIT_EVENTS
            and said(entry.get("text"), hunted)):
        tie = "The card had him hunting the %s %s. That's the pitch he hit." % (
            comment._pitch(look["pitch"]), look.get("location") or "")
    elif kind == "homer":
        tie = "It came on a %s." % name if name else ""
    else:
        return None
    text = " ".join(what.split()) + ("\n" + " ".join(tie.split()) if tie else "")
    return (text + ("\n" + tag if tag else ""))[:280]


def called_text(batter: str, pitcher: str, chase: dict, tag: str = "",
                posted: str | None = None) -> str | None:
    """Only what happened and what the post said, both checkable: the pitch
    and spot the post named, then the strikeout on that pitch. None when
    the posted text never named that pitch there."""
    from . import comment
    pitch = comment._pitch(chase["pitch"])
    if not said(posted, "%s %s" % (pitch, chase.get("location") or "")):
        return None
    text = ("Called it. The card had %s chasing with the %s %s.\n%s struck out on the %s."
            % (pitcher, pitch, chase.get("location") or "", batter, pitch))
    return (" ".join(text.split(" ")) + ("\n" + tag if tag else ""))[:280]


# ---- the opening post ------------------------------------------------------------

def _schedule(game_pk: int) -> dict:
    url = config.STATSAPI_BASE + "/v1/schedule?gamePk=%d" % game_pk
    req = urllib.request.Request(url, headers={"User-Agent": "mlb-pipeline/livecards"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read())


def series_label(game_pk: int, game_type: str | None, get=None) -> str:
    """"Wild Card Series · Game 3", from the schedule (the live feed does
    not carry the series game number). Best effort: the series name alone,
    or nothing for a regular-season game, when the schedule says less."""
    name = SERIES.get(game_type or "", "")
    try:
        games = [g for d in (get or _schedule)(game_pk).get("dates", [])
                 for g in d.get("games", [])]
        g = games[0] if games else {}
        name = g.get("seriesDescription") or name
        number = g.get("seriesGameNumber")
        if name and number and game_type in SERIES:
            return "%s · Game %s" % (name, number)
    except Exception:                                     # noqa: BLE001
        pass
    return name


def opener_text(feed: dict, series: str = "") -> str:
    teams = (feed.get("gameData") or {}).get("teams") or {}
    away = (teams.get("away") or {}).get("abbreviation") or "Away"
    home = (teams.get("home") or {}).get("abbreviation") or "Home"
    head = "🔴 Live: %s @ %s" % (away, home) + (" · %s" % series if series else "")
    return (head + "\n\nThe at-bats that matter, each with where the pitcher will "
            "attack and what the hitter is looking for. Cards below 🧵")
