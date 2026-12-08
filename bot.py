"""Telegram bot: sends YouTube videos/playlists at highest available quality.

Flow per the requirements:
  * single video link  -> thumbnail image with caption (name + link), then the video file
  * playlist link      -> playlist card with buttons: send whole playlist one-by-one, or first video
  * each playlist item -> thumbnail with caption (name + link), then the video file
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import signal
import sys
import time
from pathlib import Path

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatAction
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

import yt_utils as yt

logging.basicConfig(
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    level=logging.INFO,
    stream=sys.stdout,
)
log = logging.getLogger("bot")

TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
LOCAL_API_URL = os.environ.get("TELEGRAM_LOCAL_API_URL", "")  # e.g. http://127.0.0.1:8081/bot
VAULT_URL = os.environ.get(
    "VAULT_URL", "https://kimfandogh7.github.io/you/"
)  # persistent login page (GitHub Pages UI + Supabase cookie store)
MARKER = Path(os.environ.get("BOT_MARKER", "/tmp/tgbot_started"))
JOBS_MARKER = Path(os.environ.get("BOT_JOBS_MARKER", "/tmp/tgbot_jobs"))

# (chat_id, card_message_id) -> {"url": str, "entries": list|None}
PENDING: dict[tuple[int, int], dict] = {}
# chats with an active stop request
STOP_CHATS: set[int] = set()
# one delivery job at a time per chat
LOCKS: dict[int, asyncio.Lock] = {}
# in-flight whole-playlist delivery (persisted so it survives job restarts)
ACTIVE: dict | None = None

STATE_DIR = Path(os.environ.get("TG_BOT_STATE_DIR", str(Path.home() / ".tgbot_state")))
STATE_FILE = STATE_DIR / "state.json"


def save_state() -> None:
    """Persist pending cards and the active playlist job (atomic write)."""
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        payload = {
            "pending": {f"{c}|{m}": v for (c, m), v in PENDING.items()},
            "active": ACTIVE,
        }
        tmp = STATE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        tmp.replace(STATE_FILE)
    except Exception as e:
        log.warning("state save failed: %s", e)


def load_state() -> dict:
    """Restore pending cards; returns the persisted payload (incl. active job)."""
    try:
        if STATE_FILE.exists():
            data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            for key, value in (data.get("pending") or {}).items():
                chat_str, msg_str = key.split("|", 1)
                PENDING[(int(chat_str), int(msg_str))] = value
            log.info("state restored: %d pending card(s), active=%s",
                     len(PENDING), bool(data.get("active")))
            return data
    except Exception as e:
        log.warning("state load failed: %s", e)
    return {}

HELP_TEXT = (
    "سلام! 👋\n"
    "لینک ویدیو یا پلی‌لیست یوتیوب بفرست تا با بالاترین کیفیت موجود برات بفرستم.\n\n"
    "🎬 ویدیو: اول عکس با اسم و لینک، بعد خود ویدیو\n"
    "📚 پلی‌لیست: گزینه «کل پلی‌لیست» (دونه‌دونه) یا «ویدیوی اول» رو بزن\n"
    "🔐 /login — صفحه ورود با گوگل (برای اتصال امن یوتیوب)\n"
    "⏹ /stop — توقف ارسال در حال انجام"
)


def vault_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton("🌐 ورود با گوگل", url=VAULT_URL)]]
    )


def sanitize(text: str) -> str:
    text = str(text or "")
    if TOKEN:
        text = text.replace(TOKEN, "***")
    return text[:400]


def video_caption(title: str, url: str, index: int | None = None, total: int | None = None) -> str:
    title = (title or "ویدیو").strip()[:800]
    prefix = f"🎬 {index}/{total} — " if index and total else "🎬 "
    return f"{prefix}{title}\n🔗 {url}"


def playlist_caption(title: str, url: str, count: int) -> str:
    title = (title or "پلی‌لیست").strip()[:800]
    return f"📚 {title}\n🔗 {url}\n🎬 {count} ویدیو\n\nیک گزینه را بزنید:"


def playlist_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("📚 ارسال کل پلی‌لیست (دونه‌دونه)", callback_data="all")],
            [InlineKeyboardButton("🎬 ارسال ویدیوی اول", callback_data="first")],
        ]
    )


async def edit_status(status, text: str) -> None:
    if status is None:
        return
    try:
        await status.edit_text(text)
    except Exception as e:
        log.debug("status edit failed: %s", e)


# ---------------------------------------------------------------------------
# Delivery
# ---------------------------------------------------------------------------


async def send_video_file(bot, chat_id: int, path: Path) -> int:
    """Send the file as a streaming video; fall back to document if Telegram rejects it."""
    kwargs = dict(
        read_timeout=3600,
        write_timeout=3600,
        connect_timeout=60,
        supports_streaming=True,
    )
    try:
        msg = await bot.send_video(chat_id=chat_id, video=path, **kwargs)
        return msg.message_id
    except Exception as e:
        log.warning("send_video failed (%s); sending as document", sanitize(e))
        msg = await bot.send_document(
            chat_id=chat_id,
            document=path,
            read_timeout=3600,
            write_timeout=3600,
            connect_timeout=60,
        )
        return msg.message_id


async def deliver_video(
    bot,
    chat_id: int,
    url: str,
    *,
    status=None,
    index: int | None = None,
    total: int | None = None,
) -> bool:
    """Download one video, send thumbnail+caption first, then the video file.

    Returns False when stopped or failed.
    """
    if chat_id in STOP_CHATS:
        return False
    await edit_status(
        status,
        f"⏳ دریافت ویدیو{f' {index}/{total}' if index and total else ''}...",
    )
    try:
        info, path = await asyncio.to_thread(yt.download, url)
    except Exception as e:
        log.exception("download failed: %s", url)
        print(f"::error::DOWNLOAD FAILED url={url}: {sanitize(e)}", flush=True)
        await edit_status(status, f"❌ خطا در دریافت ویدیو: {sanitize(e)}")
        return False

    title = (info.get("title") or "ویدیو").strip()
    vid_url = info.get("webpage_url") or url
    caption = video_caption(title, vid_url, index, total)

    try:
        if chat_id in STOP_CHATS:
            yt.cleanup(path)
            return False

        # 1) thumbnail with caption (name + link)
        await bot.send_chat_action(chat_id=chat_id, action=ChatAction.UPLOAD_PHOTO)
        photo = await yt.fetch_thumbnail(yt.pick_thumbnail(info))
        if photo:
            msg = await bot.send_photo(chat_id=chat_id, photo=photo, caption=caption)
        else:
            msg = await bot.send_message(chat_id=chat_id, text=caption)
        print(f"::notice::PHOTO sent chat={chat_id} msg={msg.message_id} title={title[:50]!r}",
              flush=True)

        # 2) the video file itself
        await edit_status(status, f"⬇️ «{title[:60]}» دانلود شد — در حال ارسال...")
        path, compressed = await asyncio.to_thread(yt.ensure_ready, path)
        size_mb = yt.file_size(path) / (1024 * 1024)
        await bot.send_chat_action(chat_id=chat_id, action=ChatAction.UPLOAD_VIDEO)
        vmsg = await send_video_file(bot, chat_id, path)
        note = "کیفیت فشرده‌شده (محدودیت ۵۰ مگابایت)" if compressed else "کیفیت اصلی"
        print(f"::notice::VIDEO sent chat={chat_id} msg={vmsg} size={size_mb:.1f}MB "
              f"compressed={compressed} title={title[:50]!r}", flush=True)
        await edit_status(status, f"✅ ارسال شد — {size_mb:.1f} MB — {note}\n🎬 {title}")
        return True
    except Exception as e:
        log.exception("delivery failed: %s", url)
        print(f"::error::DELIVERY FAILED url={url}: {sanitize(e)}", flush=True)
        await edit_status(status, f"❌ خطا در ارسال: {sanitize(e)}")
        return False
    finally:
        yt.cleanup(path)


async def deliver_playlist(
    bot,
    chat_id: int,
    url: str,
    *,
    status=None,
    only_first: bool = False,
    entries: list | None = None,
    start_index: int = 0,
) -> None:
    global ACTIVE
    if entries is None:
        await edit_status(status, "📚 دریافت لیست ویدیوها...")
        try:
            info = await asyncio.to_thread(yt.extract, url, flat_playlist=True)
        except Exception as e:
            log.exception("playlist extract failed: %s", url)
            print(f"::error::PLAYLIST EXTRACT FAILED url={url}: {sanitize(e)}", flush=True)
            await edit_status(status, f"❌ خطا در خواندن پلی‌لیست: {sanitize(e)}")
            return
        entries = [e for e in (info.get("entries") or []) if e]
    if not entries:
        await edit_status(status, "❌ پلی‌لیست خالی است")
        return

    total = len(entries)
    if only_first:
        await deliver_video(bot, chat_id, yt.entry_url(entries[0]) or url, status=status)
        return

    STOP_CHATS.discard(chat_id)
    # persist progress so the job can resume after a runner restart
    ACTIVE = {"chat_id": chat_id, "url": url, "entries": entries,
              "next": int(start_index), "total": total}
    save_state()

    ok_count = 0
    for i in range(int(start_index), total):
        if chat_id in STOP_CHATS:
            ACTIVE = None
            save_state()
            await edit_status(status, f"⏹ متوقف شد — {i - int(start_index)} ارسال شد")
            return
        entry_u = yt.entry_url(entries[i])
        if not entry_u:
            continue
        await edit_status(status, f"📚 پیشرفت: {i + 1}/{total} — در حال ارسال...")
        done = await deliver_video(bot, chat_id, entry_u, status=status,
                                   index=i + 1, total=total)
        if done:
            ok_count += 1
        ACTIVE["next"] = i + 1
        save_state()
        if i + 1 < total:
            # ban protection: random 5-15s pause between videos (rate limiting)
            await asyncio.sleep(random.uniform(5.0, 15.0))
    ACTIVE = None
    save_state()
    await edit_status(status, f"✅ پلی‌لیست تمام شد — {ok_count}/{total} ویدیو ارسال شد")


async def send_playlist_card(bot, chat_id: int, url: str, *, status=None) -> None:
    """Playlist card: thumbnail + caption (name, link, count) + option buttons."""
    await edit_status(status, "📚 دریافت اطلاعات پلی‌لیست...")
    info = await asyncio.to_thread(yt.extract, url, flat_playlist=True)
    entries = [e for e in (info.get("entries") or []) if e]
    title = info.get("title") or "پلی‌لیست"
    caption = playlist_caption(title, url, len(entries))
    photo = await yt.fetch_thumbnail(yt.playlist_thumbnail(info, entries))
    if photo:
        sent = await bot.send_photo(
            chat_id=chat_id, photo=photo, caption=caption, reply_markup=playlist_keyboard()
        )
    else:
        sent = await bot.send_message(
            chat_id=chat_id, text=caption, reply_markup=playlist_keyboard()
        )
    PENDING[(chat_id, sent.message_id)] = {"url": url, "entries": entries}
    save_state()
    if status is not None:
        try:
            await status.delete()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Handlers
# ---------------------------------------------------------------------------


def _lock_for(chat_id: int) -> asyncio.Lock:
    if chat_id not in LOCKS:
        LOCKS[chat_id] = asyncio.Lock()
    return LOCKS[chat_id]


async def h_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = update.effective_chat.id
    log.info("START chat=%s", chat_id)
    # surface the chat id as a workflow annotation (readable via the Actions API)
    print(f"::notice::chat_id={chat_id}", flush=True)
    await update.message.reply_text(
        f"{HELP_TEXT}\n\n🆔 chat id: {chat_id}",
        reply_markup=vault_keyboard(),
    )


async def h_login(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Open the web login page (Google sign-in + cookie upload)."""
    log.info("LOGIN request chat=%s", update.effective_chat.id)
    await update.message.reply_text(
        "🔐 برای ورود با گوگل، دکمهٔ زیر را بزن:\n"
        "صفحهٔ رسمی گوگل باز می‌شود — رمزت فقط به گوگل داده می‌شود.\n"
        "بعد از لاگین، کوکی را در همان صفحه آپلود کن.",
        reply_markup=vault_keyboard(),
    )


async def h_stop(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = update.effective_chat.id
    STOP_CHATS.add(chat_id)
    log.info("STOP requested chat=%s", chat_id)
    await update.message.reply_text("⏹ توقف شد.")


async def h_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.message
    chat_id = update.effective_chat.id
    text = (message.text or "").strip()
    log.info("MSG chat=%s: %s", chat_id, text[:120])

    if not yt.looks_like_url(text):
        await message.reply_text("لینک ویدیو یا پلی‌لیست بفرستید 🎬")
        return

    async with _lock_for(chat_id):
        STOP_CHATS.discard(chat_id)
        status = await message.reply_text("⏳ دریافت اطلاعات...")
        kind = yt.classify_url(text)
        try:
            if kind == "playlist":
                await send_playlist_card(context.bot, chat_id, text, status=status)
                return
            if kind is None:
                # unknown site: probe flat to see whether it is a playlist
                info = await asyncio.to_thread(yt.extract, text, flat_playlist=True)
                if info.get("_type") == "playlist":
                    entries = [e for e in (info.get("entries") or []) if e]
                    title = info.get("title") or "پلی‌لیست"
                    caption = playlist_caption(title, text, len(entries))
                    photo = await yt.fetch_thumbnail(yt.playlist_thumbnail(info, entries))
                    if photo:
                        sent = await context.bot.send_photo(
                            chat_id=chat_id, photo=photo, caption=caption,
                            reply_markup=playlist_keyboard(),
                        )
                    else:
                        sent = await context.bot.send_message(
                            chat_id=chat_id, text=caption,
                            reply_markup=playlist_keyboard(),
                        )
                    PENDING[(chat_id, sent.message_id)] = {"url": text, "entries": entries}
                    save_state()
                    try:
                        await status.delete()
                    except Exception:
                        pass
                    return
                # single video on a generic site -> continue with download below
            await deliver_video(context.bot, chat_id, text, status=status)
        except Exception as e:
            log.exception("handle failed: %s", text)
            await edit_status(status, f"❌ خطا: {sanitize(e)}")


async def h_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    chat_id = update.effective_chat.id
    data = (query.data or "").strip()
    key = (chat_id, query.message.message_id if query.message else -1)
    pending = PENDING.get(key)
    log.info("CALLBACK chat=%s data=%s pending=%s", chat_id, data, bool(pending))

    if pending is None:
        await query.answer("⌛ درخواست منقضی شده — لینک را دوباره بفرستید.", show_alert=True)
        return
    if data not in ("all", "first"):
        await query.answer()
        return
    if _lock_for(chat_id).locked():
        await query.answer("⏳ در حال ارسال قبلی هستم…", show_alert=True)
        return

    await query.answer("شروع شد ✅")
    async with _lock_for(chat_id):
        STOP_CHATS.discard(chat_id)
        status = await context.bot.send_message(
            chat_id=chat_id, text="📚 آماده‌سازی..." if data == "all" else "🎬 آماده‌سازی..."
        )
        try:
            await deliver_playlist(
                context.bot,
                chat_id,
                pending["url"],
                status=status,
                only_first=(data == "first"),
                entries=pending.get("entries"),
            )
        except Exception as e:
            log.exception("callback delivery failed")
            await edit_status(status, f"❌ خطا: {sanitize(e)}")


async def h_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    log.error("Unhandled error", exc_info=context.error)


# ---------------------------------------------------------------------------
# Application / main loop
# ---------------------------------------------------------------------------


def build_app() -> Application:
    if not TOKEN:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is not set")
    builder = (
        ApplicationBuilder()
        .token(TOKEN)
        .concurrent_updates(10)
        .read_timeout(120)
        .write_timeout(3600)
        .media_write_timeout(3600)
        .connect_timeout(60)
        .pool_timeout(60)
        .get_updates_read_timeout(30)
    )
    if LOCAL_API_URL:
        builder = (
            builder
            .base_url(LOCAL_API_URL)
            .base_file_url(LOCAL_API_URL.replace("/bot", "/file/bot"))
            .local_mode(True)
        )
        log.info("using local Bot API server: %s", LOCAL_API_URL)
    else:
        log.info("using cloud Bot API (50 MB upload limit)")
    app = builder.build()
    app.add_handler(CommandHandler(["start", "help"], h_start))
    app.add_handler(CommandHandler("login", h_login))
    app.add_handler(CommandHandler("stop", h_stop))
    app.add_handler(CallbackQueryHandler(h_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, h_text))
    app.add_error_handler(h_error)
    return app


async def _resume_active(app: Application, act: dict) -> None:
    """Continue an interrupted whole-playlist delivery after a restart."""
    await asyncio.sleep(3)
    chat_id = int(act.get("chat_id", 0))
    nxt = int(act.get("next", 0))
    total = int(act.get("total", 0))
    log.info("resuming playlist job chat=%s from %s/%s", chat_id, nxt + 1, total)
    print(f"::notice::RESUME chat={chat_id} from={nxt + 1}/{total}", flush=True)
    try:
        status = await app.bot.send_message(
            chat_id=chat_id,
            text=f"▶️ ادامه ارسال پلی‌لیست از ویدیو {nxt + 1}/{total}...",
        )
        await deliver_playlist(
            app.bot,
            chat_id,
            act.get("url", ""),
            status=status,
            entries=act.get("entries"),
            start_index=nxt,
        )
    except Exception as e:
        log.exception("resume failed")
        print(f"::error::RESUME FAILED: {sanitize(e)}", flush=True)


async def run() -> None:
    global ACTIVE
    app = build_app()
    state = load_state()
    ACTIVE = state.get("active")
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    async with app:
        await app.start()
        await app.updater.start_polling(
            drop_pending_updates=False, allowed_updates=Update.ALL_TYPES
        )
        me = await app.bot.get_me()
        MARKER.touch()
        JOBS_MARKER.touch()
        log.info("BOT ONLINE as @%s (id=%s)", me.username, me.id)
        if ACTIVE and ACTIVE.get("entries") is not None and int(ACTIVE.get("next", 0)) < int(
            ACTIVE.get("total", 0)
        ):
            asyncio.create_task(_resume_active(app, ACTIVE))
        await stop_event.wait()
        log.info("shutdown requested; finishing current work...")
        await app.updater.stop()
        await app.stop()
        save_state()
    log.info("bot stopped cleanly")


def main() -> None:
    started = time.time()
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass
    log.info("exited after %.0fs", time.time() - started)


if __name__ == "__main__":
    main()
