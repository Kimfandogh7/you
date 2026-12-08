"""Handler tests for bot.py — all Telegram/network calls are mocked."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

import bot as botmod
import yt_utils as yt


# ---------------------------------------------------------------------------
# Fakes (PTB objects are frozen, so we use light stand-ins)
# ---------------------------------------------------------------------------


class FakeStatus:
    """A message-like object used for status messages."""

    def __init__(self, message_id: int = 60):
        self.message_id = message_id
        self.edit_text = AsyncMock()
        self.delete = AsyncMock()


class FakeMessage:
    def __init__(self, text: str | None = None, chat_id: int = 111, message_id: int = 50):
        self.text = text
        self.chat_id = chat_id
        self.message_id = message_id
        self.reply_text = AsyncMock(return_value=FakeStatus())


def make_update(text: str | None = None, chat_id: int = 111):
    msg = FakeMessage(text, chat_id)
    return SimpleNamespace(
        update_id=1,
        effective_chat=SimpleNamespace(id=chat_id),
        message=msg,
        callback_query=None,
    )


def make_context(chat_id: int = 111):
    bot = AsyncMock()
    bot.send_message = AsyncMock(return_value=SimpleNamespace(
        message_id=900, edit_text=AsyncMock(), delete=AsyncMock()))
    bot.send_photo = AsyncMock(return_value=SimpleNamespace(
        message_id=901, edit_text=AsyncMock(), delete=AsyncMock()))
    bot.send_video = AsyncMock(return_value=SimpleNamespace(message_id=902))
    bot.send_document = AsyncMock(return_value=SimpleNamespace(message_id=903))
    bot.send_chat_action = AsyncMock()
    return SimpleNamespace(bot=bot, chat_data={}, user_data={})


def make_callback(data: str, chat_id: int = 111, msg_id: int = 901):
    message = SimpleNamespace(
        message_id=msg_id,
        reply_text=AsyncMock(return_value=FakeStatus()),
        edit_text=AsyncMock(),
        delete=AsyncMock(),
    )
    query = SimpleNamespace(data=data, message=message, answer=AsyncMock(),
                           from_user=SimpleNamespace(id=chat_id))
    update = SimpleNamespace(
        update_id=2,
        effective_chat=SimpleNamespace(id=chat_id),
        message=None,
        callback_query=query,
    )
    return update, query


def fake_video_info(title="Song", url="https://www.youtube.com/watch?v=abc"):
    return {
        "title": title,
        "webpage_url": url,
        "thumbnail": "https://i.ytimg.com/vi/abc/maxresdefault.jpg",
        "id": "abc",
    }


def _flat_playlist_info():
    return {
        "_type": "playlist",
        "title": "BTS Music Collection",
        "entries": [
            {"id": "aaa111", "url": "aaa111"},
            {"id": "bbb222", "url": "bbb222"},
            {"id": "ccc333", "url": "ccc333"},
        ],
    }


@pytest.fixture(autouse=True)
def clean_state():
    botmod.PENDING.clear()
    botmod.STOP_CHATS.clear()
    botmod.LOCKS.clear()
    botmod.ACTIVE = None
    yield
    botmod.PENDING.clear()
    botmod.STOP_CHATS.clear()
    botmod.LOCKS.clear()
    botmod.ACTIVE = None


@pytest.fixture
def state_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(botmod, "STATE_DIR", tmp_path)
    monkeypatch.setattr(botmod, "STATE_FILE", tmp_path / "state.json")
    return tmp_path


# ---------------------------------------------------------------------------
# /start /help /stop
# ---------------------------------------------------------------------------


async def test_start_uses_reply_text():
    update = make_update("/start")
    await botmod.h_start(update, SimpleNamespace(bot=AsyncMock()))
    update.message.reply_text.assert_awaited_once()
    call = update.message.reply_text.await_args
    text = call.kwargs.get("text") or call.args[0]
    assert "لینک" in text


async def test_start_includes_google_login_button():
    update = make_update("/start")
    await botmod.h_start(update, SimpleNamespace(bot=AsyncMock()))
    markup = update.message.reply_text.await_args.kwargs.get("reply_markup")
    assert markup is not None
    urls = [b.url for row in markup.inline_keyboard for b in row if b.url]
    assert botmod.VAULT_URL in urls
    labels = [b.text for row in markup.inline_keyboard for b in row]
    assert any("گوگل" in t for t in labels)


async def test_login_command_opens_vault_page():
    update = make_update("/login")
    await botmod.h_login(update, SimpleNamespace(bot=AsyncMock()))
    update.message.reply_text.assert_awaited_once()
    markup = update.message.reply_text.await_args.kwargs.get("reply_markup")
    urls = [b.url for row in markup.inline_keyboard for b in row if b.url]
    assert botmod.VAULT_URL in urls


async def test_stop_sets_flag():
    update = make_update("/stop")
    await botmod.h_stop(update, SimpleNamespace(bot=AsyncMock()))
    assert 111 in botmod.STOP_CHATS
    update.message.reply_text.assert_awaited_once()


async def test_non_url_text_gets_hint():
    update = make_update("سلام")
    ctx = make_context()
    await botmod.h_text(update, ctx)
    update.message.reply_text.assert_awaited_once()
    assert ctx.bot.send_photo.await_count == 0
    assert ctx.bot.send_video.await_count == 0


# ---------------------------------------------------------------------------
# Single video: thumbnail+caption FIRST, then the video file
# ---------------------------------------------------------------------------


async def test_single_video_send_order_and_captions(tmp_path):
    update = make_update("https://www.youtube.com/watch?v=abc")
    ctx = make_context()
    fake_file = tmp_path / "abc.mp4"
    fake_file.write_bytes(b"x" * 1024)

    with patch.object(botmod.yt, "classify_url", return_value="video"), \
         patch.object(botmod.yt, "download", return_value=(fake_video_info(), fake_file)), \
         patch.object(botmod.yt, "fetch_thumbnail", AsyncMock(return_value=b"thumbbytes")), \
         patch.object(botmod.yt, "ensure_ready", return_value=(fake_file, False)), \
         patch.object(botmod.yt, "file_size", return_value=1024 * 1024), \
         patch.object(botmod.yt, "cleanup"):
        await botmod.h_text(update, ctx)

    # photo (thumbnail+caption) sent BEFORE the video file
    assert ctx.bot.send_photo.await_count == 1
    assert ctx.bot.send_video.await_count == 1
    photo_call = ctx.bot.send_photo.await_args_list[0]
    video_call = ctx.bot.send_video.await_args_list[0]
    assert photo_call.kwargs["chat_id"] == 111
    assert video_call.kwargs["chat_id"] == 111
    caption = photo_call.kwargs["caption"]
    assert "Song" in caption                      # name
    assert "https://www.youtube.com/watch?v=abc" in caption  # link
    assert photo_call.kwargs["photo"] == b"thumbbytes"
    # video is sent as a Path
    assert video_call.kwargs["video"] == fake_file


async def test_single_video_sends_document_when_video_rejected(tmp_path):
    update = make_update("https://youtu.be/abc")
    ctx = make_context()
    ctx.bot.send_video.side_effect = Exception("Bad Request: unsupported media")
    fake_file = tmp_path / "abc.webm"
    fake_file.write_bytes(b"x" * 100)

    with patch.object(botmod.yt, "classify_url", return_value="video"), \
         patch.object(botmod.yt, "download", return_value=(fake_video_info(), fake_file)), \
         patch.object(botmod.yt, "fetch_thumbnail", AsyncMock(return_value=b"t")), \
         patch.object(botmod.yt, "ensure_ready", return_value=(fake_file, False)), \
         patch.object(botmod.yt, "file_size", return_value=100), \
         patch.object(botmod.yt, "cleanup"):
        await botmod.h_text(update, ctx)

    assert ctx.bot.send_document.await_count == 1
    assert ctx.bot.send_document.await_args.kwargs["document"] == fake_file


async def test_download_failure_reports_error():
    update = make_update("https://youtu.be/bad")
    ctx = make_context()

    with patch.object(botmod.yt, "classify_url", return_value="video"), \
         patch.object(botmod.yt, "download", side_effect=RuntimeError("boom")):
        await botmod.h_text(update, ctx)

    status = update.message.reply_text.return_value
    assert status.edit_text.await_count >= 1
    last = status.edit_text.await_args_list[-1].args[0]
    assert "❌" in last and "boom" in last


async def test_download_error_strips_token():
    update = make_update("https://youtu.be/bad")
    ctx = make_context()
    botmod.TOKEN = "12345:SECRETXYZ"
    try:
        with patch.object(botmod.yt, "classify_url", return_value="video"), \
             patch.object(botmod.yt, "download",
                          side_effect=RuntimeError("fail 12345:SECRETXYZ")):
            await botmod.h_text(update, ctx)
    finally:
        botmod.TOKEN = ""
    status = update.message.reply_text.return_value
    last = status.edit_text.await_args_list[-1].args[0]
    assert "SECRETXYZ" not in last


# ---------------------------------------------------------------------------
# Playlist card + option buttons
# ---------------------------------------------------------------------------


async def test_playlist_link_sends_card_with_buttons():
    update = make_update("https://www.youtube.com/playlist?list=PLtest")
    ctx = make_context()

    with patch.object(botmod.yt, "classify_url", return_value="playlist"), \
         patch.object(botmod.yt, "extract", return_value=_flat_playlist_info()), \
         patch.object(botmod.yt, "fetch_thumbnail", AsyncMock(return_value=b"plthumb")):
        await botmod.h_text(update, ctx)

    assert ctx.bot.send_photo.await_count == 1
    assert ctx.bot.send_video.await_count == 0  # no video until user picks an option
    kwargs = ctx.bot.send_photo.await_args.kwargs
    caption = kwargs["caption"]
    assert "BTS Music Collection" in caption
    assert "3 ویدیو" in caption
    assert "https://www.youtube.com/playlist?list=PLtest" in caption
    keyboard = kwargs["reply_markup"]
    assert len(keyboard.inline_keyboard) == 2
    data = [b.callback_data for row in keyboard.inline_keyboard for b in row]
    assert data == ["all", "first"]
    # pending store keyed by (chat, card message id)
    assert (111, 901) in botmod.PENDING
    # the temporary status message is deleted
    update.message.reply_text.return_value.delete.assert_awaited()


async def test_unknown_site_playlist_probe():
    update = make_update("https://example.com/cool/playlist")
    ctx = make_context()

    with patch.object(botmod.yt, "classify_url", return_value=None), \
         patch.object(botmod.yt, "extract", return_value=_flat_playlist_info()), \
         patch.object(botmod.yt, "fetch_thumbnail", AsyncMock(return_value=None)):
        await botmod.h_text(update, ctx)

    assert ctx.bot.send_message.await_count == 1
    kwargs = ctx.bot.send_message.await_args.kwargs
    assert kwargs["reply_markup"] is not None
    assert "3 ویدیو" in kwargs["text"]


async def test_playlist_extract_failure_reports_error():
    update = make_update("https://www.youtube.com/playlist?list=PLx")
    ctx = make_context()
    with patch.object(botmod.yt, "classify_url", return_value="playlist"), \
         patch.object(botmod.yt, "extract", side_effect=RuntimeError("nope")):
        await botmod.h_text(update, ctx)
    status = update.message.reply_text.return_value
    last = status.edit_text.await_args_list[-1].args[0]
    assert "❌" in last and "nope" in last


# ---------------------------------------------------------------------------
# Callback: whole playlist one-by-one / first video
# ---------------------------------------------------------------------------


async def test_callback_all_sends_every_video_in_order():
    update, query = make_callback("all")
    ctx = make_context()
    botmod.PENDING[(111, 901)] = {
        "url": "https://pl",
        "entries": _flat_playlist_info()["entries"],
    }

    sent_videos = []

    async def fake_deliver(bot, chat_id, url, *, status=None, index=None, total=None, **kw):
        sent_videos.append((url, index, total))
        return True

    with patch.object(botmod, "deliver_video", side_effect=fake_deliver):
        await botmod.h_callback(update, ctx)

    query.answer.assert_awaited()
    assert [v[0] for v in sent_videos] == [
        "https://www.youtube.com/watch?v=aaa111",
        "https://www.youtube.com/watch?v=bbb222",
        "https://www.youtube.com/watch?v=ccc333",
    ]
    assert all(v[1] == i + 1 and v[2] == 3 for i, v in enumerate(sent_videos))
    # progress status message was created
    ctx.bot.send_message.assert_awaited()


async def test_callback_first_sends_only_one():
    update, query = make_callback("first")
    ctx = make_context()
    botmod.PENDING[(111, 901)] = {
        "url": "https://pl",
        "entries": _flat_playlist_info()["entries"],
    }

    called = []

    async def fake_deliver_playlist(bot, chat_id, url, *, status=None,
                                    only_first=False, entries=None, **kw):
        called.append((url, only_first))
        return True

    with patch.object(botmod, "deliver_playlist", side_effect=fake_deliver_playlist):
        await botmod.h_callback(update, ctx)

    assert called == [("https://pl", True)]


async def test_callback_expired_pending():
    update, query = make_callback("all")
    ctx = make_context()
    await botmod.h_callback(update, ctx)
    query.answer.assert_awaited()
    assert query.answer.await_args.kwargs.get("show_alert") is True
    assert ctx.bot.send_message.await_count == 0  # nothing sent


async def test_callback_busy_when_locked():
    update, query = make_callback("all")
    ctx = make_context()
    botmod.PENDING[(111, 901)] = {"url": "https://pl", "entries": []}
    lock = botmod._lock_for(111)
    await lock.acquire()
    try:
        await botmod.h_callback(update, ctx)
        assert query.answer.await_args.kwargs.get("show_alert") is True
        assert ctx.bot.send_message.await_count == 0
    finally:
        lock.release()


# ---------------------------------------------------------------------------
# Stop behaviour
# ---------------------------------------------------------------------------


async def test_stop_flag_interrupts_playlist():
    ctx = make_context()
    status = FakeStatus()
    entries = _flat_playlist_info()["entries"]
    calls = []

    async def fake_deliver(bot, chat_id, url, *, status=None, index=None, total=None, **kw):
        calls.append(url)
        if len(calls) == 1:
            botmod.STOP_CHATS.add(chat_id)  # user hits /stop during first video
        return True

    with patch.object(botmod, "deliver_video", side_effect=fake_deliver):
        await botmod.deliver_playlist(ctx.bot, 111, "https://pl",
                                      status=status, entries=entries)

    assert len(calls) == 1  # stopped after the first video
    last = status.edit_text.await_args_list[-1].args[0]
    assert "متوقف" in last


async def test_deliver_video_respects_preexisting_stop():
    ctx = make_context()
    botmod.STOP_CHATS.add(111)
    with patch.object(botmod.yt, "download") as dl:
        ok = await botmod.deliver_video(ctx.bot, 111, "https://x")
    assert ok is False
    dl.assert_not_called()
    assert ctx.bot.send_photo.await_count == 0


async def test_playlist_all_counts_failures(tmp_path):
    ctx = make_context()
    status = FakeStatus()
    entries = _flat_playlist_info()["entries"]
    results = iter([True, False, True])

    async def fake_deliver(bot, chat_id, url, *, status=None, index=None, total=None, **kw):
        return next(results)

    with patch.object(botmod, "deliver_video", side_effect=fake_deliver), \
         patch.object(botmod.yt, "extract"):
        await botmod.deliver_playlist(ctx.bot, 111, "https://pl",
                                      status=status, entries=entries)
    last = status.edit_text.await_args_list[-1].args[0]
    assert "2/3" in last


# ---------------------------------------------------------------------------
# Compression decision (cloud 50 MB limit vs local 2 GB)
# ---------------------------------------------------------------------------


def test_ensure_ready_no_compress_when_small(tmp_path, monkeypatch):
    monkeypatch.delenv("TELEGRAM_LOCAL_API_URL", raising=False)
    f = tmp_path / "v.mp4"
    f.write_bytes(b"0" * 1024)
    out, compressed = yt.ensure_ready(f)
    assert out == f and compressed is False


def test_ensure_ready_compresses_over_cloud_limit(tmp_path, monkeypatch):
    monkeypatch.delenv("TELEGRAM_LOCAL_API_URL", raising=False)
    f = tmp_path / "big.mp4"
    f.write_bytes(b"0" * 100)
    monkeypatch.setattr(yt, "file_size", lambda p: yt.CLOUD_LIMIT + 1)
    fake_out = tmp_path / "big_compressed.mp4"
    fake_out.write_bytes(b"0" * 10)
    monkeypatch.setattr(yt, "compress", lambda p, m: fake_out)
    out, compressed = yt.ensure_ready(f)
    assert compressed is True and out == fake_out


def test_ensure_ready_local_allows_large(tmp_path, monkeypatch):
    monkeypatch.setenv("TELEGRAM_LOCAL_API_URL", "http://127.0.0.1:8081/bot")
    f = tmp_path / "huge.mp4"
    f.write_bytes(b"0" * 10)
    monkeypatch.setattr(yt, "file_size", lambda p: 500 * 1024 * 1024)  # 500 MB
    out, compressed = yt.ensure_ready(f)
    assert compressed is False and out == f  # under the 1900 MB local limit


def test_sanitize_strips_token():
    botmod.TOKEN = "12345:SECRET_TOKEN_VALUE"
    try:
        assert "SECRET" not in botmod.sanitize("err 12345:SECRET_TOKEN_VALUE here")
    finally:
        botmod.TOKEN = ""


# ---------------------------------------------------------------------------
# State persistence (resume across runner restarts)
# ---------------------------------------------------------------------------


def test_state_roundtrip(state_dir):
    botmod.PENDING[(5, 9)] = {"url": "https://pl", "entries": [{"id": "a"}]}
    botmod.ACTIVE = {"chat_id": 5, "url": "https://pl",
                     "entries": [{"id": "a"}], "next": 2, "total": 3}
    botmod.save_state()

    botmod.PENDING.clear()
    botmod.ACTIVE = None
    data = botmod.load_state()

    assert (5, 9) in botmod.PENDING
    assert botmod.PENDING[(5, 9)]["url"] == "https://pl"
    assert data["active"]["next"] == 2
    assert data["active"]["total"] == 3


def test_load_state_missing_file(state_dir):
    data = botmod.load_state()
    assert data == {}
    assert not botmod.PENDING


async def test_deliver_playlist_persists_progress(state_dir):
    ctx = make_context()
    status = FakeStatus()
    entries = _flat_playlist_info()["entries"]
    snapshots = []

    async def fake_deliver(bot, chat_id, url, *, status=None, index=None, total=None, **kw):
        snapshots.append(botmod.ACTIVE["next"] if botmod.ACTIVE else None)
        return True

    with patch.object(botmod, "deliver_video", side_effect=fake_deliver):
        await botmod.deliver_playlist(ctx.bot, 111, "https://pl",
                                      status=status, entries=entries)

    # next-index advanced 0 -> 1 -> 2 and cleared when finished
    assert snapshots == [0, 1, 2]
    assert botmod.ACTIVE is None
    data = botmod.load_state()
    assert data["active"] is None


async def test_deliver_playlist_resumes_from_start_index(state_dir):
    ctx = make_context()
    status = FakeStatus()
    entries = _flat_playlist_info()["entries"]
    called = []

    async def fake_deliver(bot, chat_id, url, *, status=None, index=None, total=None, **kw):
        called.append((url, index, total))
        return True

    with patch.object(botmod, "deliver_video", side_effect=fake_deliver):
        await botmod.deliver_playlist(ctx.bot, 111, "https://pl",
                                      status=status, entries=entries, start_index=2)

    assert called == [("https://www.youtube.com/watch?v=ccc333", 3, 3)]


async def test_deliver_playlist_stop_clears_active(state_dir):
    ctx = make_context()
    status = FakeStatus()
    entries = _flat_playlist_info()["entries"]

    async def fake_deliver(bot, chat_id, url, *, status=None, index=None, total=None, **kw):
        botmod.STOP_CHATS.add(chat_id)
        return True

    with patch.object(botmod, "deliver_video", side_effect=fake_deliver):
        await botmod.deliver_playlist(ctx.bot, 111, "https://pl",
                                      status=status, entries=entries)

    assert botmod.ACTIVE is None
    assert botmod.load_state()["active"] is None


async def test_card_save_persists_pending(state_dir):
    update = make_update("https://www.youtube.com/playlist?list=PLtest")
    ctx = make_context()
    with patch.object(botmod.yt, "classify_url", return_value="playlist"), \
         patch.object(botmod.yt, "extract", return_value=_flat_playlist_info()), \
         patch.object(botmod.yt, "fetch_thumbnail", AsyncMock(return_value=b"pl")):
        await botmod.h_text(update, ctx)
    # card stored AND persisted
    assert (111, 901) in botmod.PENDING
    botmod.PENDING.clear()
    botmod.load_state()
    assert (111, 901) in botmod.PENDING
