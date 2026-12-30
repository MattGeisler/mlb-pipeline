#!/usr/bin/env bash
# Start the live card push for one game.
#
# Launched by cron a few minutes before first pitch. The watcher itself
# tolerates the pregame states (Scheduled, Warmup, Pre-Game) and exits on
# its own once the game reaches Final, so this needs no stop trigger.
#
# Usage: watch_tonight.sh <game_pk> [ntfy_topic]
set -euo pipefail

GAME_PK="${1:?usage: watch_tonight.sh <game_pk> [topic]}"
TOPIC="${2:-${MLB_NTFY_CARD_TOPIC:-$(cat "$HOME/.config/matchupcard/ntfy_topic" 2>/dev/null)}}"

CARD_ROOT="${MLB_CARDS_ROOT:-/srv/mlb/cards}"
REPO=/srv/mlb/repo

# The bare-host venv has no MLB_LAKE_ROOT (only the containers get it from
# docker-compose), so config.py would resolve CARDS_ROOT relative to the
# repo and write the bundle to /srv/mlb/repo/cards. Harmless-looking, and
# then the watcher cannot find the bundle it just built. Pin both here,
# where the deployment-specific paths belong.
export MLB_CARDS_ROOT="$CARD_ROOT"
export MLB_LAKE_ROOT="${MLB_LAKE_ROOT:-/srv/mlb/lake}"
export MLB_WAREHOUSE_PATH="${MLB_WAREHOUSE_PATH:-/srv/mlb/warehouse.duckdb}"
LOG="${CARD_ROOT}/watch_${GAME_PK}.log"
LOCK="${CARD_ROOT}/watch_${GAME_PK}.lock"

# flock, not a PID file: cron firing twice, or a manual start racing the
# scheduled one, would otherwise double every notification for the rest of
# the night.
exec 9>"$LOCK"
if ! flock -n 9; then
    echo "$(date -uIs) another watcher already holds $LOCK; exiting" >> "$LOG"
    exit 0
fi

# The bundle must already exist - building it here would open the warehouse,
# which is the one thing this process must never do while Dagster is ticking.
if [[ ! -f "${CARD_ROOT}/${GAME_PK}.json" ]]; then
    echo "$(date -uIs) no bundle at ${CARD_ROOT}/${GAME_PK}.json; run 'run_cards.py bundle ${GAME_PK}' first" >> "$LOG"
    exit 1
fi

echo "$(date -uIs) starting watcher for ${GAME_PK}" >> "$LOG"
cd "$REPO"
exec env \
    MLB_WAREHOUSE_PATH=/srv/mlb/warehouse.duckdb \
    PYTHONPATH="${REPO}/src" \
    "${REPO}/.venv/bin/python" "${CARD_ROOT}/run_cards.py" watch "$GAME_PK" \
        --topic "$TOPIC" --poll 20 >> "$LOG" 2>&1
