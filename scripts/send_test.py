"""One-shot direct send test: exercises delivery functions without polling.

Usage:
  python scripts/send_test.py --chat-id 123 --url <youtube-url> --mode first|all
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import bot as botmod  # noqa: E402

logging.basicConfig(
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    level=logging.INFO,
    stream=sys.stdout,
)


async def run(chat_id: int, url: str, mode: str) -> int:
    app = botmod.build_app()
    async with app:
        status = await app.bot.send_message(chat_id=chat_id, text="🧪 تست: شروع...")
        print(f"::notice::TEST start chat={chat_id} mode={mode}", flush=True)
        if mode == "all":
            await botmod.deliver_playlist(app.bot, chat_id, url, status=status, only_first=False)
        else:
            await botmod.deliver_video(app.bot, chat_id, url, status=status)
        log = logging.getLogger("send_test")
        log.info("TEST SEND DONE chat=%s mode=%s", chat_id, mode)
        print(f"::notice::TEST DONE chat={chat_id} mode={mode}", flush=True)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--chat-id", type=int, required=True)
    parser.add_argument("--url", required=True)
    parser.add_argument("--mode", choices=["first", "all"], default="first")
    args = parser.parse_args()
    return asyncio.run(run(args.chat_id, args.url, args.mode))


if __name__ == "__main__":
    raise SystemExit(main())
