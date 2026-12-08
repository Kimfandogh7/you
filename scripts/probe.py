"""One-shot probe: playlist info + per-strategy full-extraction matrix.

Reports through GitHub workflow-command annotations (readable after the job).
Env: PROBE_URL
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import yt_utils as yt  # noqa: E402

logging.basicConfig(level=logging.WARNING)


def notice(msg: str) -> None:
    print(f"::notice::{msg}", flush=True)


def err(msg: str) -> None:
    print(f"::error::{msg}", flush=True)


def heights_of(info: dict) -> list[int]:
    fmts = info.get("formats") or []
    return sorted({f.get("height") for f in fmts if f.get("height")}, reverse=True)


def main() -> int:
    url = os.environ.get("PROBE_URL", "").strip()
    if not url:
        err("PROBE_URL not set")
        return 1
    try:
        info = yt.extract(url, flat_playlist=True, rotate=False)
    except Exception as e:
        err(f"flat extract failed: {type(e).__name__}: {str(e)[:250]}")
        return 1

    if info.get("_type") == "playlist":
        entries = [e for e in (info.get("entries") or []) if e]
        notice(f"PLAYLIST title={(info.get('title') or '?')[:50]!r} count={len(entries)}")
        for i, e in enumerate(entries[:3], 1):
            notice(f"ENTRY {i}: id={e.get('id')} title={(e.get('title') or '?')[:55]}")
        first_id = entries[0].get("id") if entries else None
        if not first_id:
            err("no entries")
            return 1
        watch = f"https://www.youtube.com/watch?v={first_id}"
    else:
        watch = info.get("webpage_url") or url
        notice(f"VIDEO title={(info.get('title') or '?')[:55]!r} id={info.get('id')}")

    notice(f"MATRIX on {watch}")
    first_ok: tuple[str, list[str] | None] | None = None
    for name, clients in yt.STRATEGIES:
        try:
            full = yt.extract(watch, strategy=clients, rotate=False)
            hs = heights_of(full)
            notice(f"STRAT {name}: OK heights={hs[:8]}")
            if first_ok is None:
                first_ok = (name, clients)
        except Exception as e:
            notice(f"STRAT {name}: FAIL {str(e)[:90]}")

    if first_ok is None:
        err("all strategies failed at extraction")
        return 1

    # end-to-end: actually download with the first working strategy
    name, clients = first_ok
    try:
        dl_info, path = yt.download(watch, strategy=clients)
        size_mb = path.stat().st_size / (1024 * 1024)
        notice(f"DOWNLOAD via {name}: OK {size_mb:.1f}MB file={path.name}")
        yt.cleanup(path)
    except Exception as e:
        err(f"DOWNLOAD via {name} failed: {str(e)[:250]}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
