#!/usr/bin/env bash
# Bring up (or confirm) the local model that writes the card's two reads.
#
# Idempotent: exits 0 immediately if the endpoint is already answering, so
# it is safe to call from cron, from cards_daily.sh before a game, or by
# hand. Called with `stop` it shuts the server down.
#
#   /srv/mlb/repo/scripts/llama_server.sh          # ensure it is up
#   /srv/mlb/repo/scripts/llama_server.sh stop
#   /srv/mlb/repo/scripts/llama_server.sh status
#
# WHY CRON AND NOT SYSTEMD. The deploy user has no sudo on the host,
# so there is no system unit to install and no `loginctl enable-linger` to
# rely on. A `@reboot` crontab line plus this script's own "already up?"
# check gets the same two properties a unit would give us - it starts on
# boot and it cannot be started twice - without needing a password
# nobody is present to type. cards_daily.sh also calls it before a game,
# which is the belt to that braces: the pattern the rest of this product
# already follows (render.preflight pulls the Chromium image,
# ensure_fonts regenerates fonts.css) is that a rebuilt host must heal
# itself rather than silently send nothing.
#
# BOUND TO LOOPBACK, deliberately. llama-server has no authentication of
# any kind. Nothing outside this host needs to reach it.
# Do not change --host without a reason that survives that sentence.
set -uo pipefail

ROOT="${MLB_LLAMA_ROOT:-/srv/mlb/llama}"
BIN="${ROOT}/current/llama-server"
MODEL="${MLB_LLAMA_MODEL:-${ROOT}/models/Qwen3-8B-Q4_K_M.gguf}"
PORT="${MLB_LLAMA_PORT:-8080}"
HOST="127.0.0.1"
LOG="${ROOT}/server.log"
LOCK="${ROOT}/server.lock"

# One of the two GTX 1070s. The second is left alone on purpose: an 8B at
# Q4_K_M needs about 5.5 GB including its KV cache, so splitting it across
# both cards buys nothing and costs the option of using the other one for
# something else. Pascal (compute 6.1) has no usable FP16 throughput, so
# the quantised integer kernels are the point here, not a compromise.
DEVICE="${MLB_LLAMA_DEVICE:-CUDA0}"
CTX="${MLB_LLAMA_CTX:-4096}"

# The backend loader looks for libggml-*.so BESIDE the executable, not on
# LD_LIBRARY_PATH - splitting them into bin/ and lib/ is what made
# --list-devices report "(none)" with two perfectly healthy cards. The
# CUDA runtime libraries are copied in alongside for the same reason.
export LD_LIBRARY_PATH="${ROOT}/current${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"

healthy() {
    curl -sf -m 3 "http://${HOST}:${PORT}/health" >/dev/null 2>&1
}

case "${1:-ensure}" in
stop)
    pkill -f "llama-server .*--port ${PORT}" && echo "stopped" || echo "not running"
    exit 0
    ;;
status)
    if healthy; then
        echo "up on ${HOST}:${PORT}"
        exit 0
    fi
    echo "down"
    exit 1
    ;;
ensure) ;;
*)
    echo "usage: $0 [ensure|stop|status]" >&2
    exit 2
    ;;
esac

if healthy; then
    exit 0
fi

# Serialise starts. Two cron firings, or cron racing a manual call, would
# otherwise both load 5 GB onto the same card.
exec 9>"$LOCK"
if ! flock -n 9; then
    echo "$(date -uIs) another start holds ${LOCK}; leaving it to that one" >> "$LOG"
    exit 0
fi

# Re-check under the lock: the process that held it may have just finished
# starting the server.
if healthy; then
    exit 0
fi

for required in "$BIN" "$MODEL"; do
    if [ ! -e "$required" ]; then
        echo "$(date -uIs) MISSING ${required} - not starting" >> "$LOG"
        echo "missing ${required}" >&2
        exit 1
    fi
done

echo "$(date -uIs) starting llama-server on ${HOST}:${PORT} (${DEVICE})" >> "$LOG"
setsid nohup "$BIN" \
    --model "$MODEL" \
    --host "$HOST" --port "$PORT" \
    --device "$DEVICE" \
    --gpu-layers 99 \
    --ctx-size "$CTX" \
    --parallel 1 \
    --reasoning off \
    >> "$LOG" 2>&1 < /dev/null &

# Loading ~5 GB from spinning-rust-era storage into VRAM is not instant,
# and the caller (a cron job, or cards_daily before first pitch) wants to
# know whether it worked rather than assume.
for _ in $(seq 1 60); do
    if healthy; then
        echo "$(date -uIs) ready on ${HOST}:${PORT}" >> "$LOG"
        echo "ready on ${HOST}:${PORT}"
        exit 0
    fi
    sleep 5
done

echo "$(date -uIs) did NOT become healthy within 300s - see ${LOG}" >> "$LOG"
echo "llama-server did not become healthy within 300s; see ${LOG}" >&2
exit 1
