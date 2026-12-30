#!/usr/bin/env bash
# One cron line for the whole season.
#
#   0 14 * * *  /srv/mlb/repo/scripts/cards_daily.sh
#
# Runs every morning. Finds the club's game for today, builds its cards,
# pushes a heartbeat with the coverage summary, sleeps until shortly before
# first pitch and then watches the game. Exits quietly on an off-day, so
# there is nothing to enable or disable around a series.
#
# 14:00 UTC (10am ET) is early enough for a 1:05pm day game and late enough
# that the nightly Dagster reconciliation has already refreshed
# agg_matchup_game_card, which is what the cards are built from.
#
# Deliberately NOT date- or game-pinned, unlike the first runs: a crontab
# entry naming one game_pk is a thing a human has to remember to replace,
# and the season is 162 games long.
set -uo pipefail

REPO="${MLB_REPO:-/srv/mlb/repo}"
CARD_ROOT="${MLB_CARDS_ROOT:-/srv/mlb/cards}"
# The ntfy topic is a shared secret and lives outside the repo, in
# ~/.config/matchupcard/ntfy_topic (config.NTFY_CARD_TOPIC reads it). An
# MLB_NTFY_CARD_TOPIC exported by hand still wins.
TOPIC="${MLB_NTFY_CARD_TOPIC:-$(cat "$HOME/.config/matchupcard/ntfy_topic" 2>/dev/null)}"

# The bare-host venv gets none of the container's environment, so pin the
# paths here. Without MLB_LAKE_ROOT, config.py resolves CARDS_ROOT relative
# to the repo and writes the bundle somewhere the watcher will not look.
export MLB_CARDS_ROOT="$CARD_ROOT"
export MLB_LAKE_ROOT="${MLB_LAKE_ROOT:-/srv/mlb/lake}"
export MLB_WAREHOUSE_PATH="${MLB_WAREHOUSE_PATH:-/srv/mlb/warehouse.duckdb}"
export MLB_NTFY_CARD_TOPIC="$TOPIC"
export PYTHONPATH="${REPO}/src"

# The local model that writes each card's two reads. Loopback only - it has
# no authentication (see llama_server.sh). Unset this and every card falls
# back to derived prose, which is a complete card; the commentary can never
# block one.
export MLB_CARDS_COMMENT_URL="${MLB_CARDS_COMMENT_URL:-http://127.0.0.1:8080}"
export MLB_CARDS_COMMENT_MODEL="${MLB_CARDS_COMMENT_MODEL:-Qwen3-8B-Q4_K_M}"

mkdir -p "$CARD_ROOT" "$CARD_ROOT/work"
LOG="${CARD_ROOT}/daily-$(date -u +%Y-%m-%d).log"
LOCK="${CARD_ROOT}/daily.lock"

# One watcher per day. This process sleeps for hours, so a second cron
# firing (or a manual start) would otherwise double every notification.
exec 9>"$LOCK"
if ! flock -n 9; then
    echo "$(date -uIs) another daily run holds $LOCK; exiting" >> "$LOG"
    exit 0
fi

if [ -z "$TOPIC" ]; then
    echo "$(date -uIs) no ntfy topic configured; cards go to X only" >> "$LOG"
fi
echo "$(date -uIs) daily run starting" >> "$LOG"

# Bring the commentary model up if it is not already answering. Idempotent
# and non-fatal: a host that rebooted, or a server that died overnight,
# heals here rather than quietly downgrading every card of the night - the
# same posture render.preflight() takes to the Chromium image. If it
# cannot start, the run continues and the cards carry derived prose.
if [ -x "${REPO}/scripts/llama_server.sh" ]; then
    if ! "${REPO}/scripts/llama_server.sh" ensure >> "$LOG" 2>&1; then
        echo "$(date -uIs) commentary model unavailable; cards will use derived prose" >> "$LOG"
    fi
fi

"${REPO}/.venv/bin/mlb-ingest" cards daily --topic "$TOPIC" >> "$LOG" 2>&1
status=$?
echo "$(date -uIs) daily run finished, exit ${status}" >> "$LOG"

# Keep a fortnight of logs; a season of them is not interesting and the
# rendered PNGs in work/ are the bulkier thing anyway.
find "$CARD_ROOT" -maxdepth 1 -name 'daily-*.log' -mtime +14 -delete 2>/dev/null
find "$CARD_ROOT/work" -maxdepth 1 -name 'card_*.png' -mtime +3 -delete 2>/dev/null
find "$CARD_ROOT/work" -maxdepth 1 -name 'card_*.html' -mtime +3 -delete 2>/dev/null

exit "$status"
