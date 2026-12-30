"""Watch a live game and push a card as each plate appearance starts.

Polls StatsAPI ``feed/live`` and fires once per new at-bat. Both clubs are
covered: the bundle carries cards in both directions, so whoever is at the
plate has one.

TIMES THROUGH THE ORDER is counted as *how many times this batter has
already faced this pitcher in this game*, plus one. For a starter that is
the usual meaning; for a reliever just in from the pen it is 1, which is
correct - a hitter's third trip of the game against a pitcher he has not
seen is a first look. Deriving it from the play log rather than from the
inning also means it needs no roster bookkeeping.

DUPLICATE SUPPRESSION is by (``atBatIndex``, pitcher): the feed restates
the current play on every poll, and a card must not fire twice for one
matchup. Keyed on the pitcher too since 2026-09-30, when at-bat 37 of
849848 went out as Bellinger vs Gray and Gray was pulled inside that same
at-bat: keyed on the index alone, the Bellinger vs Miller card could never
fire. A pitching change mid-at-bat now sends a second card for the new
matchup. Keys are remembered for the life of the process and recorded in
the PNG names, so a restart does not re-push the at-bat in progress.

This process never opens the warehouse. See livecards/__init__.py.
"""
from __future__ import annotations

import json
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from .. import config
from . import leverage, notify, render, widecard

FEED_URL = "https://statsapi.mlb.com/api/v1.1/game/%d/feed/live"

# The feed is cheap and a plate appearance is not short. 20s keeps the card
# ahead of most first pitches without hammering a free endpoint.
# 5, not 20 (2026-10-03): a card has to land before the first pitch, which
# comes ~10-20s into an at-bat, and a 20s poll alone spent 10s on average
# just noticing the at-bat had started. The feed is free and the poll is
# one GET.
POLL_SECONDS = 3


LIVE_STATES = {"In Progress", "Live", "Manager Challenge", "Warmup", "Pre-Game",
               "Delayed", "Delayed Start", "Umpire Review"}
DONE_STATES = {"Final", "Game Over", "Completed Early", "Postponed", "Suspended",
               "Cancelled"}


def is_done(status: dict) -> bool:
    """A game that will produce no more at-bats tonight.

    detailedState carries a reason suffix for some of these - "Cancelled:
    Rain" (823490, 2026-09-27) matched nothing in DONE_STATES and was
    polled for ten hours - so match on the part before the colon, and
    trust abstractGameState "Final" whatever the detail says.
    """
    detailed = status.get("detailedState", "")
    return (detailed.split(":")[0].strip() in DONE_STATES
            or status.get("abstractGameState") == "Final")

# A game rained out after the day's run has started does NOT say
# "Postponed" in its own feed: StatsAPI reuses the game_pk for the makeup,
# so the feed goes back to "Scheduled" with tomorrow's first pitch
# (824785, 2026-09-22). A watcher that only waits for a done state polls
# it for a day - and, holding the daily lock, stops the next day's run
# from starting at all. A game still in Preview whose first pitch has
# moved this far ahead of now is not being played tonight.
RESCHEDULED_AFTER_HOURS = 6

# And a hard ceiling, for whatever else leaves a feed stuck: the longest
# games with a long delay stay well under this.
MAX_WATCH_HOURS = 10


@dataclass
class Watcher:
    game_pk: int
    bundle_path: Path
    work_dir: Path
    fonts_path: Path
    topic: str | None = None
    poll_seconds: int = POLL_SECONDS
    dry_run: bool = False
    # "zone" is the approved 1600x900 card; "tall" the five-section one.
    # Both come from the same bundle, so this is purely which shape goes
    # out - and it can be flipped back with one environment variable if a
    # night's cards look wrong.
    card_format: str = ""
    # Prefixed to every log line. With several games watched at once, one
    # log without it is an unattributable interleaving of three games.
    label: str = ""
    # At-bat indexes with a card, and the (index, pitcher) matchups behind
    # them - a pitching change mid-at-bat is a new matchup, not a repeat.
    seen: set[int] = field(default_factory=set)
    sent: set[tuple[int, int]] = field(default_factory=set)
    # Indexes primed from PNGs named before the pitcher was recorded
    # ("card_<pk>_<idx>.png"): which arm they were for is unknown, so a
    # restart treats them as settled rather than risk a duplicate.
    legacy: set[int] = field(default_factory=set)
    # (player_id, role) already reported as having no card. The fact is
    # about the player, not the at-bat, so it is worth exactly one push.
    reported_missing: set[tuple[int, str]] = field(default_factory=set)
    # This game's posts so far, for the writer's no-repeated-openings rule.
    recent_posts: list[str] = field(default_factory=list)
    failures: int = 0
    # Post to X as well, for a game involving a club in
    # config.CARDS_TWEET_TEAM_IDS. False (`cards watch --no-tweet`) keeps a
    # game on ntfy whatever the config says.
    tweet: bool = True
    # None until the first eligible at-bat checks the token; then whether
    # posting is on for the rest of this game.
    x_ready: bool | None = None
    tweet_failures: int = 0
    # UP NEXT (2026-10-03, goal: a card within 10s of the PREVIOUS at-bat
    # ending). The batter each at-bat's card was made for, so a pinch
    # hitter gets a corrected card; who is due up, read during the at-bat
    # in progress; the at-bats already built ahead; and cards built at a
    # third out and held for the new half.
    batter_of: dict[int, int] = field(default_factory=dict)
    upnext: dict | None = None
    prebuilt: set[int] = field(default_factory=set)
    held: dict = field(default_factory=dict)
    # Half-innings ("top|7") whose DUE UP post was already attempted.
    due_done: set[str] = field(default_factory=set)

    # A render that fails once is worth knowing about; one that fails on
    # every at-bat should not turn the phone into a fault light.
    MAX_FAILURE_ALERTS = 3
    # Consecutive post failures before posting stops for the game. X
    # failing this many times running is an outage, a revoked token or a
    # spent budget, and retrying it every at-bat buys nothing.
    MAX_TWEET_FAILURES = 5

    def __post_init__(self) -> None:
        self.bundle = render.load_bundle(self.bundle_path)
        self.fonts = Path(self.fonts_path).read_text()
        # Cheap, and it turns "no cards arrived all game" into a message at
        # start-up. Skipped on a dry run so the logic can be exercised on a
        # machine with no Docker.
        if not self.dry_run:
            render.preflight()

    def _log(self, line: str) -> None:
        # flush=True always: stdout redirected to a file is block-buffered,
        # and a working watcher once logged nothing for 90 minutes.
        print(("[%s] %s" % (self.label, line)) if self.label else line, flush=True)

    # ---- feed -----------------------------------------------------------
    def fetch(self) -> dict:
        req = urllib.request.Request(
            FEED_URL % self.game_pk,
            headers={"User-Agent": "mlb-pipeline/livecards"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read())

    @staticmethod
    def _game_stats(feed: dict, player_id: int, kind: str) -> dict | None:
        """This player's line in tonight's box score.

        The box score splits players by club and neither side is knowable
        from the play alone, so both are searched. ``kind`` is "batting" or
        "pitching"; a two-way player carries both.
        """
        teams = feed.get("liveData", {}).get("boxscore", {}).get("teams", {})
        for side in ("away", "home"):
            entry = teams.get(side, {}).get("players", {}).get("ID%d" % player_id)
            if entry:
                return (entry.get("stats") or {}).get(kind) or None
        return None

    def prime_from_disk(self) -> None:
        """Treat already-rendered at-bats as seen.

        ``seen`` lives in memory, so a restart mid-game would re-push the
        at-bat in progress. The rendered PNGs are the record of what already
        went out, so read the indexes back off them.
        """
        for png in self.work_dir.glob("card_%d_*.png" % self.game_pk):
            # card_<pk>_<idx>_p<pitcher>, or card_<pk>_<idx> from before
            # the pitcher was part of the name.
            parts = png.stem.split("_")
            try:
                idx = int(parts[2])
                pitcher = int(parts[3][1:]) if len(parts) > 3 else None
            except (IndexError, ValueError):
                continue
            self.seen.add(idx)
            if pitcher is None:
                self.legacy.add(idx)
            else:
                self.sent.add((idx, pitcher))
        if self.seen:
            self._log("[init] %d at-bats already pushed; resuming after ab%d"
                  % (len(self.seen), max(self.seen)))

    @staticmethod
    def _tto(all_plays: list, batter_id: int, pitcher_id: int,
             current_index: int) -> int:
        """How many times this batter has already faced this pitcher, + 1."""
        prior = sum(
            1 for p in all_plays
            if p.get("about", {}).get("atBatIndex", -1) < current_index
            and p.get("matchup", {}).get("batter", {}).get("id") == batter_id
            and p.get("matchup", {}).get("pitcher", {}).get("id") == pitcher_id)
        return min(prior + 1, 3)

    def _video(self, batter: int, pitcher: int, tto: int, card_state: str,
               card_kw: dict, idx: int) -> str | None:
        """Render, encode and upload the card as a video; its media id, or
        None to post the still instead. Never raises."""
        if not config.CARDS_X_VIDEO:
            return None
        from . import video, xpost
        try:
            mp4 = video.build(self.bundle, batter, pitcher, tto, card_state, self.fonts,
                              self.work_dir, "video_%d_%d_p%d" % (self.game_pk, idx, pitcher),
                              **card_kw)
            if not mp4:
                self._log("[x] ab%d video not built; posting the still" % idx)
                return None
            return xpost.upload_video(mp4)
        except Exception as exc:                          # noqa: BLE001
            self._log("[x] ab%d video failed (%s); posting the still" % (idx, exc))
            return None

    def _recap(self, feed: dict) -> None:
        """At the final out, post how the thread's plans held up. Once per
        game (recorded in the thread state); never raises."""
        if self.dry_run or not self.tweet or not self.x_ready or not config.CARDS_X_RECAP:
            return
        from . import recap, xpost, xthread
        state = xthread.load(self.game_pk)
        if not state.get("posts") or state.get("recap"):
            return
        try:
            summary = recap.summarise(state, feed)
            if not summary["plans"]:
                return
            text = recap.recap_text(summary)
            if summary["best"]:
                url = xpost.post(text, quote_of=summary["best"][0]["id"])
            else:
                url = xpost.post(text, reply_to=state["last"])
            state["recap"] = url
            xthread.save(self.game_pk, state)
            self._log("[x] recap posted %s (%d of %d)"
                      % (url, summary["played"], summary["plans"]))
        except Exception as exc:                          # noqa: BLE001
            self._log("[x] recap not posted: %s" % exc)

    def _big_moments(self, feed: dict) -> None:
        """Quote a posted card the moment its at-bat ends in a home run or a
        hit that ties the game or takes the lead (xthread.moment). Each
        at-bat once, at most MAX_MOMENTS_PER_GAME; a strikeout on the card's
        chase pitch is left to _called_it. Never raises past the caller."""
        if (self.dry_run or not self.tweet or not self.x_ready
                or not config.CARDS_X_MOMENTS):
            return
        from . import comment, xpost, xthread
        state = xthread.load(self.game_pk)
        seen = set(state.get("moments_seen") or [])
        done = [p for p in (feed.get("liveData") or {}).get("plays", {}).get("allPlays", [])
                if "about" in p and (p.get("about") or {}).get("isComplete")]
        done.sort(key=lambda p: p["about"]["atBatIndex"])
        before, score_before = {}, (0, 0)
        for p in done:
            before[p["about"]["atBatIndex"]] = score_before
            r = p.get("result") or {}
            if r.get("awayScore") is not None and r.get("homeScore") is not None:
                score_before = (r["awayScore"], r["homeScore"])
        plays = {p["about"]["atBatIndex"]: p for p in done}
        teams = (feed.get("gameData") or {}).get("teams") or {}
        away = (teams.get("away") or {}).get("abbreviation", "AWAY")
        home = (teams.get("home") or {}).get("abbreviation", "HOME")
        changed = False
        for entry in state.get("posts") or []:
            idx = entry.get("idx")
            if idx in seen or idx not in plays:
                continue
            seen.add(idx)
            changed = True
            play = plays[idx]
            if (play.get("matchup", {}).get("pitcher") or {}).get("id") != entry.get("pitcher"):
                continue                                  # pitching change: not his card
            kind = xthread.moment(play, before.get(idx))
            if not kind or len(state.get("moments") or []) >= xthread.MAX_MOMENTS_PER_GAME:
                continue
            b = self.bundle["batters"].get(str(entry.get("batter"))) or {}
            p = self.bundle["pitchers"].get(str(entry.get("pitcher"))) or {}
            bname, pname = comment._last(b.get("name", "")), comment._last(p.get("name", ""))
            tag = xthread.team_tag(b.get("team"), p.get("team"))
            # The code template only, since 2026-10-11: the model-written
            # versions misdescribed plays and misspelled a name (see
            # xthread.EVENT_VERBS). None means the post was not right about
            # this one, and the account does not announce its misses.
            text = xthread.moment_text(kind, play, entry, bname, pname, away, home, tag)
            if text is None:
                self._log("[x] ab%d big moment (%s) not quoted: not on the posted read"
                          % (idx, kind))
                continue
            try:
                url = xpost.post(text, quote_of=entry["id"])
                state.setdefault("moments", []).append(
                    {"idx": idx, "id": xpost.post_id(url), "kind": kind})
                self._log("[x] ab%d big moment (%s) %s" % (idx, kind, url))
            except Exception as exc:                      # noqa: BLE001
                self._log("[x] ab%d big moment not posted: %s" % (idx, exc))
        if changed:
            state["moments_seen"] = sorted(seen)
            xthread.save(self.game_pk, state)

    def _called_it(self, feed: dict) -> None:
        """When a posted card's at-bat ends in a strikeout on the very pitch
        the post named "to chase", quote the card with what happened. Judged
        only against what the post claimed (the recorded chase pitch), only
        strikeouts, at most MAX_CALLED_PER_GAME, each at-bat once. Needs the
        thread (it quotes a thread post); never raises past the caller."""
        if (self.dry_run or not self.tweet or not self.x_ready
                or not config.CARDS_X_CALLED):
            return
        from . import comment, recap, xpost, xthread
        state = xthread.load(self.game_pk)
        judged = set(state.get("judged") or [])
        plays = {p["about"]["atBatIndex"]: p
                 for p in (feed.get("liveData") or {}).get("plays", {}).get("allPlays", [])
                 if "about" in p and (p.get("about") or {}).get("isComplete")}
        changed = False
        for entry in state.get("posts") or []:
            idx = entry.get("idx")
            if idx in judged or idx not in plays:
                continue
            judged.add(idx)
            changed = True
            play = plays[idx]
            if (play.get("matchup", {}).get("pitcher") or {}).get("id") != entry.get("pitcher"):
                continue                                  # pitching change: not his card
            chase = entry.get("chase") or {}
            if not chase.get("type") or recap.judge({"plan": chase}, play) != "K":
                continue
            if len(state.get("called") or []) >= xthread.MAX_CALLED_PER_GAME:
                continue
            b = self.bundle["batters"].get(str(entry.get("batter"))) or {}
            p = self.bundle["pitchers"].get(str(entry.get("pitcher"))) or {}
            text = xthread.called_text(
                comment._last(b.get("name", "")), comment._last(p.get("name", "")), chase,
                xthread.team_tag(b.get("team"), p.get("team")), posted=entry.get("text"))
            if text is None:
                self._log("[x] ab%d strikeout on the chase pitch, but the post never named it"
                          % idx)
                continue
            try:
                url = xpost.post(text, quote_of=entry["id"])
                state.setdefault("called", []).append({"idx": idx, "id": xpost.post_id(url)})
                self._log("[x] ab%d called it %s" % (idx, url))
            except Exception as exc:                      # noqa: BLE001
                self._log("[x] ab%d called-it not posted: %s" % (idx, exc))
        if changed:
            state["judged"] = sorted(judged)
            xthread.save(self.game_pk, state)

    @staticmethod
    def _starter(all_plays: list, half: str | None) -> int | None:
        """The pitcher who started for the side in the field this half.

        Read off the game, not the season: in October a starter can come
        out of the pen and a reliever can open. Whoever threw the first
        pitch of his side's first half-inning in the field started.
        """
        for p in sorted(all_plays, key=lambda p: p.get("about", {}).get("atBatIndex", 0)):
            if p.get("about", {}).get("halfInning") == half:
                return (p.get("matchup", {}).get("pitcher") or {}).get("id")
        return None

    @staticmethod
    def _history(all_plays: list, batter_id: int, pitcher_id: int,
                 current_index: int) -> list[str]:
        """Tonight's earlier trips, in words the writer can quote:
        "2nd inning: Strikeout, final pitch a Sweeper". From the play log
        the watcher already polls - no warehouse, no estimate."""
        out = []
        for p in sorted(all_plays, key=lambda p: p.get("about", {}).get("atBatIndex", -1)):
            about, m = p.get("about", {}), p.get("matchup", {})
            if not (about.get("atBatIndex", -1) < current_index
                    and m.get("batter", {}).get("id") == batter_id
                    and m.get("pitcher", {}).get("id") == pitcher_id):
                continue
            event = (p.get("result") or {}).get("event") or "in progress"
            pitches = [e for e in p.get("playEvents") or [] if e.get("isPitch")]
            last = ((pitches[-1].get("details") or {}).get("type") or {}).get(
                "description") if pitches else None
            out.append("%s inning: %s%s" % (_ordinal(about.get("inning")), event,
                                             ", final pitch a %s" % last if last else ""))
        return out

    @staticmethod
    def _meetings(all_plays: list, batter_id: int, pitcher_id: int,
                  current_index: int) -> list[str]:
        """How this hitter's earlier trips against this arm went tonight,
        oldest first, as the trip boxes print them ("K", "1B", "out")."""
        return [
            widecard.result_code((p.get("result") or {}).get("eventType"))
            for p in sorted(all_plays,
                            key=lambda p: p.get("about", {}).get("atBatIndex", -1))
            if p.get("about", {}).get("atBatIndex", -1) < current_index
            and p.get("matchup", {}).get("batter", {}).get("id") == batter_id
            and p.get("matchup", {}).get("pitcher", {}).get("id") == pitcher_id]

    # ---- one at-bat -----------------------------------------------------
    def handle(self, feed: dict, hold: bool = False) -> bool:
        """Push a card for the current at-bat. True if something was sent.

        ``hold`` builds the card but keeps it until the at-bat appears in
        the feed with the same matchup (an up-next card made at a third out:
        see _up_next)."""
        started = time.time()
        live = feed.get("liveData", {})
        plays = live.get("plays", {})
        current = plays.get("currentPlay") or {}
        about = current.get("about", {})
        matchup = current.get("matchup", {})

        idx = about.get("atBatIndex")
        batter = (matchup.get("batter") or {}).get("id")
        pitcher = (matchup.get("pitcher") or {}).get("id")
        if idx is None or batter is None or pitcher is None:
            return False
        held = self.held.pop(idx, None)
        if held is not None:
            if (held["batter"], held["pitcher"]) == (batter, pitcher):
                held["deliver"](feed)
                return True
            # The half began with someone else - a new arm over the break,
            # most often. The held card never went out; make the right one.
            self.sent.discard((idx, held["pitcher"]))
            self.seen.discard(idx)
            self.batter_of.pop(idx, None)
            self._log("[upnext] ab%d held card dropped: the half began with another matchup"
                      % idx)
        if idx in self.legacy:
            return False
        if (idx, pitcher) in self.sent and self.batter_of.get(idx, batter) == batter:
            return False
        changed = idx in self.seen
        if changed:
            if self.batter_of.get(idx, batter) != batter:
                self._log("[change] ab%d a different batter than the up-next card: %s"
                          % (idx, (matchup.get("batter") or {}).get("fullName", batter)))
            else:
                self._log("[change] ab%d new pitcher: %s"
                          % (idx, (matchup.get("pitcher") or {}).get("fullName", pitcher)))
        self.seen.add(idx)
        self.sent.add((idx, pitcher))
        self.batter_of[idx] = batter

        inning = about.get("inning")
        half = (about.get("halfInning") or "").capitalize()
        tto = self._tto(plays.get("allPlays", []), batter, pitcher, idx)
        meetings = self._meetings(plays.get("allPlays", []), batter, pitcher, idx)
        # Times through the order is a starter's story. A reliever from the
        # 6th on gets neither the boxes nor the trip line.
        is_starter = pitcher == self._starter(plays.get("allPlays", []),
                                              about.get("halfInning"))
        late_relief = (inning or 0) >= widecard.LATE_RELIEF_INNING and not is_starter

        b = self.bundle["batters"].get(str(batter))
        p = self.bundle["pitchers"].get(str(pitcher))
        key = "%d_%d" % (batter, pitcher)
        card = self.bundle["cards"].get(key)

        # PHONE: every card for a listed club goes to ntfy. PUBLIC: an
        # at-bat posts to X when its leverage clears the bar. An at-bat in
        # another club's game that does neither is not rendered at all - with
        # all of MLB watched, that is most of them, and a render and a model
        # call each are the whole cost of a card.
        self.phone = self._followed(feed)
        li = leverage.index(self.bundle, game_state(feed), about.get("halfInning"))
        public = (config.CARDS_X_SELECT != "leverage"
                  or (li is not None and li >= config.CARDS_X_MIN_LEVERAGE))
        if not self.phone and not public:
            self._log("[skip] ab%d %s %s, leverage %s"
                      % (idx, half, _ordinal(inning), "?" if li is None else "%.1f" % li))
            return False

        if not (b and p and card):
            return self._report_missing(matchup, batter, pitcher, b, p, half, inning)
        if not self.phone and widecard.thin_reason(self.bundle, batter, pitcher):
            self._log("[skip] ab%d thin card in a game nobody follows" % idx)
            return False

        state = "%s %s · trip %d" % (half, _ordinal(inning), tto)
        proj = dict(zip(render.OUTCOMES, card["t"][str(tto)]))

        # Generated here rather than inside build_html so the source ends
        # up in the log. A night of "fallback:unreachable" lines is the
        # only way to notice that the commentary endpoint has been down
        # since a reboot - the cards themselves keep arriving, complete
        # and correct, with derived prose.
        # The post (2026-10-03): a hook with the stakes and the scoreboard,
        # tonight's earlier trips, the two sentences of advice, a question
        # to reply to. Hook and question are built first so the advice can
        # be fitted to exactly the room they leave (widecard.advice_post).
        state_now = game_state(feed)
        from . import comment, xthread
        head = widecard.post_head(state_now, half, inning, game_situation(feed), tto=tto,
                                  starter=is_starter, pitcher=p["name"])
        tonight = widecard.tonight_line(p["name"], meetings)
        # The feed's own batting and fielding clubs back up the bundle's: a
        # card on 2026-10-09 (Fedde vs Martínez) went out with no tag at all.
        teams = (feed.get("gameData") or {}).get("teams") or {}
        sides = [(teams.get(s) or {}).get("id") for s in ("away", "home")]
        if about.get("halfInning") == "bottom":
            sides.reverse()
        tag = xthread.team_tag(b.get("team"), sides[0], p.get("team"), sides[1])
        # No closing question since 2026-10-11: "Who wins this one?" and its
        # siblings drew no replies on 92 posts; the tag is the whole line.
        room = widecard.advice_room(head, tag)
        commentary = render.commentary_for(self.bundle, batter, pitcher, tto, proj,
                                           max_chars=room, state=state_now,
                                           recent=self.recent_posts[-2:])
        ask = tag

        bat_today = render.batter_today(self._game_stats(feed, batter, "batting"))
        pit_today = render.pitcher_today(self._game_stats(feed, pitcher, "pitching"))
        fmt = (self.card_format or config.CARDS_FORMAT or "zone")

        # THE WRITER RUNS WHILE THE CARD RENDERS (2026-10-03): the render does
        # not need the text, and done one after the other they spent 2-8s of
        # a card's lead over the first pitch in sequence.
        writing = None
        if fmt != "tall":
            writing = self._write_job(widecard.expectation(commentary), room)

        if fmt == "tall":
            html_text = render.build_html(
                self.bundle, batter, pitcher, tto, state, self.fonts,
                bat_today=bat_today, pit_today=pit_today, commentary=commentary)
            png = render.to_png(html_text, self.work_dir,
                                "card_%d_%d_p%d" % (self.game_pk, idx, pitcher))
        else:
            # The status bar carries the half-inning and the live state of
            # the game - the design asked for it, the feed has it, and it
            # is what makes a card read as happening now.
            html_text = widecard.build_html(
                self.bundle, batter, pitcher, tto,
                "%s %s" % (half, _ordinal(inning)), self.fonts,
                bat_today=bat_today, pit_today=pit_today,
                situation=game_situation(feed), meetings=meetings,
                show_trips=not late_relief)
            # trim=False: 16:9 is the whole point, and a trimmed card gets
            # cropped again by the timeline it was shaped for.
            png = render.to_png(html_text, self.work_dir,
                                "card_%d_%d_p%d" % (self.game_pk, idx, pitcher),
                                width=widecard.WIDTH, height=widecard.HEIGHT,
                                trim=False)

        title = "%s vs %s" % (b["name"], p["name"])
        summary = ("%s %s · trip %d — K %.0f%% · BB %.0f%% · hit %.0f%% · HR %.0f%%"
                   % (half, _ordinal(inning), tto, proj["K"], proj["BB"],
                      proj["HIT"], proj["HR"]))
        # The Zone card no longer carries the written read, so the
        # notification does: it is the post's text, ready to copy with the
        # image. The tall card still prints it, so it keeps the summary.
        # Both reads now, the pitcher's plan first and then what the hitter
        # is looking for - the at-bat's expectation, said outright.
        read = widecard.expectation(commentary)
        source = commentary[2]
        if writing is not None:
            # Claude writes the post from every fact THE LOOK can compute
            # (its richest form, unconstrained by length - the writer fits
            # it to ``room``) plus tonight's earlier trips. Anything it
            # cannot do within the guards leaves ``read`` as THE LOOK.
            try:
                written, source = writing.result(timeout=config.CARDS_WRITER_TIMEOUT * 2 + 5)
            except Exception as exc:                      # noqa: BLE001
                written, source = None, "fallback:error(%s)" % type(exc).__name__
            if written:
                read = written
        rendered = time.time() - started

        def deliver(feed: dict) -> None:
            self.recent_posts.append(read)
            body = widecard.post_text(read) if fmt != "tall" else summary

            self._log("[card] ab%-3d %s | %s | read=%s fmt=%s built=%.1fs li=%s"
                  % (idx, title, summary, source, fmt, rendered,
                     "?" if li is None else "%.1f" % li))
            if not self.dry_run:
                # The post goes out even when ntfy refuses the card: a busy
                # night can hit ntfy's daily cap (a 429), and that is no reason
                # for the public account to go quiet. The ntfy error still
                # surfaces afterwards as a dropped at-bat.
                # ntfy runs beside the X post rather than ahead of it: the
                # public post is the one with a deadline (2026-10-03).
                import threading
                pushed: list = []

                def push() -> None:
                    if not self.phone:
                        return                            # a club nobody follows
                    try:
                        notify.push_png(png, title, body, topic=self.topic)
                    except Exception as exc:              # noqa: BLE001
                        pushed.append(exc)
                phone = threading.Thread(target=push, daemon=True)
                phone.start()
                try:
                    if fmt != "tall" and self._should_tweet(feed):
                        # A thin card goes to the phone, not the public
                        # account: see widecard.thin_reason.
                        thin = widecard.thin_reason(self.bundle, batter, pitcher)
                        if not thin and comment.advice_is_empty(commentary[0], commentary[1]):
                            thin = "no edge on either side"
                        if thin:
                            self._log("[x] ab%d skipped: %s" % (idx, thin))
                        else:
                            self._thread_post(
                                feed, idx, png, widecard.advice_post(
                                    head, read, ask, None if late_relief else tonight),
                                batter=batter, pitcher=pitcher, tto=tto,
                                starter=is_starter, proj=proj, inning=inning, li=li,
                                card_state="%s %s" % (half, _ordinal(inning)),
                                card_kw=dict(bat_today=bat_today, pit_today=pit_today,
                                             situation=game_situation(feed),
                                             meetings=meetings,
                                             show_trips=not late_relief))
                finally:
                    phone.join(timeout=60)
                if pushed:
                    raise pushed[0]

        if hold:
            self.held[idx] = {"batter": batter, "pitcher": pitcher, "deliver": deliver}
            self._log("[upnext] ab%d %s built, held until the half begins" % (idx, title))
            return True
        deliver(feed)
        return True

    def _write_job(self, derived: str, room: int):
        """Start the writer rewording THE ADVICE in the background; its
        future, or None when no model writes the posts. It runs beside the
        render, which takes longer. (The up-next prewrite this replaced
        started a whole at-bat early, but the advice depends on the outs and
        runners the previous at-bat leaves, so it cannot be written before
        that at-bat ends.)"""
        if config.CARDS_WRITER not in ("local", "claude"):
            return None
        import concurrent.futures
        from . import writer
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        job = pool.submit(writer.write_advice, derived, max_chars=room)
        pool.shutdown(wait=False)
        return job

    # ---- up next -------------------------------------------------------------
    def _up_next(self, feed: dict) -> None:
        """Build the NEXT at-bat's card the moment this one ends.

        The goal (account owner, 2026-10-03) is a card within 10 seconds of
        the previous at-bat ending. The feed creates the next at-bat ~11s
        after the last one ends, and a card made only then lands after the
        first pitch. But the feed names who is due up while an at-bat is in
        progress - verified by replaying 2026-10-03's NYY@TB: the linescore's
        offense.onDeck faces defense.pitcher if the inning goes on, and
        defense.batter (the other club's next hitter) faces offense.pitcher
        if it ends. So: read that during the at-bat, start the writer on
        the likely matchup, and when the at-bat completes, render and post.

        A card built at a THIRD OUT is held, not posted: the break is two
        minutes or more, a new arm often arrives in it, and the held card
        goes out the moment the new half confirms the matchup - still well
        before its first pitch. A mid-inning card goes out at once; if a
        pinch hitter or a reliever then appears, handle() sends a corrected
        card for the same at-bat.
        """
        if not config.CARDS_UP_NEXT:
            return
        live = feed.get("liveData") or {}
        plays = live.get("plays") or {}
        current = plays.get("currentPlay") or {}
        about = current.get("about") or {}
        idx = about.get("atBatIndex")
        if idx is None:
            return
        if not about.get("isComplete"):
            line = live.get("linescore") or {}
            offense, defense = line.get("offense") or {}, line.get("defense") or {}
            self.upnext = {
                "after": idx,
                "same": (offense.get("onDeck"), defense.get("pitcher")),
                "next": (defense.get("batter"), offense.get("pitcher")),
                # The fielding side's next three, for the DUE UP post.
                "due": [defense.get(k) or {} for k in ("batter", "onDeck", "inHole")],
                "bases": {base: offense[base] for base in ("first", "second", "third")
                          if offense.get(base)}}
            return
        nxt = idx + 1
        if (not self.upnext or self.upnext["after"] != idx
                or nxt in self.prebuilt or nxt in self.seen):
            return
        self.prebuilt.add(nxt)
        # WHEN THE END WAS SEEN, against when the feed says it happened
        # (2026-10-04). SD@MIL's posts landed 21-44s after the previous
        # at-bat ended while building and posting took 6-8s, so most of the
        # gap is before this line runs: StatsAPI publishing late, or the
        # poll. This splits the two.
        self._log("[upnext] ab%d ended; seen %s after its end"
                  % (idx, _since(about.get("endTime"))))
        virtual = next_at_bat(feed, self.upnext)
        if virtual is None:
            return
        new_half = ((current.get("count") or {}).get("outs") or 0) >= 3
        self.handle(virtual, hold=new_half)

    # ---- due up -------------------------------------------------------------
    def _due_up(self, feed: dict) -> None:
        """At a third out, post who is due up next half (dueup.py); and on
        the first at-bat of that half, replace the post if a new pitcher
        came in over the break. Each half once, recorded in the thread
        state so a restart does not post it twice. Neither the per-game cap
        nor the hourly one applies: those ration at-bat cards, and a break
        post is not one (account owner, 2026-10-06)."""
        if not config.CARDS_X_DUE_UP or not self.tweet or self.x_ready is False:
            return
        from . import dueup, xthread
        live = feed.get("liveData") or {}
        current = (live.get("plays") or {}).get("currentPlay") or {}
        about = current.get("about") or {}
        idx = about.get("atBatIndex")
        if idx is None:
            return
        state = xthread.load(self.game_pk)
        posts = state.setdefault("due_up", [])

        # A new arm over the break: the post named the wrong pitcher.
        pitcher_now = ((current.get("matchup") or {}).get("pitcher") or {}).get("id")
        for rec in list(posts):
            if rec.get("first_idx") == idx and not rec.get("settled") and pitcher_now:
                rec["settled"] = True
                if pitcher_now != rec["pitcher"]:
                    self._log("[dueup] %s: new pitcher over the break; replacing" % rec["key"])
                    self._due_up_post(feed, state, rec["half"], rec["inning"], rec["hitters"],
                                      pitcher_now, idx, rec["score"], replace=rec,
                                      names={int(k): v for k, v in (rec.get("names") or {}).items()})
                xthread.save(self.game_pk, state)

        if not (about.get("isComplete") and ((current.get("count") or {}).get("outs") or 0) >= 3):
            return
        if not self.upnext or self.upnext.get("after") != idx:
            return
        half, inning = dueup.next_half(about.get("halfInning"), about.get("inning") or 1)
        key = "%s|%d" % (half, inning)
        if key in self.due_done or any(r.get("key") == key for r in posts):
            return
        # Once per half whatever happens next: a failed render must not be
        # retried on every poll of a two-minute break.
        self.due_done.add(key)
        result = current.get("result") or {}
        score = (result.get("awayScore") or 0, result.get("homeScore") or 0)
        game = (feed.get("gameData") or {}).get("game") or {}
        if not (self._followed(feed) or game.get("type") in dueup.POSTSEASON):
            return
        skip = dueup.skip_reason(half, inning, *score)
        due = [h for h in self.upnext.get("due") or [] if h.get("id")]
        hitters = [h["id"] for h in due]
        names = {h["id"]: h.get("fullName") for h in due}
        pitcher = ((self.upnext.get("next") or (None, None))[1] or {}).get("id")
        if skip or len(hitters) < 3 or not pitcher:
            posts.append({"key": key, "skipped": skip or "no due-up hitters named"})
            xthread.save(self.game_pk, state)
            self._log("[dueup] %s skipped: %s" % (key, posts[-1]["skipped"]))
            return
        if not self.dry_run and not self._should_tweet(feed):
            return
        self._due_up_post(feed, state, half, inning, hitters, pitcher, idx + 1, score,
                          names=names)

    def _due_up_post(self, feed: dict, state: dict, half: str, inning: int,
                     hitters: list, pitcher: int, first_idx: int, score,
                     replace: dict | None = None, names: dict | None = None) -> None:
        from . import dueup, xpost, xthread
        all_plays = ((feed.get("liveData") or {}).get("plays") or {}).get("allPlays", [])
        teams = (feed.get("gameData") or {}).get("teams") or {}
        away, home = teams.get("away") or {}, teams.get("home") or {}
        batting, fielding = (away, home) if half == "top" else (home, away)
        away_runs, home_runs = score
        deficit = (home_runs - away_runs) if half == "top" else (away_runs - home_runs)
        tto = {h: self._tto(all_plays, h, pitcher, first_idx) for h in hitters}
        # Never a line this game's due-up posts already carried (the same
        # whiff rate went out five times in one game), and never the leadoff
        # man as the matchup to watch when his own card is about to post.
        posted = {f for r in state.get("due_up") or [] if r is not replace
                  for f in r.get("facts") or []}
        li = leverage.index(self.bundle, {"outs": 0, "bases": [], "lead": -deficit,
                                          "inning": inning}, half)
        leadoff_posts = (config.CARDS_X_SELECT == "all"
                         or (config.CARDS_X_SELECT == "leverage" and li is not None
                             and li >= config.CARDS_X_MIN_LEVERAGE))
        entries, watch = dueup.lines_for(self.bundle, hitters, pitcher, tto, deficit, inning,
                                         names, posted=posted,
                                         not_watch=hitters[:1] if leadoff_posts else ())
        key = "%s|%d" % (half, inning)
        p = self.bundle["pitchers"].get(str(pitcher))
        record = {"key": key, "half": half, "inning": inning, "hitters": hitters,
                  "pitcher": pitcher, "first_idx": first_idx, "score": list(score),
                  "names": {str(k): v for k, v in (names or {}).items()}}
        # The old post names the wrong pitcher whatever replaces it.
        if replace and replace.get("id") and not self.dry_run:
            try:
                xpost.delete(replace["id"])
                self._log("[dueup] %s deleted %s" % (key, replace["id"]))
            except Exception as exc:                      # noqa: BLE001
                self._log("[dueup] %s could not delete %s: %s" % (key, replace["id"], exc))
        if watch is None or not p:
            record["skipped"] = "no pitcher card" if not p else "no matchup with a story"
            if replace in state["due_up"]:
                state["due_up"].remove(replace)
            state["due_up"].append(record)
            xthread.save(self.game_pk, state)
            self._log("[dueup] %s skipped: %s" % (key, record["skipped"]))
            return
        text = dueup.compose(entries, watch, p["name"], half, inning,
                             away.get("abbreviation", ""), away_runs,
                             home.get("abbreviation", ""), home_runs,
                             xthread.team_tag(batting.get("id"), fielding.get("id")))
        shown = entries[watch]["batter"]
        label = "%s %s" % ("Top" if half == "top" else "Bot", _ordinal(inning))
        if self.dry_run:
            self._log("[dueup] %s (dry run)\n%s" % (key, text))
            return
        png = render.to_png(
            widecard.build_html(self.bundle, shown, pitcher, tto[shown], label, self.fonts,
                                situation="%s %d – %s %d · due up" % (
                                    away.get("abbreviation", ""), away_runs,
                                    home.get("abbreviation", ""), home_runs),
                                meetings=self._meetings(all_plays, shown, pitcher, first_idx)),
            self.work_dir, "dueup_%d_%s_%d_p%d" % (self.game_pk, half, inning, pitcher),
            width=widecard.WIDTH, height=widecard.HEIGHT, trim=False)
        try:
            url = xpost.post(text, png)
        except Exception as exc:                          # noqa: BLE001
            self._log("[dueup] %s not posted: %s" % (key, exc))
            return
        record.update(id=xpost.post_id(url), watch=shown, settled=bool(replace),
                      facts=[e["fact"]["text"] for e in entries if e["fact"]])
        if replace in state["due_up"]:
            state["due_up"].remove(replace)
        state["due_up"].append(record)
        xthread.save(self.game_pk, state)
        self._log("[dueup] %s posted %s (watch: %s)" % (key, url, entries[watch]["name"]))

    @staticmethod
    def _followed(feed: dict) -> bool:
        """Whether a listed club (config.CARDS_TEAM_IDS) plays in this game:
        its cards all go to the phone. A feed with no teams counts as
        followed - a test or a hand-run watch, not a stranger's game."""
        teams = (feed.get("gameData") or {}).get("teams") or {}
        ids = {(teams.get(side) or {}).get("id") for side in ("away", "home")} - {None}
        return not ids or bool(ids & set(config.CARDS_TEAM_IDS))

    # ---- X -----------------------------------------------------------------
    def _should_tweet(self, feed: dict) -> bool:
        """Whether this game posts to X, checking the account once.

        The token is checked on the first eligible at-bat, not at start-up:
        the watcher sleeps for hours before first pitch, and a check made
        then says nothing about the token at 7pm. A token that posts as any
        account but the one printed on the card turns posting off for the
        game - the worst mistake available here is a public post from the
        wrong account.
        """
        if not self.tweet or self.x_ready is False:
            return False
        teams = (feed.get("gameData") or {}).get("teams") or {}
        ids = {(teams.get(side) or {}).get("id") for side in ("away", "home")}
        if not config.CARDS_ALL_GAMES and not ids & set(config.CARDS_TWEET_TEAM_IDS):
            return False
        if self.x_ready is None:
            from . import xpost
            expected = config.CARDS_HANDLE.lstrip("@")
            try:
                handle = xpost.whoami()
            except Exception as exc:                      # noqa: BLE001
                return self._x_off("X token check failed: %s" % exc)
            if not expected or handle.lower() != expected.lower():
                return self._x_off("the X token posts as @%s, not @%s"
                                   % (handle or "?", expected or "?"))
            self._log("[x] posting as @%s" % handle)
            self.x_ready = True
        return True

    def _x_off(self, reason: str) -> bool:
        self.x_ready = False
        self._log("[x] posting off for this game: %s" % reason)
        try:
            notify.push_text("X posting off", "Cards still go to ntfy. %s" % reason,
                             topic=self.topic)
        except Exception:                                 # noqa: BLE001
            pass
        return False

    def _thread_post(self, feed: dict, idx: int, png: Path, text: str, *,
                     batter: int, pitcher: int, tto: int, starter: bool,
                     proj: dict, inning, card_state: str = "",
                     card_kw: dict | None = None, li: float | None = None) -> None:
        """Post one card into the game's thread - if it is worth a post.

        Never raises: the ntfy card has already gone, and a failed post
        must not count as a dropped at-bat. See xthread for the thread,
        the selection and why both exist.
        """
        from . import comment, xpost, xthread
        plan, look = comment.pick(
            render.matchup_payload(self.bundle, batter, pitcher, tto, proj))
        reasons = xthread.reasons(feed, idx=idx, tto=tto, starter=starter,
                                  plan_edge=comment.whiff_edge(plan))
        if config.CARDS_X_SELECT == "leverage":
            if li is None or li < config.CARDS_X_MIN_LEVERAGE:
                self._log("[x] ab%d held: leverage %s, bar %.1f"
                          % (idx, "?" if li is None else "%.1f" % li,
                             config.CARDS_X_MIN_LEVERAGE))
                return
            why = ["leverage %.1f" % li]
        elif config.CARDS_X_SELECT == "key":
            why = reasons
            if not why:
                self._log("[x] ab%d held: nothing makes it a post" % idx)
                return
        else:
            why = ["every at-bat"]
        state = xthread.load(self.game_pk)
        # REPLACE, DON'T CORRECT (2026-10-04). A card already posted for this
        # at-bat was made wrong by the game - a reliever or a pinch hitter
        # after it went up. High-leverage at-bats are exactly when managers
        # make those moves: three of SD@MIL's seven qualifying at-bats did,
        # each leaving a wrong card and a correction side by side and
        # spending two of the game's posts on one at-bat. The wrong one is
        # deleted, so the timeline holds one card per at-bat and the cap
        # counts it once.
        stale = [p for p in state["posts"] if p.get("idx") == idx]
        for old in stale:
            try:
                xpost.delete(old["id"])
                state["posts"].remove(old)
                state.setdefault("replaced", []).append(
                    {"idx": idx, "id": old["id"], "pitcher": old.get("pitcher"),
                     "batter": old.get("batter")})
                xthread.save(self.game_pk, state)
                self._log("[x] ab%d replaced: deleted %s, the matchup changed"
                          % (idx, old["id"]))
            except Exception as exc:                      # noqa: BLE001
                # Left standing, it still counts; the right card goes up anyway.
                self._log("[x] ab%d could not delete %s: %s" % (idx, old["id"], exc))
        allowed = xthread.budget(inning)
        if len(state["posts"]) >= allowed:
            self._log("[x] ab%d held: %d posts already, %d allowed by the %s (%s)"
                      % (idx, len(state["posts"]), allowed, _ordinal(inning or 1),
                         ", ".join(why)))
            return
        if not xthread.hourly_slot():
            self._log("[x] ab%d held: %d posts in the last hour, account-wide"
                      % (idx, config.CARDS_X_MAX_PER_HOUR))
            return
        thread = config.CARDS_X_THREAD
        try:
            if thread and not state.get("root"):
                game = (feed.get("gameData") or {}).get("game") or {}
                opener = xpost.post(xthread.opener_text(
                    feed, xthread.series_label(self.game_pk, game.get("type"))))
                state["root"] = state["last"] = xpost.post_id(opener)
                xthread.save(self.game_pk, state)
                self._log("[x] thread opened %s" % opener)
            # THE STILL GOES OUT NOW (2026-10-03): building the video took
            # ~16s, the largest single delay between an at-bat starting and
            # its card posting. Only an at-bat that will be FEATURED waits
            # for it - its quote is the post that reaches timelines, and it
            # shows the video.
            # In a thread the card is ALWAYS the still, posted at once; a
            # featured at-bat's video goes on its quote afterwards, so even
            # those reach the thread inside the 10-second goal.
            media = (None if thread else
                     self._video(batter, pitcher, tto, card_state, card_kw or {}, idx))
            # Standalone by default (CARDS_X_THREAD): each card its own post,
            # reaching timelines on its own rather than tucked under a reply.
            reply_to = state["last"] if thread else None
            if media:
                url = xpost.post(text, media_ids=[media], reply_to=reply_to)
            else:
                url = xpost.post(text, png, reply_to=reply_to)
        except Exception as exc:                          # noqa: BLE001
            self.tweet_failures += 1
            self._log("[x] ab%d not posted: %s" % (idx, exc))
            if self.tweet_failures >= self.MAX_TWEET_FAILURES:
                self._x_off("%d posts failed in a row; last: %s"
                            % (self.tweet_failures, exc))
            return
        self.tweet_failures = 0

        def expected(a):
            return None if not a else {
                "pitch": a["pitch"], "type": a.get("type"), "cell": a.get("cell"),
                "location": a.get("location")}
        state["last"] = xpost.post_id(url)
        state["posts"].append({
            "idx": idx, "id": state["last"], "batter": batter, "pitcher": pitcher,
            # The text is the record of what the post claimed: a later quote
            # may only say "the card had" what is in it (xthread.said).
            "why": why, "text": text, "plan": expected(plan), "look": expected(look),
            "chase": expected(comment.chase_pitch(
                render.matchup_payload(self.bundle, batter, pitcher, tto, proj),
                (self.bundle.get("zone") or {}).get(str(batter)),
                self.bundle.get("league_zone")))})
        xthread.save(self.game_pk, state)
        self._log("[x] ab%d posted %s (%s)%s" % (idx, url, ", ".join(why),
                                                   _latency(feed)))

        # FEATURED: the few that also go out at the top level, quoting the
        # thread post just made - the card rides along and links back to
        # the thread. Only with a thread to quote into; never raises.
        if thread and config.CARDS_X_FEATURE:
            reason = xthread.featured(feed, reasons, idx, inning, state)
            if reason:
                b, p = self.bundle["batters"][str(batter)], self.bundle["pitchers"][str(pitcher)]
                ftext = xthread.feature_text(
                    reason, comment._last(b["name"]), comment._last(p["name"]), text,
                    xthread.team_tag(b.get("team"), p.get("team")), plan=plan)
                try:
                    video = self._video(batter, pitcher, tto, card_state, card_kw or {}, idx)
                    try:
                        furl = xpost.post(ftext, media_ids=[video] if video else None,
                                          quote_of=state["last"])
                    except Exception as exc:              # noqa: BLE001
                        if not video:
                            raise
                        # Should X refuse media on a quote, the quote alone
                        # still carries the card.
                        self._log("[x] ab%d feature video refused (%s); quoting without it"
                                  % (idx, exc))
                        furl = xpost.post(ftext, quote_of=state["last"])
                    state.setdefault("featured", []).append(
                        {"idx": idx, "id": xpost.post_id(furl), "reason": reason})
                    xthread.save(self.game_pk, state)
                    self._log("[x] ab%d featured %s (%s)" % (idx, furl, reason))
                except Exception as exc:                  # noqa: BLE001
                    self._log("[x] ab%d feature not posted: %s" % (idx, exc))

    @staticmethod
    def _tweet_context(feed: dict, half: str, inning) -> str:
        """"Top 3rd · BAL 2 – NYY 1 · 1 out · runner on 2nd"."""
        return " · ".join(part for part in (
            "%s %s" % (half, _ordinal(inning)) if half else "",
            game_situation(feed) or "") if part)

    def _why_missing(self, player_id: int, role: str, name: str) -> str:
        """Why this player has no projection, from the bundle's own record.

        Two genuinely different cases, and saying the wrong one is worse
        than saying nothing: a player can be absent from the roster
        snapshot (a call-up who had not debuted when the bundle was built),
        or on it and below the model's evidence threshold. The bundle
        records the second case with the number, because that is the one
        that reads as a bug when it is not.
        """
        entry = (self.bundle.get("uncovered") or {}).get("%d_%s" % (player_id, role))
        if entry is None:
            return ("%s was not on the roster snapshot this bundle was built "
                    "from — most likely a call-up who had not appeared yet." % name)
        bar = (self.bundle.get("thresholds") or {}).get(
            "matchup_min_%s_pitches" % role)
        pitches = entry.get("pitches", 0)
        if bar:
            return ("%s has %d tracked pitches against the model's %d-pitch "
                    "threshold, so no projection exists for him yet."
                    % (name, pitches, bar))
        return ("%s has %d tracked pitches — below the model's evidence "
                "threshold, so no projection exists for him yet."
                % (name, pitches))

    def _report_missing(self, matchup: dict, batter: int, pitcher: int,
                        b, p, half, inning) -> bool:
        """Say why no card exists — once per player, not once per at-bat.

        A reliever who faces six hitters produced six identical
        notifications on the first run. The fact is about the player, so
        report it when he appears and stay quiet afterwards.
        """
        if b is None:
            who, pid, role = ((matchup.get("batter") or {}).get("fullName", str(batter)),
                              batter, "batter")
        else:
            who, pid, role = ((matchup.get("pitcher") or {}).get("fullName", str(pitcher)),
                              pitcher, "pitcher")

        reason = self._why_missing(pid, role, who)
        key = (pid, role)
        if key in self.reported_missing:
            self._log("[skip] %s %s %s (already reported)" % (half, inning, who))
            return False
        self.reported_missing.add(key)

        self._log("[skip] %s %s %s" % (half, inning, reason))
        if not self.dry_run and getattr(self, "phone", True):
            notify.push_text("No card · %s" % who, reason, topic=self.topic)
        return True

    # ---- loop -----------------------------------------------------------
    def run(self, max_polls: int | None = None, clock=time.time) -> None:
        self.prime_from_disk()
        polls = 0
        started = clock()
        while max_polls is None or polls < max_polls:
            polls += 1
            if clock() - started > MAX_WATCH_HOURS * 3600:
                self._log("[done] still going after %d hours; stopping" % MAX_WATCH_HOURS)
                return
            try:
                feed = self.fetch()
            except Exception as exc:                      # noqa: BLE001
                # A transient feed failure must not end the night. burrow's
                # IPv6 is documented flaky; retry rather than exit.
                self._log("[warn] feed fetch failed: %s" % exc)
                time.sleep(self.poll_seconds)
                continue

            game_status = feed.get("gameData", {}).get("status", {})
            status = game_status.get("detailedState", "unknown")
            if is_done(game_status):
                self._log("[done] game is %s after %d at-bats" % (status, len(self.seen)))
                self._recap(feed)
                return
            moved_to = rescheduled_to(feed, clock())
            if moved_to:
                self._log("[done] not being played tonight: first pitch moved to %s"
                          % moved_to)
                return

            try:
                self._called_it(feed)
            except Exception as exc:                     # noqa: BLE001
                self._log("[x] called-it check failed: %s" % exc)
            try:
                self._big_moments(feed)
            except Exception as exc:                     # noqa: BLE001
                self._log("[x] big-moment check failed: %s" % exc)
            try:
                self.handle(feed)
            except Exception as exc:                     # noqa: BLE001
                # One bad at-bat must not end the night. A render failure
                # killed the watcher in the 8th inning on 2026-09-15 and
                # took the rest of the game with it, because only fetch()
                # was guarded. The at-bat is already in `seen`, so the loop
                # moves on rather than retrying it forever.
                self.failures += 1
                self._log("[error] at-bat dropped: %s" % exc)
                if not self.dry_run and self.failures <= self.MAX_FAILURE_ALERTS:
                    try:
                        notify.push_text(
                            "Card failed", "A card could not be rendered and was "
                            "skipped; the watcher is still running. %s" % exc,
                            topic=self.topic)
                    except Exception:                    # noqa: BLE001
                        pass                             # never fail inside the handler
            try:
                self._up_next(feed)
            except Exception as exc:                     # noqa: BLE001
                self._log("[upnext] failed: %s" % exc)
            try:
                self._due_up(feed)
            except Exception as exc:                     # noqa: BLE001
                self._log("[dueup] failed: %s" % exc)
            time.sleep(self.poll_seconds)


def rescheduled_to(feed: dict, now: float) -> str | None:
    """The new first pitch, if this game has been moved off tonight.

    Only for a game that has not started (abstract state Preview): one in
    progress past midnight is late, not rescheduled.
    """
    import datetime as dt
    game = feed.get("gameData") or {}
    if (game.get("status") or {}).get("abstractGameState") != "Preview":
        return None
    raw = (game.get("datetime") or {}).get("dateTime")
    if not raw:
        return None
    try:
        first_pitch = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if first_pitch.timestamp() - now > RESCHEDULED_AFTER_HOURS * 3600:
        return raw
    return None


def _latency(feed: dict) -> str:
    """" +23s": time from the at-bat's start in the feed to now - how far
    ahead of (or behind) the first pitch a card lands. The feed's own clock,
    so a poll's lag is included, which is the point."""
    import datetime as dt
    raw = ((((feed.get("liveData") or {}).get("plays") or {}).get("currentPlay") or {})
           .get("about") or {}).get("startTime")
    if not raw:
        return ""
    try:
        start = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return ""
    now = dt.datetime.now(dt.timezone.utc)
    text = " +%ds" % max((now - start).total_seconds(), 0)
    # And from the PREVIOUS at-bat's end - the 10-second goal's measure.
    plays = (feed.get("liveData") or {}).get("plays") or {}
    idx = ((plays.get("currentPlay") or {}).get("about") or {}).get("atBatIndex")
    prev = next((p for p in plays.get("allPlays") or []
                 if (p.get("about") or {}).get("atBatIndex") == (idx or 0) - 1), None)
    raw_end = ((prev or {}).get("about") or {}).get("endTime")
    if idx and raw_end:
        try:
            end = dt.datetime.fromisoformat(raw_end.replace("Z", "+00:00"))
            text += " (prev end +%ds)" % max((now - end).total_seconds(), 0)
        except ValueError:
            pass
    return text


def next_at_bat(feed: dict, upnext: dict) -> dict | None:
    """The feed as it will read when the next at-bat begins, or None when
    there is no next at-bat (the game is over) or no one is named due up.

    Built from a feed whose current play has just completed and the due-up
    read during it (Watcher._up_next). Same half: the on-deck hitter, the
    play's outs, and the bases after the play's runner movements applied to
    the bases before it. Third out: the other club's next hitter against
    its opponent's pitcher, nobody out, bases empty, the half turned over.
    The score is the play's own result, which is final for that play.
    The new play starts at the old one's end, so _latency reads from it.
    """
    live = feed.get("liveData") or {}
    plays = live.get("plays") or {}
    current = plays.get("currentPlay") or {}
    about = current.get("about") or {}
    result = current.get("result") or {}
    line = live.get("linescore") or {}
    runs = line.get("teams") or {}
    away = result.get("awayScore", (runs.get("away") or {}).get("runs") or 0)
    home = result.get("homeScore", (runs.get("home") or {}).get("runs") or 0)
    outs = (current.get("count") or {}).get("outs") or 0
    half, inning = about.get("halfInning"), about.get("inning") or 1
    if inning >= 9 and ((half == "bottom" and home > away)
                        or (outs >= 3 and half == "top" and home > away)
                        or (outs >= 3 and half == "bottom" and away > home)):
        return None
    new_half = outs >= 3
    batter, pitcher = upnext["next" if new_half else "same"]
    if not ((batter or {}).get("id") and (pitcher or {}).get("id")):
        return None
    if new_half:
        half, inning, outs, bases = (("bottom", inning) if half == "top"
                                     else ("top", inning + 1)) + (0, {})
    else:
        bases = dict(upnext.get("bases") or {})
        names = {"1B": "first", "2B": "second", "3B": "third"}
        for runner in current.get("runners") or []:
            who = (runner.get("details") or {}).get("runner") or {}
            move = runner.get("movement") or {}
            if who.get("id") is None:
                continue
            for base in [b for b, r in bases.items() if r.get("id") == who["id"]]:
                del bases[base]
            if move.get("end") in names and not move.get("isOut"):
                bases[names[move["end"]]] = who
    teams = {"away": dict(runs.get("away") or {}, runs=away),
             "home": dict(runs.get("home") or {}, runs=home)}
    virtual_line = dict(line, teams=teams, offense=bases, outs=outs)
    virtual_play = {
        "about": {"atBatIndex": about.get("atBatIndex", -1) + 1, "inning": inning,
                  "halfInning": half, "startTime": about.get("endTime"),
                  "isComplete": False},
        "matchup": {"batter": batter, "pitcher": pitcher},
        "count": {"balls": 0, "strikes": 0, "outs": outs}}
    virtual_live = dict(live, linescore=virtual_line,
                        plays=dict(plays, currentPlay=virtual_play))
    return dict(feed, liveData=virtual_live)


def _since(raw: str | None) -> str:
    """"+14s": seconds from a feed timestamp to now, or "?" without one."""
    import datetime as dt
    if not raw:
        return "?"
    try:
        then = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return "?"
    return "+%ds" % max((dt.datetime.now(dt.timezone.utc) - then).total_seconds(), 0)


def game_state(feed: dict) -> dict:
    """Outs, runners, score and inning as the plate appearance starts, for
    THE ADVICE (comment.game_goals). Read the same way as game_situation:
    outs from the current play's count, runners from the linescore's
    offense, the lead from the batting side's point of view."""
    live = feed.get("liveData") or {}
    line = live.get("linescore") or {}
    about = ((live.get("plays") or {}).get("currentPlay") or {}).get("about") or {}
    count = ((live.get("plays") or {}).get("currentPlay") or {}).get("count") or {}
    outs = count.get("outs")
    if outs is None:
        outs = line.get("outs") or 0
    offense = line.get("offense") or {}
    runs = line.get("teams") or {}
    away = (runs.get("away") or {}).get("runs") or 0
    home = (runs.get("home") or {}).get("runs") or 0
    return {"outs": outs,
            "bases": [b for k, b in (("first", "1B"), ("second", "2B"), ("third", "3B"))
                      if offense.get(k)],
            "lead": (away - home) if about.get("halfInning") == "top" else (home - away),
            "inning": about.get("inning") or 1}


def game_situation(feed: dict) -> str | None:
    """Score, outs and runners as the plate appearance starts.

    "TOR 2 – BAL 1 · 1 out · runner on 2nd". The card's status bar had
    carried "trip 1 through the order", which is true and interests no
    one; this is what makes a card read as live. None when the feed does
    not carry a linescore yet, and the card falls back to the trip.

    Outs come from the current play's count, which at the first sighting
    of an at-bat is the outs it started with; runners from the linescore's
    offense, which names only the bases that are occupied.
    """
    teams = (feed.get("gameData") or {}).get("teams") or {}
    away = (teams.get("away") or {}).get("abbreviation")
    home = (teams.get("home") or {}).get("abbreviation")
    live = feed.get("liveData") or {}
    line = live.get("linescore") or {}
    runs = line.get("teams") or {}
    if not (away and home and runs):
        return None
    score = "%s %d – %s %d" % (away, (runs.get("away") or {}).get("runs") or 0,
                               home, (runs.get("home") or {}).get("runs") or 0)

    count = ((live.get("plays") or {}).get("currentPlay") or {}).get("count") or {}
    outs = count.get("outs")
    if outs is None:
        outs = line.get("outs") or 0
    outs_text = "no outs" if not outs else ("1 out" if outs == 1 else "%d outs" % outs)

    offense = line.get("offense") or {}
    on = [label for key, label in (("first", "1st"), ("second", "2nd"), ("third", "3rd"))
          if offense.get(key)]
    if not on:
        bases = "bases empty"
    elif len(on) == 3:
        bases = "bases loaded"
    elif len(on) == 1:
        bases = "runner on %s" % on[0]
    else:
        bases = "runners on %s & %s" % (on[0], on[1])
    return " · ".join((score, outs_text, bases))


def _ordinal(n) -> str:
    try:
        n = int(n)
    except (TypeError, ValueError):
        return str(n)
    if 10 <= n % 100 <= 20:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return "%d%s" % (n, suffix)
