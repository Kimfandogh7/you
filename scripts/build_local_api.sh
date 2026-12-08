#!/usr/bin/env bash
# Build the official tdlib/telegram-bot-api server into $TGBAPI_PREFIX.
# Cached across runs by the workflow (key includes this script's content hash).
set -euo pipefail

PREFIX="${TGBAPI_PREFIX:-$HOME/tgbapi}"
if [ -x "$PREFIX/bin/telegram-bot-api" ]; then
  echo "[build_local_api] already built: $PREFIX/bin/telegram-bot-api"
  exit 0
fi

echo "[build_local_api] installing build dependencies"
sudo apt-get update -qq
sudo apt-get install -y -qq gperf libssl-dev zlib1g-dev cmake g++ git

SRC="${RUNNER_TEMP:-/tmp}/telegram-bot-api-src"
echo "[build_local_api] cloning tdlib/telegram-bot-api"
git clone --depth 1 --recursive https://github.com/tdlib/telegram-bot-api.git "$SRC"

mkdir -p "$SRC/build"
cd "$SRC/build"
echo "[build_local_api] configuring"
cmake -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX="$PREFIX" ..
echo "[build_local_api] compiling (this can take several minutes)"
cmake --build . --target install -j "$(nproc)"

if [ ! -x "$PREFIX/bin/telegram-bot-api" ]; then
  echo "[build_local_api] build produced no binary" >&2
  exit 1
fi
echo "[build_local_api] done: $PREFIX/bin/telegram-bot-api"
