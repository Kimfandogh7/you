#!/usr/bin/env bash
# Run the bot for a bounded window, then dispatch a successor workflow run so the
# bot stays online across GitHub Actions' 6-hour job limit.
set -uo pipefail

MAX="${MAX_RUNTIME_SECONDS:-16800}"
LOG_PREFIX="[run_bot]"

echo "$LOG_PREFIX starting bot (max runtime ${MAX}s)"
timeout --signal=TERM --kill-after=1800 "$MAX" python bot.py
code=$?
echo "$LOG_PREFIX bot process exited with code $code"

# 124 = timeout sent SIGTERM (normal end of window), 143 = SIGTERM exit
if [ "$code" -eq 124 ] || [ "$code" -eq 143 ]; then
  code=0
fi

if [ -f "${BOT_MARKER:-/tmp/tgbot_started}" ]; then
  echo "$LOG_PREFIX bot came online; dispatching successor"
  sleep 10
  if gh workflow run bot.yml --ref "${GITHUB_REF_NAME:-main}"; then
    echo "$LOG_PREFIX successor dispatched"
  else
    echo "$LOG_PREFIX WARNING: dispatch failed (cron will recover within 5h)"
  fi
else
  echo "$LOG_PREFIX bot never came online; no dispatch (cron will recover within 5h)"
fi

exit "$code"
