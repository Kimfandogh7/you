"""Unit tests for yt_utils (no network, no real yt-dlp calls)."""

from __future__ import annotations

import yt_utils as yt


# ---------------------------------------------------------------------------
# URL classification
# ---------------------------------------------------------------------------

def test_classify_playlist():
    assert yt.classify_url(
        "https://www.youtube.com/playlist?list=PL5hrGMysD_Gv_KbOrsvLNWUSSjyBLGGZa"
    ) == "playlist"


def test_classify_watch_video():
    assert yt.classify_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ") == "video"


def test_classify_watch_with_list_is_video():
    # a watch URL with list param plays just that video
    assert yt.classify_url(
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=PLxxx"
    ) == "video"


def test_classify_youtu_be():
    assert yt.classify_url("https://youtu.be/dQw4w9WgXcQ") == "video"
    assert yt.classify_url("https://youtu.be/dQw4w9WgXcQ?list=PLxxx") == "video"


def test_classify_shorts_and_live():
    assert yt.classify_url("https://www.youtube.com/shorts/abc12345") == "video"
    assert yt.classify_url("https://www.youtube.com/live/abc12345") == "video"


def test_classify_channel_is_playlist():
    assert yt.classify_url("https://www.youtube.com/@BANGTANTV") == "playlist"


def test_classify_unknown_site_returns_none():
    assert yt.classify_url("https://vimeo.com/12345") is None


def test_classify_not_a_url():
    assert yt.classify_url("hello world") is None
    assert yt.classify_url("") is None


def test_looks_like_url():
    assert yt.looks_like_url("https://x.com/a")
    assert not yt.looks_like_url("just some text")
    assert not yt.looks_like_url("ftp://x.com/a")


# ---------------------------------------------------------------------------
# Flat playlist entries
# ---------------------------------------------------------------------------

def test_entry_url_from_id():
    assert (
        yt.entry_url({"id": "dQw4w9WgXcQ", "url": "dQw4w9WgXcQ"})
        == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    )


def test_entry_url_passthrough():
    assert yt.entry_url({"url": "https://example.com/v/1"}) == "https://example.com/v/1"


def test_entry_url_none():
    assert yt.entry_url({}) is None
    assert yt.entry_url(None) is None  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Thumbnails
# ---------------------------------------------------------------------------

def test_pick_thumbnail_prefers_thumbnail_key():
    assert yt.pick_thumbnail({"thumbnail": "http://a/b.jpg"}) == "http://a/b.jpg"
    assert (
        yt.pick_thumbnail({"thumbnails": [{"url": "http://x/1.jpg"}]})
        == "http://x/1.jpg"
    )
    assert yt.pick_thumbnail({}) is None


def test_playlist_thumbnail_builds_ytimg():
    entries = [{"id": "dQw4w9WgXcQ"}]
    assert (
        yt.playlist_thumbnail({}, entries)
        == "https://i.ytimg.com/vi/dQw4w9WgXcQ/maxresdefault.jpg"
    )
    assert yt.playlist_thumbnail({"thumbnail": "http://p.jpg"}, entries) == "http://p.jpg"
    assert yt.playlist_thumbnail({}, []) is None


# ---------------------------------------------------------------------------
# Captions / limits
# ---------------------------------------------------------------------------

def test_video_caption_plain():
    from bot import video_caption

    c = video_caption("My Song", "https://youtu.be/x")
    assert "🎬 My Song" in c
    assert "🔗 https://youtu.be/x" in c
    assert "/" not in c.split("\n")[0].replace("🎬 ", "")


def test_video_caption_with_index():
    from bot import video_caption

    c = video_caption("S", "u", index=3, total=12)
    assert "3/12" in c


def test_playlist_caption():
    from bot import playlist_caption

    c = playlist_caption("BTS", "https://pl", 42)
    assert "📚 BTS" in c and "42 ویدیو" in c


def test_upload_limit_cloud(monkeypatch):
    monkeypatch.delenv("TELEGRAM_LOCAL_API_URL", raising=False)
    assert yt.upload_limit() == yt.CLOUD_LIMIT
    assert yt.is_local_mode() is False


def test_upload_limit_local(monkeypatch):
    monkeypatch.setenv("TELEGRAM_LOCAL_API_URL", "http://127.0.0.1:8081/bot")
    assert yt.upload_limit() == yt.LOCAL_LIMIT
    assert yt.is_local_mode() is True


def test_best_format_is_highest_quality():
    assert yt.BEST_FORMAT == "bv*+ba/b"


# ---------------------------------------------------------------------------
# Bot-check strategy rotation / cookies
# ---------------------------------------------------------------------------


def test_strategies_include_tokenless_clients():
    names = [n for n, _ in yt.STRATEGIES]
    assert "android_vr" in names and "web_embedded" in names
    assert names[-1] == "default"  # yt-dlp default is the last fallback


def test_strategies_cookie_aware(tmp_path, monkeypatch):
    cf = tmp_path / "cookies.txt"
    cf.write_text("# Netscape\n")
    monkeypatch.setenv("YT_COOKIES_FILE", str(cf))
    cookie_strats = yt._strategies()
    names = [n for n, _ in cookie_strats]
    assert names[0] == "web_safari"  # documented combo with cookies
    clients_used = [c for _, clients in cookie_strats for c in (clients or [])]
    assert "tv" not in clients_used  # tv + cookies invalidates the session
    assert "android_vr" not in clients_used
    monkeypatch.delenv("YT_COOKIES_FILE", raising=False)
    assert yt._strategies() == yt.STRATEGIES  # cookie-less keeps tokenless order


def test_botcheck_error_detection():
    assert yt.is_botcheck_error("ERROR: Sign in to confirm you're not a bot")
    assert yt.is_botcheck_error("HTTP Error 403: Forbidden")
    assert not yt.is_botcheck_error("Video unavailable")
    assert not yt.is_botcheck_error("Private video")


def test_opts_include_strategy_and_cookiefile(tmp_path, monkeypatch):
    cf = tmp_path / "cookies.txt"
    cf.write_text("# Netscape\n")
    monkeypatch.setenv("YT_COOKIES_FILE", str(cf))
    opts = yt._opts(strategy=["android_vr"])
    assert opts["extractor_args"] == {"youtube": {"player_client": ["android_vr"]}}
    assert opts["cookiefile"] == str(cf)
    opts2 = yt._opts()
    assert "extractor_args" not in opts2
    assert opts2["cookiefile"] == str(cf)


def test_opts_without_cookiefile(monkeypatch):
    monkeypatch.delenv("YT_COOKIES_FILE", raising=False)
    opts = yt._opts()
    assert "cookiefile" not in opts


async def test_extract_rotates_on_botcheck(monkeypatch):
    calls = []

    def fake_run(url, *, download, flat, strategy):
        calls.append(strategy)
        if strategy is None or strategy == ["mweb", "tv", "web_safari"]:
            if len(calls) < 3:
                raise RuntimeError("Sign in to confirm you're not a bot")
        return {"title": "ok", "formats": []}

    monkeypatch.setattr(yt, "_run", fake_run)
    info = yt.extract("https://www.youtube.com/watch?v=x")
    assert info["title"] == "ok"
    # first two strategies were tried before success
    assert calls[0] == ["android_vr"]
    assert info is not None


def test_extract_raises_non_botcheck_immediately(monkeypatch):
    def fake_run(url, *, download, flat, strategy):
        raise RuntimeError("Video unavailable")

    monkeypatch.setattr(yt, "_run", fake_run)
    import pytest as _pytest

    with _pytest.raises(RuntimeError, match="Video unavailable"):
        yt.extract("https://www.youtube.com/watch?v=x")


def test_download_rotates_on_botcheck(monkeypatch, tmp_path):
    calls = []

    def fake_run(url, *, download, flat, strategy):
        calls.append(strategy)
        if strategy == ["android_vr"]:
            raise RuntimeError("Sign in to confirm you're not a bot")
        fake_file = tmp_path / "abc.mp4"
        fake_file.write_bytes(b"x" * 10)
        return {"id": "abc", "requested_downloads": [{"filepath": str(fake_file)}]}

    monkeypatch.setattr(yt, "_run", fake_run)
    info, path = yt.download("https://www.youtube.com/watch?v=x")
    assert path.exists()
    assert calls[0] == ["android_vr"]
    assert calls[1] == ["web_embedded"]
