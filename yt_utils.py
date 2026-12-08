"""yt-dlp helpers: extraction, highest-quality download, thumbnails, size handling."""

from __future__ import annotations

import logging
import os
import random
import re
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx

log = logging.getLogger("yt")

DL_DIR = Path(os.environ.get("TG_BOT_DL_DIR", str(Path(tempfile.gettempdir()) / "tgbot_dl")))
DL_DIR.mkdir(parents=True, exist_ok=True)

# Cloud Bot API upload limit is 50 MB -> stay safely below it.
CLOUD_LIMIT = 49 * 1024 * 1024
# Local Bot API server (--local) allows uploads up to 2000 MB.
LOCAL_LIMIT = 1900 * 1024 * 1024

# Highest quality: best video + best audio (merged by ffmpeg), fallback best single file.
BEST_FORMAT = "bv*+ba/b"

BASE_OPTS: dict = {
    "format": BEST_FORMAT,
    "outtmpl": str(DL_DIR / "%(id)s" / "%(id)s.%(ext)s"),
    "retries": 10,
    "fragment_retries": 10,
    "socket_timeout": 30,
    "noplaylist": True,
    "quiet": True,
    "noprogress": True,
    "no_warnings": False,
}

# --- YouTube bot-check defence -------------------------------------------
# Datacenter IPs get "Sign in to confirm you're human" on the player endpoint.
# Strategy 1: rotate player clients that need no PO token / login (account untouched).
# Strategy 2 (optional): cookies.txt (repo secret YT_COOKIES) — used automatically
# when present, but only AFTER the cookie-less clients, so the account session is
# touched as rarely as possible (ban protection).

STRATEGIES: list[tuple[str, list[str] | None]] = [
    ("android_vr", ["android_vr"]),          # no PO token, no login needed
    ("web_embedded", ["web_embedded"]),      # no PO token (embeddable videos)
    ("mweb_tv_safari", ["mweb", "tv", "web_safari"]),  # needs GVS token/cookies
    ("default", None),                       # yt-dlp's own selection
]

BOTCHECK_MARKERS = (
    "Sign in to confirm",
    "confirm you're not a bot",
    "confirm you’re not a bot",
    "confirm you’re human",
    "confirm you're human",
    "LOGIN_REQUIRED",
    "use --cookies",
    "HTTP Error 403",
    "HTTP Error 429",
)


def is_botcheck_error(err: object) -> bool:
    text = str(err)
    return any(marker in text for marker in BOTCHECK_MARKERS)


def _cookiefile() -> str | None:
    path = os.environ.get("YT_COOKIES_FILE", "")
    if path and Path(path).exists():
        return path
    return None


def _strategies() -> list[tuple[str, list[str] | None]]:
    """Cookie-aware rotation order.

    With a cookies file present only pair clients that authenticate the same
    way a logged-in browser does.  yt-dlp docs: never pair cookies with
    player_client=tv (it authenticates differently and invalidates the
    exported session), and prefer web_safari, which is not separately
    challenged.  Cookie-less runs keep the tokenless STRATEGIES rotation.
    """
    if _cookiefile():
        return [
            ("web_safari", ["web_safari"]),   # documented combo with cookies
            ("web_embedded", ["web_embedded"]),  # no PO token needed
            ("mweb", ["mweb"]),
            ("default", None),
        ]
    return STRATEGIES


def _opts(*, flat: bool = False, strategy: list[str] | None = None) -> dict:
    opts = dict(BASE_OPTS)
    if flat:
        opts.update({"extract_flat": "in_playlist", "noplaylist": False})
    if strategy:
        opts["extractor_args"] = {"youtube": {"player_client": strategy}}
    cf = _cookiefile()
    if cf:
        opts["cookiefile"] = cf
    return opts


def _run(url: str, *, download: bool, flat: bool, strategy: list[str] | None) -> dict:
    with _ydl(_opts(flat=flat, strategy=strategy)) as ydl:
        return ydl.extract_info(url, download=download) or {}


def is_local_mode() -> bool:
    """True when a local Bot API server URL is configured."""
    return bool(os.environ.get("TELEGRAM_LOCAL_API_URL"))


def upload_limit() -> int:
    return LOCAL_LIMIT if is_local_mode() else CLOUD_LIMIT


# ---------------------------------------------------------------------------
# URL classification (YouTube-specific fast path; generic fallback elsewhere)
# ---------------------------------------------------------------------------

_YT_HOSTS = {"youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be", "youtube-nocookie.com"}


def classify_url(url: str) -> str | None:
    """Return 'video', 'playlist' or None (unknown site / not a URL)."""
    url = (url or "").strip()
    if not re.match(r"^https?://", url, re.I):
        return None
    try:
        parsed = urlparse(url)
    except Exception:
        return None
    host = (parsed.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if host not in _YT_HOSTS:
        return None
    if host == "youtu.be":
        return "video"
    path = parsed.path or "/"
    query = parse_qs(parsed.query)
    if path.startswith("/playlist"):
        return "playlist"
    if "v" in query:
        return "video"
    if "list" in query:
        return "playlist"
    if path.startswith(("/watch", "/shorts/", "/live/", "/embed/", "/v/")):
        return "video"
    if path.startswith(("/channel/", "/@", "/user/", "/c/")):
        return "playlist"
    return None


def looks_like_url(text: str) -> bool:
    return bool(re.match(r"^https?://\S+$", (text or "").strip(), re.I))


def entry_url(entry: dict) -> str | None:
    """Build a direct video URL from a flat playlist entry."""
    if not entry:
        return None
    u = entry.get("webpage_url") or entry.get("url") or ""
    if u.startswith("http"):
        # A watch URL carrying a playlist would re-expand; strip list params.
        return u
    vid = entry.get("id") or u
    if vid:
        return f"https://www.youtube.com/watch?v={vid}"
    return None


def pick_thumbnail(info: dict) -> str | None:
    if not info:
        return None
    t = info.get("thumbnail")
    if t:
        return t
    thumbs = info.get("thumbnails") or []
    if thumbs:
        return thumbs[-1].get("url")
    return None


def playlist_thumbnail(info: dict, entries: list) -> str | None:
    t = info.get("thumbnail")
    if t:
        return t
    if entries:
        first_id = entries[0].get("id")
        if first_id and re.fullmatch(r"[0-9A-Za-z_-]{6,}", str(first_id)):
            return f"https://i.ytimg.com/vi/{first_id}/maxresdefault.jpg"
    return None


# ---------------------------------------------------------------------------
# Extraction / download (blocking; call via asyncio.to_thread)
# ---------------------------------------------------------------------------


def _ydl(opts: dict):
    from yt_dlp import YoutubeDL

    return YoutubeDL(opts)


def extract(
    url: str,
    *,
    flat_playlist: bool = False,
    strategy: list[str] | None = None,
    rotate: bool = True,
) -> dict:
    """Extract metadata (no download).

    strategy=None + rotate=True -> walk STRATEGIES on bot-check errors.
    Passing an explicit strategy pins it (used by the probe matrix).
    """
    if strategy is not None or not rotate:
        return _run(url, download=False, flat=flat_playlist, strategy=strategy)
    last: Exception | None = None
    for name, clients in _strategies():
        try:
            info = _run(url, download=False, flat=flat_playlist, strategy=clients)
            if name != "default":
                log.info("extract ok via strategy=%s", name)
            return info
        except Exception as e:
            last = e
            if not is_botcheck_error(e):
                raise
            log.warning("strategy %s blocked for extract: %s", name, str(e)[:160])
            time.sleep(random.uniform(2.0, 5.0))
    raise last if last else RuntimeError("extraction failed")


def download(url: str, *, strategy: list[str] | None = None) -> tuple[dict, Path]:
    """Download at highest quality with bot-check strategy rotation."""
    if strategy is not None:
        info = _run(url, download=True, flat=False, strategy=strategy)
    else:
        info = None
        last: Exception | None = None
        for name, clients in _strategies():
            try:
                info = _run(url, download=True, flat=False, strategy=clients)
                if name != "default":
                    log.info("download ok via strategy=%s", name)
                break
            except Exception as e:
                last = e
                if not is_botcheck_error(e):
                    raise
                log.warning("strategy %s blocked for download: %s", name, str(e)[:160])
                time.sleep(random.uniform(2.0, 5.0))
        if info is None:
            raise last if last else RuntimeError("download failed")
    path = _find_file(info)
    return info, path


def _find_file(info: dict) -> Path:
    for rd in info.get("requested_downloads") or []:
        fp = rd.get("filepath")
        if fp and Path(fp).exists():
            return Path(fp)
    for entry in info.get("entries") or []:
        if entry:
            try:
                return _find_file(entry)
            except FileNotFoundError:
                continue
    vid = info.get("id")
    if vid:
        folder = DL_DIR / str(vid)
        if folder.is_dir():
            for f in sorted(folder.glob("*"), key=lambda p: p.stat().st_size, reverse=True):
                if f.suffix not in (".part", ".ytdl") and f.is_file():
                    return f
    raise FileNotFoundError("downloaded file not found")


def cleanup(*paths: Path | None) -> None:
    for p in paths:
        if not p:
            continue
        try:
            p = Path(p)
            if p.exists():
                p.unlink()
            parent = p.parent
            if parent != DL_DIR and parent.is_dir() and not any(parent.iterdir()):
                parent.rmdir()
        except Exception as e:  # cleanup is best-effort
            log.warning("cleanup failed for %s: %s", p, e)


# ---------------------------------------------------------------------------
# Thumbnails
# ---------------------------------------------------------------------------


async def fetch_thumbnail(url: str | None) -> bytes | None:
    if not url:
        return None
    candidates = [url]
    if "maxresdefault" in url:
        candidates.append(url.replace("maxresdefault", "hqdefault"))
    for cand in candidates:
        try:
            async with httpx.AsyncClient(
                timeout=25, follow_redirects=True, headers={"User-Agent": "Mozilla/5.0"}
            ) as client:
                resp = await client.get(cand)
                if resp.status_code == 200 and 0 < len(resp.content) < 10_000_000:
                    return resp.content
        except Exception as e:
            log.warning("thumbnail fetch failed (%s): %s", cand, e)
    return None


# ---------------------------------------------------------------------------
# Size handling / compression (cloud API has a 50 MB upload cap)
# ---------------------------------------------------------------------------


def file_size(path: Path) -> int:
    return Path(path).stat().st_size


def _ffprobe_duration(path: Path) -> float:
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, timeout=60, check=False,
        )
        return float(out.stdout.strip())
    except Exception as e:
        log.warning("ffprobe failed: %s", e)
        return 0.0


def compress(path: Path, max_bytes: int) -> Path:
    """Single-pass H.264/AAC re-encode aimed at max_bytes; retries at lower bitrates."""
    duration = _ffprobe_duration(path)
    if duration <= 0:
        raise RuntimeError("could not determine video duration for compression")
    out = path.with_name(path.stem + "_compressed.mp4")
    base_kbps = max(300, int(max_bytes * 8 * 0.90 / duration / 1000))
    scales = [None, None, "scale=-2:720", "scale=-2:480"]
    for factor in (1.0, 0.75, 0.55):
        for scale in scales:
            v_kbps = max(200, int(base_kbps * factor * 0.87))
            a_kbps = max(64, min(160, int(base_kbps * factor * 0.13)))
            cmd = [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-i", str(path),
                "-c:v", "libx264", "-preset", "veryfast",
                "-b:v", f"{v_kbps}k", "-maxrate", f"{int(v_kbps * 1.3)}k",
                "-bufsize", f"{int(v_kbps * 2)}k",
                "-c:a", "aac", "-b:a", f"{a_kbps}k",
                "-movflags", "+faststart",
            ]
            if scale:
                cmd[6:6] = ["-vf", scale]
            if out.exists():
                out.unlink()
            log.info("compressing %s -> %s kbps (scale=%s)", path.name, v_kbps, scale)
            subprocess.run(cmd, check=True, capture_output=True, timeout=3600)
            if out.exists() and out.stat().st_size <= max_bytes:
                return out
    if out.exists():
        out.unlink()
    raise RuntimeError("could not compress video under the size limit")


def ensure_ready(path: Path) -> tuple[Path, bool]:
    """Return (path_to_send, was_compressed), compressing only if over the API limit."""
    path = Path(path)
    limit = upload_limit()
    size = file_size(path)
    if size <= limit:
        return path, False
    compressed = compress(path, limit)
    return compressed, True
