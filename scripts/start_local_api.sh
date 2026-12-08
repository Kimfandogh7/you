#!/usr/bin/env bash
# Build (if needed), start and health-check a local Telegram Bot API server.
# Requires: TELEGRAM_API_ID, TELEGRAM_API_HASH, TELEGRAM_BOT_TOKEN.
set -euo pipefail

PREFIX="${TGBAPI_PREFIX:-$HOME/tgbapi}"
BIN="$PREFIX/bin/telegram-bot-api"
PORT="${TGBAPI_PORT:-8081}"
DATA_DIR="${RUNNER_TEMP:-/tmp}/tgbapi-data"
LOG_FILE="${RUNNER_TEMP:-/tmp}/tgbapi.log"

if [ ! -x "$BIN" ]; then
  echo "[local_api] binary not found at $BIN" >&2
  exit 1
fi

mkdir -p "$DATA_DIR"
echo "[local_api] starting on port $PORT"
"$BIN" \
  --api-id="$TELEGRAM_API_ID" \
  --api-hash="$TELEGRAM_API_HASH" \
  --http-port="$PORT" \
  --local \
  --dir="$DATA_DIR" \
  --temp-dir="${RUNNER_TEMP:-/tmp}/tgbapi-tmp" \
  >"$LOG_FILE" 2>&1 &
echo $! >"${RUNNER_TEMP:-/tmp}/tgbapi.pid"

for i in $(seq 1 120); do
  if curl -sf "http://127.0.0.1:$PORT/bot${TELEGRAM_BOT_TOKEN}/getMe" >/dev/null 2>&1; then
    echo "[local_api] healthy after ${i}s"
    # Deregister from the cloud so all updates flow to the local server.
    if curl -sf "https://api.telegram.org/bot${TELEGRAM_BOT_TOKEN}/logOut" >/dev/null 2>&1; then
      echo "[local_api] cloud logOut done"
    else
      echo "[local_api] cloud logOut skipped (already logged out or unreachable)"
    fi
    exit 0
  fi
  sleep 1
done

echo "[local_api] FAILED to start within 120s; log tail:" >&2
tail -50 "$LOG_FILE" >&2 || true
exit 1
