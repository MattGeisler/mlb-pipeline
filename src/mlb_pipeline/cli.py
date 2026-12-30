from __future__ import annotations

import os
import sys
import time

import click
import requests

from mlb_pipeline.completeness import CompletenessError, assert_complete, check_game
from mlb_pipeline.config import DEFAULT_TEAM_ID, WAREHOUSE_PATH
from mlb_pipeline.ingest import feed_live, savant_gf
from mlb_pipeline.ingest.schedule import fetch_schedule


@click.group()
def cli() -> None:
    """MLB pitch-level ingestion — bronze layer only."""


@cli.command()
@click.option("--start", "start_date", required=True, help="YYYY-MM-DD")
@click.option("--end", "end_date", required=True, help="YYYY-MM-DD")
@click.option("--team-id", default=DEFAULT_TEAM_ID, show_default=True)
def schedule(start_date: str, end_date: str, team_id: int) -> None:
    """Land the schedule control table for a date range and list game_pks."""
    games = fetch_schedule(team_id, start_date, end_date)
    for g in games:
        click.echo(f"{g.game_pk}\t{g.official_date}\t{g.game_type}\t{g.status}")
    click.echo(f"# {len(games)} games", err=True)


@cli.command()
@click.argument("game_pk", type=int)
@click.option(
    "--verify/--no-verify",
    default=True,
    help="Cross-check pitch count against StatsAPI feed/live before accepting.",
)
def game(game_pk: int, verify: bool) -> None:
    """Ingest one game's pitch-level bronze via Savant /gf, with a completeness guard."""
    savant_payload = savant_gf.fetch_game(game_pk)

    if not verify:
        click.echo(f"game_pk={game_pk}: landed, unverified ({savant_gf.pitch_count(savant_payload)} pitches)")
        return

    feed_payload = feed_live.fetch_game_feed(game_pk)
    try:
        result = check_game(game_pk, savant_payload, feed_payload)
        assert_complete(result)
    except CompletenessError as exc:
        click.echo(f"FAIL {exc}", err=True)
        sys.exit(1)

    click.echo(f"OK game_pk={game_pk}: {result.savant_pitch_count} pitches, verified against StatsAPI")


@cli.command()
@click.option("--start", "start_date", required=True, help="YYYY-MM-DD")
@click.option("--end", "end_date", required=True, help="YYYY-MM-DD")
@click.option("--team-id", default=DEFAULT_TEAM_ID, show_default=True)
@click.option("--all-teams", is_flag=True, default=False, help="League-wide: omit the teamId filter entirely.")
@click.option("--final-only/--all-statuses", default=True)
@click.option(
    "--regular-and-postseason-only/--include-spring-and-exhibition",
    default=True,
    help="Skip game_type S (spring) and E (exhibition) per-game pulls. The schedule control table itself always lands every game_type unmodified.",
)
@click.option(
    "--skip-existing/--refetch-existing",
    default=True,
    help="Skip a game_pk whose savant_gf bronze file already exists - makes a large backfill resumable after an interruption.",
)
def backfill(
    start_date: str,
    end_date: str,
    team_id: int,
    all_teams: bool,
    final_only: bool,
    regular_and_postseason_only: bool,
    skip_existing: bool,
) -> None:
    """Ingest every game in a date range: schedule, then each game_pk."""
    from mlb_pipeline.bronze import partition_exists

    games = fetch_schedule(None if all_teams else team_id, start_date, end_date)
    if final_only:
        games = [g for g in games if g.is_final]
    if regular_and_postseason_only:
        games = [g for g in games if g.game_type not in ("S", "E")]

    skipped = 0
    failures: list[int] = []
    for g in games:
        # Both bronze artifacts must exist, not just savant_gf - a run
        # that gets killed mid-write (verified live: a SIGKILL during an
        # earlier backfill attempt left an empty statsapi_feed directory
        # for one game_pk, savant_gf already complete) would otherwise
        # skip that game forever, since only savant_gf was checked.
        if skip_existing and partition_exists("savant_gf", game_pk=str(g.game_pk)) and partition_exists(
            "statsapi_feed", game_pk=str(g.game_pk)
        ):
            skipped += 1
            continue
        try:
            savant_payload = savant_gf.fetch_game(g.game_pk)
            feed_payload = feed_live.fetch_game_feed(g.game_pk)
            result = check_game(g.game_pk, savant_payload, feed_payload)
            assert_complete(result)
            click.echo(f"OK   {g.game_pk} {g.official_date} {result.savant_pitch_count} pitches")
        except CompletenessError as exc:
            click.echo(f"FAIL {g.game_pk} {g.official_date} {exc}", err=True)
            failures.append(g.game_pk)
        except requests.exceptions.RequestException as exc:
            # Transient network failure (burrow's outbound IPv6 is known
            # flaky - CLAUDE.md's "Operating the pipeline" section) must
            # not kill a multi-thousand-game backfill over one bad
            # request. Log it as a failure and keep going; re-running
            # this command later picks the game back up via skip-existing.
            click.echo(f"FAIL {g.game_pk} {g.official_date} network error: {exc}", err=True)
            failures.append(g.game_pk)

    attempted = len(games) - skipped
    click.echo(
        f"# {attempted - len(failures)}/{attempted} games landed cleanly"
        f" ({skipped} already present, skipped)",
        err=True,
    )
    if failures:
        click.echo(f"# failed game_pks: {failures}", err=True)
        sys.exit(1)


@cli.command("backfill-bat")
@click.option("--start", "start_date", required=True, help="YYYY-MM-DD")
@click.option("--end", "end_date", required=True, help="YYYY-MM-DD")
@click.option(
    "--skip-existing/--refetch-existing",
    default=True,
    help="Skip a game_pk whose savant_bat bronze already exists (resumable).",
)
def backfill_bat(start_date: str, end_date: str, skip_existing: bool) -> None:
    """Land bat tracking (Savant search CSV) for every Final game in a range.

    League-wide, regular season and postseason only. One request per game,
    so a full season is ~2,400 requests at the 1/s politeness floor plus
    Savant's own CSV time. Run `mlb-ingest build-ods` afterwards (or wait
    for the nightly reconciliation) to load it.
    """
    from mlb_pipeline.bronze import partition_exists
    from mlb_pipeline.ingest import savant_bat

    games = [
        g for g in fetch_schedule(None, start_date, end_date)
        if g.is_final and g.game_type not in ("S", "E")
    ]
    skipped, empty, failures = 0, [], []
    for g in games:
        if skip_existing and partition_exists(
            savant_bat.SOURCE, filename=savant_bat.FILENAME, game_pk=str(g.game_pk)
        ):
            skipped += 1
            continue
        try:
            rows = savant_bat.fetch_game(g.game_pk)
        except requests.exceptions.RequestException as exc:
            click.echo(f"FAIL {g.game_pk} {g.official_date} network error: {exc}", err=True)
            failures.append(g.game_pk)
            continue
        if rows:
            click.echo(f"OK   {g.game_pk} {g.official_date} {rows} rows")
        else:
            click.echo(f"NONE {g.game_pk} {g.official_date} no rows from Savant", err=True)
            empty.append(g.game_pk)

    attempted = len(games) - skipped
    click.echo(
        f"# {attempted - len(failures) - len(empty)}/{attempted} games landed"
        f" ({skipped} already present, {len(empty)} empty)",
        err=True,
    )
    if failures:
        click.echo(f"# failed game_pks: {failures}", err=True)
        sys.exit(1)


@cli.command()
@click.option("--lookback-days", default=1, show_default=True)
@click.option(
    "--require-final/--no-require-final",
    default=False,
    help="Assert completeness on Final games. Off for realtime (partial counts expected mid-game), on for nightly reconciliation.",
)
@click.option("--team-id", default=DEFAULT_TEAM_ID, show_default=True)
def sync(lookback_days: int, require_final: bool, team_id: int) -> None:
    """Ingest whatever's Live or Final in [today - lookback_days, today + 1].

    This is what the Dagster schedules call: --lookback-days 1
    --no-require-final every ~15 min, --lookback-days 7 --require-final
    nightly.
    """
    from mlb_pipeline.sync import run_sync

    result = run_sync(lookback_days=lookback_days, require_final=require_final, team_id=team_id)
    click.echo(str(result))
    if result.games_failed:
        sys.exit(1)


@cli.command("build-ods")
@click.option(
    "--game-pk",
    "game_pks",
    type=int,
    multiple=True,
    help=(
        "Rebuild only these games' ODS rows (repeatable) instead of the whole "
        "bronze layer. Default is a full rebuild - use that after a backfill, "
        "which writes bronze without going through sync."
    ),
)
def build_ods(game_pks: tuple[int, ...]) -> None:
    """Migrate bronze JSON into ODS tables in the DuckDB warehouse."""
    from mlb_pipeline import ods

    counts = ods.build_all(game_pks=list(game_pks) or None)
    for table, n in counts.items():
        click.echo(f"{table}: {n} rows")
    click.echo(f"warehouse: {WAREHOUSE_PATH}", err=True)


@cli.command()
@click.argument("query")
@click.option(
    "--read-write",
    is_flag=True,
    default=False,
    help="Open read-write instead of read-only. Needed only for DDL/DML, not SELECT.",
)
def sql(query: str, read_write: bool) -> None:
    """Run an ad hoc SQL query against the warehouse and print the result."""
    from mlb_pipeline.ods import get_connection

    con = get_connection(read_only=not read_write)
    try:
        con.sql(query).show(max_rows=200)
    finally:
        con.close()


@cli.command()
def shell() -> None:
    """Interactive SQL prompt against the warehouse (read-only).

    Enter a query, end it with ';', hit enter. \\q or Ctrl-D to quit.
    Read-only so a browsing session left open overnight can't block a
    later build-ods/dbt run from taking the write lock.
    """
    from mlb_pipeline.ods import get_connection

    con = get_connection(read_only=True)
    click.echo(f"Connected read-only to {WAREHOUSE_PATH}. End statements with ';'. \\q to quit.")
    buffer = ""
    try:
        while True:
            try:
                line = click.prompt("di/ods>" if not buffer else "    ->", prompt_suffix=" ")
            except (EOFError, click.exceptions.Abort):
                break

            if not buffer and line.strip() in ("\\q", "quit", "exit"):
                break
            if not line.strip():
                continue

            buffer = f"{buffer} {line}".strip()
            if not buffer.endswith(";"):
                continue

            query = buffer[:-1]
            buffer = ""
            try:
                con.sql(query).show(max_rows=200)
            except Exception as exc:  # noqa: BLE001 - surface any duckdb error and keep the session alive
                click.echo(f"error: {exc}", err=True)
    finally:
        con.close()
        click.echo("")


@cli.command()
def ui() -> None:
    """Start DuckDB's web UI against the warehouse, loopback only.

    Binds to localhost:4213 on this machine (burrow) - reach it from
    elsewhere with an SSH tunnel: ssh -L 4213:localhost:4213 <host>.

    Read-write, not read-only: the ui extension keeps its own query
    history/state in a _duckdb_ui catalog inside the same database file,
    and fails to start read-only ("Catalog _duckdb_ui does not exist")
    since it can't create that catalog. This means the UI holds the
    single-writer lock for as long as it runs - stop it (Ctrl-C, or
    pkill -f 'mlb_pipeline.cli ui') before running build-ods or dbt.
    """
    from mlb_pipeline.ods import get_connection

    con = get_connection(read_only=False)
    con.sql("INSTALL ui")
    con.sql("LOAD ui")
    (started,) = con.sql("CALL start_ui_server()").fetchone()
    click.echo(started)
    click.echo("Read-write - holds the single-writer lock. Press Ctrl-C to stop.", err=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass
    finally:
        con.close()


@cli.command("export-api")
def export_api() -> None:
    """Export gold aggregates to JSON for the site to fetch at runtime."""
    from mlb_pipeline.export import API_ROOT, export_all

    counts = export_all()
    for filename, n in counts.items():
        click.echo(f"{filename}: {n} rows")
    click.echo(f"exported to: {API_ROOT}", err=True)


@cli.group()
def cards() -> None:
    """Live matchup-card push: bundle a game, then watch it."""


@cards.command("bundle")
@click.argument("game_pk", type=int)
@click.option("--season", default=2026, show_default=True)
@click.option("--out", default=None, help="Defaults to $MLB_CARDS_ROOT/<game_pk>.json")
def cards_bundle(game_pk: int, season: int, out: str | None) -> None:
    """Freeze one game's precomputed scorecards to JSON. Run before first pitch."""
    from pathlib import Path

    from mlb_pipeline.config import cards_bundle_path
    from mlb_pipeline.livecards import bundle as bundle_mod

    path = Path(out) if out else cards_bundle_path(game_pk)
    data = bundle_mod.build(game_pk, season, path)
    click.echo(
        f"{path}: {len(data['cards'])} cards, "
        f"{len(data['batters'])} batters, {len(data['pitchers'])} pitchers"
    )


@cards.command("daily")
@click.option("--team-id", "team_ids", multiple=True, type=int,
              help="Repeatable. Defaults to MLB_CARDS_TEAMS (Orioles, Yankees, Dodgers).")
@click.option("--date", "on_date", default=None,
              help="YYYY-MM-DD in Eastern time. Defaults to today.")
@click.option("--topic", default=None, help="ntfy topic for cards and the heartbeat.")
@click.option("--lead-minutes", default=None, type=int,
              help="Start the watcher this long before first pitch.")
@click.option("--dry-run", is_flag=True,
              help="Discover and prepare, but do not push or watch.")
def cards_daily(team_ids, on_date, topic, lead_minutes, dry_run):
    """Find today's games, prepare their cards, and watch them. One cron line.

    Every game any of the clubs plays, each once, watched in parallel.
    Exits quietly on an off-day, so this is safe to run every morning.
    """
    import datetime as dt

    from mlb_pipeline.livecards import daily

    parsed = dt.date.fromisoformat(on_date) if on_date else None
    raise SystemExit(daily.run_daily(
        team_ids=list(team_ids) or None, on_date=parsed, topic=topic,
        lead_minutes=lead_minutes if lead_minutes is not None else daily.LEAD_MINUTES,
        dry_run=dry_run))


@cards.command("coverage")
@click.argument("game_pk", type=int)
@click.option("--lineup/--no-lineup", default=True,
              help="Also check the posted lineup, if StatsAPI has one yet.")
def cards_coverage(game_pk: int, lineup: bool) -> None:
    """Report who in tonight's game will NOT have a card, and why.

    Run this after `cards bundle` and before first pitch. Every gap it
    prints is a gap you would otherwise discover as a notification in the
    seventh inning.
    """
    import json
    import urllib.request

    from mlb_pipeline.config import cards_bundle_path
    from mlb_pipeline.livecards import render

    bundle = render.load_bundle(cards_bundle_path(game_pk))
    uncovered = bundle.get("uncovered") or {}
    thresholds = bundle.get("thresholds") or {}

    click.echo(f"bundle: {len(bundle['cards'])} cards, "
               f"{len(bundle['batters'])} batters, {len(bundle['pitchers'])} pitchers")
    if thresholds:
        click.echo("thresholds: " + ", ".join(f"{k}={v}" for k, v in thresholds.items()))

    if not uncovered:
        click.echo("\nEvery rostered player on both clubs has a projection.")
    else:
        click.echo(f"\n{len(uncovered)} rostered player(s) have NO projection:")
        for entry in sorted(uncovered.values(),
                            key=lambda e: (e["team"], e["role"], -e["pitches"])):
            bar = thresholds.get(f"matchup_min_{entry['role']}_pitches")
            short = f" (needs {bar})" if bar else ""
            click.echo(f"  team {entry['team']:>3}  {entry['role']:<8} "
                       f"{entry['name']:<26} {entry['pitches']:>4} pitches{short}"
                       f"  last seen {entry['last_appeared']}")

    if not lineup:
        return

    # The lineup is the sharper test: a rostered player with no card only
    # matters if he actually plays, and a STARTER with no card is the case
    # worth knowing about before first pitch rather than during it.
    url = (f"https://statsapi.mlb.com/api/v1.1/game/{game_pk}/feed/live")
    try:
        with urllib.request.urlopen(url, timeout=30) as resp:
            feed = json.loads(resp.read())
    except Exception as exc:                            # noqa: BLE001
        click.echo(f"\ncould not fetch the lineup: {exc}", err=True)
        return

    teams = feed.get("liveData", {}).get("boxscore", {}).get("teams", {})
    gaps = 0
    for side in ("away", "home"):
        team = teams.get(side, {})
        order = team.get("battingOrder") or []
        players = team.get("players", {})
        name = team.get("team", {}).get("name", side)
        if not order:
            click.echo(f"\n{name}: no lineup posted yet")
            continue
        missing = [players.get(f"ID{pid}", {}).get("person", {}).get("fullName", pid)
                   for pid in order if str(pid) not in bundle["batters"]]
        click.echo(f"\n{name}: {len(order) - len(missing)}/{len(order)} "
                   f"of the posted lineup have cards")
        for who in missing:
            click.echo(f"  NO CARD: {who}")
        gaps += len(missing)

    if gaps:
        raise SystemExit(1)


@cards.command("sample")
@click.argument("game_pk", type=int)
@click.option("--batter", type=int, required=True)
@click.option("--pitcher", type=int, required=True)
@click.option("--tto", type=int, default=1, show_default=True)
@click.option("--state", default="Sample card", help="Status-bar text.")
@click.option("--send/--no-send", default=False, help="Push it to ntfy.")
@click.option("--topic", default=None)
def cards_sample(game_pk: int, batter: int, pitcher: int, tto: int, state: str,
                 send: bool, topic: str | None) -> None:
    """Render one card to PNG, optionally pushing it. Use to test before a game."""
    from mlb_pipeline.config import CARDS_FONTS_PATH, CARDS_WORK_DIR, cards_bundle_path
    from mlb_pipeline.livecards import notify, render

    bundle = render.load_bundle(cards_bundle_path(game_pk))
    fonts = CARDS_FONTS_PATH.read_text()
    html_text = render.build_html(bundle, batter, pitcher, tto, state, fonts)
    png = render.to_png(html_text, CARDS_WORK_DIR,
                        f"sample_{batter}_{pitcher}_{tto}")
    click.echo(f"{png} ({png.stat().st_size:,} bytes)")

    if send:
        b = bundle["batters"][str(batter)]
        p = bundle["pitchers"][str(pitcher)]
        proj = dict(zip(render.OUTCOMES, bundle["cards"][f"{batter}_{pitcher}"]["t"][str(tto)]))
        status, _ = notify.push_png(
            png, f"{b['name']} vs {p['name']}",
            f"{state} — K {proj['K']:.0f}% · BB {proj['BB']:.0f}% · "
            f"hit {proj['HIT']:.0f}% · HR {proj['HR']:.0f}%",
            topic=topic)
        click.echo(f"ntfy: HTTP {status}")


@cards.command("post")
@click.argument("game_pk", type=int)
@click.option("--batter", type=int, required=True)
@click.option("--pitcher", type=int, required=True)
@click.option("--tto", type=int, default=1, show_default=True)
@click.option("--state", default="Matchup", help="Status-bar text.")
@click.option("--situation", default=None,
              help='Score, outs, runners, e.g. "TOR 2 – BAL 1 · 1 out · runner on 2nd".')
@click.option("--bat-today", default=None, help="Batter's line tonight.")
@click.option("--pit-today", default=None, help="Pitcher's line tonight.")
@click.option("--send/--no-send", default=False, help="Push it to ntfy.")
@click.option("--topic", default=None)
def cards_post(game_pk: int, batter: int, pitcher: int, tto: int, state: str,
               situation: str | None,
               bat_today: str | None, pit_today: str | None,
               send: bool, topic: str | None) -> None:
    """Render one matchup as a 1600x900 card, shaped for posting.

    The tall card stays the one the live watcher pushes; this is the
    format a timeline shows uncropped. Rendered on demand rather than
    once per plate appearance, because a night has seventy-odd of those
    and nobody posts seventy-odd images.
    """
    from mlb_pipeline.config import CARDS_FONTS_PATH, CARDS_WORK_DIR, cards_bundle_path
    from mlb_pipeline.livecards import notify, render, widecard

    bundle = render.load_bundle(cards_bundle_path(game_pk))
    fonts = CARDS_FONTS_PATH.read_text()
    proj = dict(zip(render.OUTCOMES,
                    bundle["cards"][f"{batter}_{pitcher}"]["t"][str(min(max(tto, 1), 3))]))
    commentary = render.commentary_for(bundle, batter, pitcher, tto, proj)

    html_text = widecard.build_html(
        bundle, batter, pitcher, tto, state, fonts,
        bat_today=bat_today, pit_today=pit_today, situation=situation)
    # trim=False: this card is 16:9 by design, and cropping it is what the
    # shape exists to avoid.
    name = f"post_{batter}_{pitcher}_{tto}"
    png = render.to_png(html_text, CARDS_WORK_DIR, name,
                        width=widecard.WIDTH, height=widecard.HEIGHT, trim=False)
    # The read is the post's text, not part of the image: saved beside it
    # so the two travel together.
    text = widecard.post_text(commentary[0])
    (CARDS_WORK_DIR / f"{name}.txt").write_text(text + "\n", encoding="utf-8")
    click.echo(f"{png} ({png.stat().st_size:,} bytes) · read={commentary[2]}")
    click.echo(f"post text ({len(text)} chars): {text}")

    if send:
        b = bundle["batters"][str(batter)]
        p = bundle["pitchers"][str(pitcher)]
        status, _ = notify.push_png(png, f"{b['name']} vs {p['name']}", text,
                                    topic=topic)
        click.echo(f"ntfy: HTTP {status}")


@cards.command("tweet")
@click.argument("game_pk", type=int)
@click.option("--batter", type=int, required=True)
@click.option("--pitcher", type=int, required=True)
@click.option("--tto", type=int, default=1, show_default=True)
@click.option("--state", default="Matchup", help="Status-bar text.")
@click.option("--situation", default=None,
              help='Score, outs, runners, e.g. "TOR 2 – BAL 1 · 1 out · runner on 2nd".')
@click.option("--text", "override_text", default=None,
              help="Post this instead of the model's read.")
@click.option("--yes", "really_post", is_flag=True,
              help="Actually post. Without it this is a dry run.")
def cards_tweet(game_pk: int, batter: int, pitcher: int, tto: int, state: str,
                situation: str | None, override_text: str | None,
                really_post: bool) -> None:
    """Post one matchup's card to X as the card's account.

    A DRY RUN unless --yes: renders the card, checks the stored token
    belongs to the account the card is branded for, and prints exactly
    what would be posted. A public post is not something to make by
    accident, so asking for it has to be explicit every time.
    """
    from mlb_pipeline.config import CARDS_FONTS_PATH, CARDS_HANDLE, CARDS_WORK_DIR, cards_bundle_path
    from mlb_pipeline.livecards import render, widecard, xpost

    # Credentials first: there is no point rendering for an account we
    # cannot post as, and a wrong account is the worst possible mistake.
    handle = xpost.whoami()
    expected = CARDS_HANDLE.lstrip("@")
    if handle.lower() != expected.lower():
        raise click.ClickException(
            "the stored X token posts as @%s, but the card is branded @%s - "
            "refusing" % (handle or "?", expected))
    click.echo(f"X account: @{handle}")

    bundle = render.load_bundle(cards_bundle_path(game_pk))
    fonts = CARDS_FONTS_PATH.read_text()
    proj = dict(zip(render.OUTCOMES,
                    bundle["cards"][f"{batter}_{pitcher}"]["t"][str(min(max(tto, 1), 3))]))
    html_text = widecard.build_html(bundle, batter, pitcher, tto, state, fonts,
                                    situation=situation)
    name = f"tweet_{batter}_{pitcher}_{tto}"
    png = render.to_png(html_text, CARDS_WORK_DIR, name,
                        width=widecard.WIDTH, height=widecard.HEIGHT, trim=False)
    if override_text is not None:
        text = widecard.post_text(override_text)
    else:
        text = widecard.post_text(widecard.expectation(
            render.commentary_for(bundle, batter, pitcher, tto, proj)))
    click.echo(f"card: {png} ({png.stat().st_size:,} bytes)")
    click.echo(f"text ({len(text)} chars): {text}")

    if not really_post:
        click.echo("dry run: nothing posted (add --yes to post)")
        return
    click.echo(f"posted: {xpost.post(text, png)}")


@cli.group()
def x() -> None:
    """The card's X account: one-time authorisation and checks."""


@x.command("authorize")
@click.option("--port", default=8765, show_default=True,
              help="Local port for the browser's redirect back.")
def x_authorize(port: int) -> None:
    """Authorise the app to post as the card's account. Run once, by hand.

    Run it on burrow through an SSH tunnel so your browser's redirect
    reaches it:  ssh -L 8765:127.0.0.1:8765 burrow  then this.
    Open the printed link, sign in AS THE CARD'S ACCOUNT, approve. The
    tokens are written straight to the secrets file and never printed.
    The client id and secret are asked for here, in your own terminal,
    with the secret hidden - they are not arguments, so they never land in
    shell history.
    """
    import secrets as pysecrets
    import urllib.parse
    from http.server import BaseHTTPRequestHandler, HTTPServer

    from mlb_pipeline.livecards import xpost

    client_id = os.environ.get("MLB_X_CLIENT_ID") or click.prompt("OAuth 2.0 client ID")
    client_secret = (os.environ.get("MLB_X_CLIENT_SECRET")
                     or click.prompt("OAuth 2.0 client secret (blank for a public client)",
                                     default="", show_default=False, hide_input=True))
    redirect_uri = f"http://127.0.0.1:{port}/callback"
    verifier, challenge = xpost.pkce_pair()
    state = pysecrets.token_urlsafe(24)
    got: dict = {}

    class Callback(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            got.update({k: v[0] for k, v in query.items()})
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"Done - you can close this tab and go back to the terminal.")

        def log_message(self, *args):   # the query string holds the code; keep it out of logs
            pass

    server = HTTPServer(("127.0.0.1", port), Callback)
    server.timeout = 600
    click.echo(f"Callback URL (must be registered in the app's settings exactly): {redirect_uri}")
    click.echo("Open this link, signed in as the card's account, and approve:\n")
    click.echo(xpost.authorize_url(client_id, redirect_uri, state, challenge) + "\n")
    server.handle_request()
    server.server_close()

    if got.get("error"):
        raise click.ClickException("authorisation refused: %s" % got["error"])
    if got.get("state") != state:
        raise click.ClickException("state mismatch - not the request this run made; nothing saved")
    if not got.get("code"):
        raise click.ClickException("no code came back; nothing saved")
    xpost.exchange_code(client_id, client_secret, got["code"], redirect_uri, verifier)
    click.echo(f"Authorised as @{xpost.whoami()}. Tokens saved to {xpost._token_path()} (mode 600).")


@x.command("check")
def x_check() -> None:
    """Can the account post right now? Asks X without posting anything."""
    from mlb_pipeline.livecards import xpost
    ok, detail = xpost.can_post()
    click.echo({True: "open", False: "BLOCKED", None: "unknown"}[ok] + " - " + detail)


@x.command("whoami")
def x_whoami() -> None:
    """Which account the stored token posts as. Refreshes it if due."""
    from mlb_pipeline.livecards import xpost
    click.echo("@" + xpost.whoami())


@cards.command("watch")
@click.argument("game_pk", type=int)
@click.option("--topic", default=None, help="ntfy topic; defaults to MLB_NTFY_CARD_TOPIC.")
@click.option("--poll", default=3, show_default=True, help="Seconds between polls.")
@click.option("--dry-run", is_flag=True, help="Render and log, but send nothing.")
@click.option("--max-polls", type=int, default=None, help="Stop after N polls.")
@click.option("--format", "card_format",
              type=click.Choice(["zone", "tall"]), default=None,
              help="Card shape to push; defaults to MLB_CARDS_FORMAT (zone).")
@click.option("--no-tweet", is_flag=True,
              help="Keep this game off X even if its club is in MLB_CARDS_TWEET_TEAMS.")
def cards_watch(game_pk: int, topic: str | None, poll: int, dry_run: bool,
                max_polls: int | None, card_format: str | None, no_tweet: bool) -> None:
    """Follow a live game, pushing a card as each plate appearance starts."""
    from mlb_pipeline.config import CARDS_FONTS_PATH, CARDS_WORK_DIR, cards_bundle_path
    from mlb_pipeline.livecards.watch import Watcher

    w = Watcher(
        game_pk=game_pk,
        bundle_path=cards_bundle_path(game_pk),
        work_dir=CARDS_WORK_DIR,
        fonts_path=CARDS_FONTS_PATH,
        topic=topic, poll_seconds=poll, dry_run=dry_run,
        card_format=card_format or "", tweet=not no_tweet,
    )
    click.echo(f"watching game_pk {game_pk}"
               f"{' (dry run)' if dry_run else ''}, polling every {poll}s", err=True)
    w.run(max_polls=max_polls)


if __name__ == "__main__":
    cli()
