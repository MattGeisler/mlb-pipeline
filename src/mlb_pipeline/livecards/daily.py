"""The once-a-day entry point: find today's game, prepare it, watch it.

Replaces the per-game handwork the first runs needed - discover the
game_pk, build the bundle, check coverage, hand-edit a crontab entry timed
to first pitch. One cron line now covers every day, including the ones
with no game, where this exits quietly.

WHY THIS IS A HOST PROCESS AND NOT A DAGSTER JOB. The watcher lives for
the length of a game. A Dagster op that blocks for three hours fights the
heartbeat, occupies a run slot, and reports a game as a failed run when it
is simply still going. Dagster already does the part it is good at -
rebuilding agg_matchup_game_card nightly, well before first pitch - so the
cards it serves are current without anything here. This process only reads
that output.

SLEEPING UNTIL FIRST PITCH, rather than being scheduled at it, is what
lets one cron line handle a 1:05pm day game and a 10:10pm west-coast start
without knowing which it is. The schedule is the source of the time, so a
rain delay pushing first pitch back is picked up on the next day's run
rather than being hard-coded wrong today.

SEVERAL CLUBS, ONE PROCESS. The day's games for every club in
config.CARDS_TEAM_IDS are gathered and de-duplicated by game_pk (the
Yankees and the Orioles play each other). Every bundle is built up front,
one after another - bundles read the warehouse, which is single-writer and
Dagster's every two minutes during a game - then each game gets its own
watcher thread that sleeps until its own first pitch. Threads, not
sequence: a 6:35 and a 7:05 overlap, and a watcher that waited for the
previous game to end would miss the next one's first three innings. A
doubleheader is simply two games with two start times.
"""
from __future__ import annotations

import datetime as dt
import json
import threading
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from .. import config

# Baseball's day is an Eastern-time day: a 10:10pm PT first pitch is still
# "tonight" in ET and belongs to the ET date, and the schedule endpoint is
# queried by that date. A fixed -4 offset would be right until November and
# silently wrong after, so use the zone and let it handle the transition.
try:
    from zoneinfo import ZoneInfo
    BALLPARK_TZ = ZoneInfo("America/New_York")
except Exception:                      # pragma: no cover - no tzdata on host
    BALLPARK_TZ = dt.timezone(dt.timedelta(hours=-4))

SCHEDULE_URL = (
    "https://statsapi.mlb.com/api/v1/schedule"
    "?sportId=1&date=%s&teamId=%d&hydrate=probablePitcher"
)

# Regular season plus the postseason rounds. Spring training (S),
# exhibition (E) and all-star (A) are deliberately out: the matchup models
# are built on regular-season data and a spring lineup is mostly players
# who will not clear the evidence thresholds anyway.
PLAYABLE_GAME_TYPES = {"R", "F", "D", "L", "W", "P"}

# Start the watcher this far ahead of first pitch. StatsAPI populates the
# first at-bat during Pre-Game, so this is enough to catch the leadoff
# matchup before a pitch is thrown.
LEAD_MINUTES = 15

# A postseason game's time is often not announced when it first appears
# on the schedule. StatsAPI flags it startTimeTBD and fills gameDate with
# a placeholder (10:33Z, 07:33Z) that is not a time anyone plays at. If
# that is still the case on game day, re-read the schedule this often
# until the time is set, rather than trusting the placeholder.
TBD_RECHECK_SECONDS = 30 * 60

# A game already over needs no watcher.
FINISHED_STATES = {"Final", "Game Over", "Completed Early", "Postponed", "Cancelled"}


@dataclass(frozen=True)
class Game:
    game_pk: int
    first_pitch: dt.datetime          # timezone-aware, UTC
    away: str
    home: str
    status: str
    away_id: int = 0
    home_id: int = 0
    time_tbd: bool = False

    def describe(self) -> str:
        # %-I is a glibc extension and not portable; strip the zero by hand.
        local = self.first_pitch.astimezone(BALLPARK_TZ)
        clock = local.strftime("%I:%M %p").lstrip("0")
        return "%s @ %s, %s ET (game_pk %d)" % (
            self.away, self.home, clock, self.game_pk)


def _fetch_schedule(team_id: int | None, on_date: dt.date) -> dict:
    # team_id None is the whole league's schedule (config.CARDS_ALL_GAMES).
    url = (SCHEDULE_URL % (on_date.isoformat(), team_id) if team_id is not None
           else SCHEDULE_URL.replace("&teamId=%d", "") % on_date.isoformat())
    req = urllib.request.Request(url, headers={"User-Agent": "mlb-pipeline/livecards"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read())


def find_games(team_id: int, on_date: dt.date, fetch=None) -> list[Game]:
    """Today's playable games for this club, earliest first."""
    payload = (fetch or _fetch_schedule)(team_id, on_date)
    games: list[Game] = []
    for date_block in payload.get("dates", []):
        for g in date_block.get("games", []):
            if g.get("gameType") not in PLAYABLE_GAME_TYPES:
                continue
            raw = g.get("gameDate")
            if not raw:
                continue
            # "...Z" is not something fromisoformat accepted before 3.11,
            # and this runs on whatever the host venv happens to be.
            first_pitch = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
            games.append(Game(
                game_pk=int(g["gamePk"]),
                first_pitch=first_pitch,
                away=g["teams"]["away"]["team"]["name"],
                home=g["teams"]["home"]["team"]["name"],
                status=g.get("status", {}).get("detailedState", "unknown"),
                away_id=int(g["teams"]["away"]["team"].get("id") or 0),
                home_id=int(g["teams"]["home"]["team"].get("id") or 0),
                time_tbd=bool(g.get("status", {}).get("startTimeTBD")),
            ))
    games.sort(key=lambda x: x.first_pitch)
    return games


def coverage_summary(bundle: dict, limit: int = 6) -> str:
    """One notification's worth of "who has no card tonight"."""
    uncovered = bundle.get("uncovered") or {}
    if not uncovered:
        return "Every rostered player on both clubs has a card."
    thresholds = bundle.get("thresholds") or {}
    lines = []
    for entry in sorted(uncovered.values(),
                        key=lambda e: (e["role"], -e["pitches"]))[:limit]:
        bar = thresholds.get("matchup_min_%s_pitches" % entry["role"])
        lines.append("%s (%s, %d pitches%s)" % (
            entry["name"], entry["role"], entry["pitches"],
            "/%d" % bar if bar else ""))
    more = len(uncovered) - len(lines)
    if more > 0:
        lines.append("and %d more" % more)
    return "No card for: " + "; ".join(lines)


# The pregame "3 matchups to watch" post goes this long before first pitch.
PREGAME_MINUTES = 60


def seconds_until_start(game: Game, now: dt.datetime,
                        lead_minutes: int = LEAD_MINUTES) -> float:
    """How long to wait before starting the watcher. Never negative.

    Zero means "already time" - which is the right answer for a run that
    starts late, whether because cron fired behind schedule or because the
    box was rebooting. The watcher tolerates a game already in progress;
    it primes from the cards already on disk.
    """
    target = game.first_pitch - dt.timedelta(minutes=lead_minutes)
    return max((target - now).total_seconds(), 0.0)


def await_start_time(game: Game, on_date: dt.date, sleeper, now_fn,
                     fetch=None, log=print) -> Game | None:
    """The game with its real first pitch, once the schedule has one.

    A placeholder time taken at face value fails both ways. One already past
    sends the pregame post at 10am and starts the watcher then, and
    MAX_WATCH_HOURS ends it before an 8pm first pitch. One still in the
    future sleeps through the real start. None if the day ends with no
    time, or the game drops off the schedule or finishes.
    """
    day_end = dt.datetime.combine(on_date + dt.timedelta(days=1), dt.time(2),
                                  tzinfo=BALLPARK_TZ)
    while game.time_tbd:
        if now_fn() >= day_end:
            return None
        log("start time not announced yet; checking again in %d min"
            % (TBD_RECHECK_SECONDS // 60))
        sleeper(TBD_RECHECK_SECONDS)
        team = game.home_id or game.away_id
        fresh = [g for g in find_games(team, on_date, fetch=fetch)
                 if g.game_pk == game.game_pk]
        if not fresh or fresh[0].status.split(":")[0].strip() in FINISHED_STATES:
            return None
        game = fresh[0]
    return game


def gather_games(team_ids, on_date: dt.date, fetch=None) -> list[Game]:
    """Every club's games today, each game once, earliest first."""
    seen: dict[int, Game] = {}
    for team_id in team_ids:
        for game in find_games(team_id, on_date, fetch=fetch):
            seen.setdefault(game.game_pk, game)
    return sorted(seen.values(), key=lambda g: g.first_pitch)


def short_label(game: Game) -> str:
    """"TOR@BAL 824785" - enough to tell interleaved log lines apart."""
    from .widecard import TEAMS

    def abbr(team_id: int, name: str) -> str:
        return TEAMS.get(team_id, ((name or "?")[:3].upper(),))[0]
    return "%s@%s %d" % (abbr(game.away_id, game.away),
                         abbr(game.home_id, game.home), game.game_pk)


def run_daily(team_id: int | None = None, on_date: dt.date | None = None,
              topic: str | None = None, lead_minutes: int = LEAD_MINUTES,
              season: int | None = None, dry_run: bool = False,
              sleeper=time.sleep, now_fn=None, fetch=None,
              team_ids=None) -> int:
    """Prepare and watch every one of today's games. Returns an exit code."""
    from . import bundle as bundle_mod
    from . import notify, render
    from .watch import Watcher

    team_ids = list(team_ids or ([team_id] if team_id else config.CARDS_TEAM_IDS))
    now_fn = now_fn or (lambda: dt.datetime.now(dt.timezone.utc))
    on_date = on_date or now_fn().astimezone(BALLPARK_TZ).date()
    season = season or on_date.year

    # Every MLB game, or only the listed clubs' (config.CARDS_ALL_GAMES).
    games = gather_games([None] if config.CARDS_ALL_GAMES else team_ids, on_date,
                         fetch=fetch)
    playable = [g for g in games
                if g.status.split(":")[0].strip() not in FINISHED_STATES]
    if not playable:
        # The common case across a season: an off-day. Exiting quietly is
        # the point - a notification every no-op day trains you to ignore
        # the ones that matter.
        print("[daily] no playable game for teams %s on %s (%d scheduled)"
              % (",".join(map(str, team_ids)), on_date, len(games)), flush=True)
        return 0

    # Fail on the host's problem before spending time on a bundle. A card
    # that cannot render is the failure mode worth catching earliest, and
    # both of these self-heal so a rebuilt host needs no hand-holding.
    render.preflight()
    ensure_fonts()

    # Every bundle first, in sequence: they read the single-writer
    # warehouse, and doing them now means none is built mid-game.
    # Whether X will take posts today, asked once and told in each
    # heartbeat for a posting club - so a blocked account is
    # known at 10am, not at first pitch.
    x_line = ""
    if not dry_run and (config.CARDS_ALL_GAMES or any(
            {g.away_id, g.home_id} & set(config.CARDS_TWEET_TEAM_IDS) for g in playable)):
        try:
            from . import xpost
            ok, detail = xpost.can_post()
            x_line = {True: "\nX posting: open ✅",
                      False: "\nX posting: BLOCKED ⛔ - %s" % detail,
                      None: "\nX posting: unknown - %s" % detail}[ok]
        except Exception as exc:                          # noqa: BLE001
            x_line = "\nX posting: unknown - %s" % exc
        print("[daily]%s" % x_line.replace("\n", " "), flush=True)

    prepared = []
    for game in playable:
        print("[daily] preparing %s" % game.describe(), flush=True)
        path = config.cards_bundle_path(game.game_pk)
        try:
            data = bundle_mod.build(game.game_pk, season, path)
        except (Exception, SystemExit) as exc:            # noqa: BLE001
            # One game with no precomputed cards must not cost the rest of
            # the slate theirs - more likely now that every game is built.
            print("[daily] no bundle for %d, not watching it: %s" % (game.game_pk, exc),
                  flush=True)
            continue
        summary = coverage_summary(data)
        print("[daily] %d cards | %s" % (len(data["cards"]), summary), flush=True)
        # Listed clubs' schedules only: every game is theirs by construction.
        followed = (not config.CARDS_ALL_GAMES
                    or bool({game.away_id, game.home_id} & set(team_ids)))
        if not dry_run and followed:
            # The heartbeat. Silence now means something is wrong, rather
            # than being indistinguishable from an off-day.
            notify.push_text(
                "Cards ready · %s @ %s" % (game.away, game.home),
                "%d cards built for game %d.\n%s%s"
                % (len(data["cards"]), game.game_pk, summary,
                   x_line if {game.away_id, game.home_id}
                   & set(config.CARDS_TWEET_TEAM_IDS) else ""),
                topic=topic, tags="white_check_mark")
        prepared.append((game, path))

    if dry_run:
        # Report the waits rather than serving them. A dry run against
        # tomorrow's date would otherwise sleep for a day, which makes the
        # one command you would use to check the setup useless.
        for game, _path in prepared:
            if game.time_tbd:
                print("[daily] dry run: start time TBD for %d; would re-check the "
                      "schedule every %d min" % (game.game_pk, TBD_RECHECK_SECONDS // 60),
                      flush=True)
                continue
            print("[daily] dry run: would sleep %.0f min, then watch %d"
                  % (seconds_until_start(game, now_fn(), lead_minutes) / 60,
                     game.game_pk), flush=True)
        return 0

    def watch_one(game: Game, path: Path) -> None:
        label = short_label(game)
        try:
            # Before anything is timed off first pitch - the pregame post
            # included - make sure first pitch is a real time.
            if game.time_tbd:
                game = await_start_time(
                    game, on_date, sleeper, now_fn, fetch=fetch,
                    log=lambda line: print("[%s] %s" % (label, line), flush=True))
                if game is None:
                    print("[%s] no start time announced and not playing today; "
                          "not watching" % label, flush=True)
                    return
            # The pregame post an hour out, for a club that posts to X. It
            # opens the game's thread; the live cards reply under it.
            if {game.away_id, game.home_id} & set(config.CARDS_TWEET_TEAM_IDS):
                wait = seconds_until_start(game, now_fn(), PREGAME_MINUTES)
                if wait:
                    print("[%s] sleeping %.0f min until the pregame post"
                          % (label, wait / 60), flush=True)
                    sleeper(wait)
                try:
                    from . import pregame
                    pregame.run(game.game_pk, path, config.CARDS_WORK_DIR,
                                config.CARDS_FONTS_PATH.read_text(encoding="utf-8"),
                                log=lambda m: print("[%s] %s" % (label, m), flush=True))
                except Exception as exc:                  # noqa: BLE001
                    print("[%s] [pregame] not posted: %s" % (label, exc), flush=True)
            wait = seconds_until_start(game, now_fn(), lead_minutes)
            if wait:
                print("[%s] sleeping %.0f min until %d minutes before first pitch"
                      % (label, wait / 60, lead_minutes), flush=True)
                sleeper(wait)
            Watcher(game_pk=game.game_pk, bundle_path=path,
                    work_dir=config.CARDS_WORK_DIR,
                    fonts_path=config.CARDS_FONTS_PATH,
                    topic=topic, label=label).run()
        except Exception as exc:                          # noqa: BLE001
            # One game's watcher dying must not take the others with it.
            print("[%s] [error] watcher stopped: %s" % (label, exc), flush=True)
            try:
                notify.push_text("Watcher stopped · %s @ %s" % (game.away, game.home),
                                 "No more cards for game %d tonight: %s"
                                 % (game.game_pk, exc), topic=topic)
            except Exception:                              # noqa: BLE001
                pass

    threads = [threading.Thread(target=watch_one, args=(game, path),
                                name="watch-%d" % game.game_pk)
               for game, path in prepared]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return 0


def ensure_fonts(path: Path | None = None) -> bool:
    """Generate the embedded-font CSS if it is missing.

    It lives outside the repo because it is 300 KB of base64 that would
    bloat every clone, which means a rebuilt host has no copy and cards
    render in a system fallback - wrong, but not obviously broken. Checked
    here so that failure cannot be silent.
    """
    path = path or config.CARDS_FONTS_PATH
    if path.exists() and path.stat().st_size > 1000:
        return False
    import subprocess
    import sys
    script = Path(__file__).resolve().parents[3] / "scripts" / "fetch_card_fonts.py"
    print("[daily] fonts.css missing; generating", flush=True)
    subprocess.run([sys.executable, str(script), str(path)], check=True, timeout=300)
    return True
