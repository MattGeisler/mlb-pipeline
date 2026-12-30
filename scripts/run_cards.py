"""Standalone entry point for the live card push.

Exists so tonight's run needs no change to any file git tracks on burrow.
The deploy there is ``git reset --hard origin/master``; a locally edited
tracked file would be silently reverted mid-game, which is the failure the
repo already learned once. This script and the ``livecards`` package it
imports are additive, so a deploy leaves them alone.

Once the branch is merged, ``mlb-ingest cards {bundle,sample,watch}`` does
the same thing and this file is redundant.

    python scripts/run_cards.py bundle 823574
    python scripts/run_cards.py sample 823574 --batter 624413 --pitcher 640455 --send
    python scripts/run_cards.py watch  823574
"""
from __future__ import annotations

import argparse
import sys

from mlb_pipeline.config import (  # noqa: E402
    CARDS_FONTS_PATH, CARDS_WORK_DIR, cards_bundle_path,
)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="run_cards")
    sub = ap.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("bundle", help="Freeze a game's scorecards to JSON.")
    b.add_argument("game_pk", type=int)
    b.add_argument("--season", type=int, default=2026)

    s = sub.add_parser("sample", help="Render one card; optionally push it.")
    s.add_argument("game_pk", type=int)
    s.add_argument("--batter", type=int, required=True)
    s.add_argument("--pitcher", type=int, required=True)
    s.add_argument("--tto", type=int, default=1)
    s.add_argument("--state", default="Sample card")
    s.add_argument("--send", action="store_true")
    s.add_argument("--topic", default=None)

    w = sub.add_parser("watch", help="Follow a live game and push per at-bat.")
    w.add_argument("game_pk", type=int)
    w.add_argument("--topic", default=None)
    w.add_argument("--poll", type=int, default=20)
    w.add_argument("--dry-run", action="store_true")
    w.add_argument("--max-polls", type=int, default=None)

    a = ap.parse_args(argv)

    if a.cmd == "bundle":
        from mlb_pipeline.livecards import bundle as bundle_mod
        path = cards_bundle_path(a.game_pk)
        data = bundle_mod.build(a.game_pk, a.season, path)
        print("%s: %d cards, %d batters, %d pitchers" % (
            path, len(data["cards"]), len(data["batters"]), len(data["pitchers"])))
        return 0

    if a.cmd == "sample":
        from mlb_pipeline.livecards import notify, render
        bundle = render.load_bundle(cards_bundle_path(a.game_pk))
        fonts = CARDS_FONTS_PATH.read_text()
        html_text = render.build_html(bundle, a.batter, a.pitcher, a.tto,
                                      a.state, fonts)
        png = render.to_png(html_text, CARDS_WORK_DIR,
                            "sample_%d_%d_%d" % (a.batter, a.pitcher, a.tto))
        print("%s (%s bytes)" % (png, format(png.stat().st_size, ",")))
        if a.send:
            bat = bundle["batters"][str(a.batter)]
            pit = bundle["pitchers"][str(a.pitcher)]
            proj = dict(zip(render.OUTCOMES,
                            bundle["cards"]["%d_%d" % (a.batter, a.pitcher)]["t"][str(a.tto)]))
            status, _ = notify.push_png(
                png, "%s vs %s" % (bat["name"], pit["name"]),
                "%s - K %.0f%% / BB %.0f%% / hit %.0f%% / HR %.0f%%" % (
                    a.state, proj["K"], proj["BB"], proj["HIT"], proj["HR"]),
                topic=a.topic)
            print("ntfy: HTTP %s" % status)
        return 0

    from mlb_pipeline.livecards.watch import Watcher
    watcher = Watcher(
        game_pk=a.game_pk,
        bundle_path=cards_bundle_path(a.game_pk),
        work_dir=CARDS_WORK_DIR,
        fonts_path=CARDS_FONTS_PATH,
        topic=a.topic, poll_seconds=a.poll, dry_run=a.dry_run)
    print("watching %d%s, polling every %ds" % (
        a.game_pk, " (dry run)" if a.dry_run else "", a.poll), file=sys.stderr)
    watcher.run(max_polls=a.max_polls)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
