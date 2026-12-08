"""YouTube cookie vault — a small local web app (stdlib only).

Flow (passwords are NEVER entered here; login happens on youtube.com itself):
  1. User signs in to YouTube in their own browser (ideally a private window).
  2. User exports cookies.txt with a browser extension (e.g. "Get cookies.txt LOCALLY").
  3. User uploads the file here. The page validates it and offers a copy button
     so the user can paste it into the repository secret YT_COOKIES (or the
     runner can fetch it directly — that endpoint is restricted to GitHub
     Actions IP ranges).

Run: python webapp/vault.py  (listens on 0.0.0.0:$PORT)
"""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import secrets
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
log = logging.getLogger("vault")

PORT = int(os.environ.get("VAULT_PORT", "8787"))
DATA_DIR = Path(os.environ.get("VAULT_DATA", str(Path(__file__).resolve().parent / "data")))
COOKIES_FILE = DATA_DIR / "cookies.txt"
META_FILE = DATA_DIR / "meta.json"
UPLOAD_TOKEN = os.environ.get("VAULT_UPLOAD_TOKEN") or secrets.token_urlsafe(24)

# Critical cookies a YouTube session should contain.
CRITICAL = {"SID", "HSID", "SSID", "APISID", "SAPISID"}
IMPORTANT = {"__Secure-1PAPISID", "__Secure-3PAPISID", "LOGIN_INFO", "YSC", "VISITOR_INFO1_LIVE"}

GH_META_URL = "https://api.github.com/meta"
_gh_cidrs: list[ipaddress._BaseNetwork] = []
_gh_meta_fetched = 0.0


def load_gh_cidrs(force: bool = False) -> list:
    """GitHub Actions outbound IP ranges (public via api.github.com/meta)."""
    global _gh_cidrs, _gh_meta_fetched
    if _gh_cidrs and not force and time.time() - _gh_meta_fetched < 600:
        return _gh_cidrs
    try:
        import urllib.request

        req = urllib.request.Request(GH_META_URL, headers={"User-Agent": "cookie-vault"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode())
        _gh_cidrs = [ipaddress.ip_network(c) for c in data.get("actions", [])]
        _gh_meta_fetched = time.time()
        log.info("loaded %d GitHub Actions CIDRs", len(_gh_cidrs))
    except Exception as e:
        log.warning("gh meta fetch failed: %s", e)
    return _gh_cidrs


def is_github_action_ip(ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return any(addr in net for net in load_gh_cidrs())


def validate_cookies(text: str) -> dict:
    """Basic Netscape cookies.txt sanity check (never sees passwords)."""
    issues: list[str] = []
    names: set[str] = set()
    yt_lines = 0
    total = 0
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 7:
            issues.append(f"خطای فرمت در خط: {line[:60]}")
            continue
        total += 1
        domain, _, _, _, name = parts[0], parts[1], parts[2], parts[3], parts[4]
        names.add(name)
        if "youtube.com" in domain or "google.com" in domain:
            yt_lines += 1
    if total == 0:
        issues.append("هیچ کوکی‌ای پیدا نشد (فرمت Netscape/cookies.txt لازم است)")
    if yt_lines == 0:
        issues.append("کوکی مربوط به youtube.com/google.com وجود ندارد")
    missing = sorted(CRITICAL - names)
    if missing and total:
        issues.append("کوکی‌های حیاتی جا افتاده: " + ", ".join(missing))
    if not any(n in names for n in IMPORTANT) and total:
        issues.append("کوکی نشست ورود (LOGIN_INFO یا __Secure-1PAPISID) یافت نشد — احتمالاً لاگین نیستید")
    return {
        "ok": not issues,
        "issues": issues,
        "total_lines": total,
        "youtube_lines": yt_lines,
        "has_login": bool(names & IMPORTANT),
        "critical_present": sorted(CRITICAL & names),
    }


def read_meta() -> dict:
    try:
        return json.loads(META_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def write_meta(meta: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    META_FILE.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")


PAGE = """<!doctype html>
<html lang="fa" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>ورود با گوگل — اتصال ربات</title>
<style>
  :root { color-scheme: dark; }
  * { box-sizing: border-box; }
  body { font-family: Tahoma, Vazirmatn, sans-serif; background:#0f1115; color:#e6e6e6;
         max-width: 760px; margin: 1.5rem auto; padding: 0 1rem; line-height: 1.9; }
  h1 { color:#7cc4ff; font-size:1.45rem; text-align:center; }
  h2 { color:#ffd479; font-size:1.05rem; margin-top:1.6rem; }
  .card { background:#171a21; border:1px solid #2a2f3a; border-radius:14px; padding:1rem 1.2rem; margin:.9rem 0; }
  .warn { border-color:#a33; background:#2a1414; }
  .ok { border-color:#2a6a3a; background:#12251a; }
  .stepbox { display:flex; gap:.8rem; align-items:flex-start; }
  .gbtn { display:flex; align-items:center; gap:.7rem; background:#fff; color:#1f1f1f; border:0;
          border-radius:10px; padding:.75rem 1.4rem; font-size:1.05rem; font-weight:bold;
          cursor:pointer; width:100%; justify-content:center; font-family:inherit; }
  .gbtn:hover { background:#f1f3f4; }
  .gbtn .g { color:#4285F4; font-size:1.3rem; }
  .btn { background:#2563eb; color:#fff; border:0; border-radius:8px; padding:.6rem 1.1rem;
         font-size:1rem; cursor:pointer; text-decoration:none; display:inline-block; font-family:inherit; }
  .btn.alt { background:#374151; } .btn.good { background:#16a34a; }
  input[type=file] { display:none; }
  .mono { direction:ltr; text-align:left; font-family:monospace; font-size:.85rem; background:#0b0d12;
          padding:.6rem; border-radius:8px; overflow:auto; white-space:pre-wrap; word-break:break-all; }
  .step { display:flex; gap:.7rem; align-items:flex-start; margin:.7rem 0; opacity:.55; transition:opacity .3s; }
  .step.active { opacity:1; }
  .num { background:#2563eb; color:#fff; border-radius:50%; width:1.7rem; height:1.7rem; flex:none;
         display:flex; align-items:center; justify-content:center; font-size:.9rem; margin-top:.25rem; }
  .step.active .num { background:#16a34a; }
  #result { white-space:pre-wrap; }
  a { color:#7cc4ff; }
  .small { font-size:.85rem; color:#9aa3b2; }
  .center { text-align:center; }
  .divider { height:1px; background:#2a2f3a; margin:1.2rem 0; }
  .tag { display:inline-block; background:#2563eb; color:#fff; border-radius:6px; padding:.05rem .5rem;
         font-size:.85rem; margin:0 .15rem; }
</style>
</head>
<body>

<h1>🔐 ورود و اتصال امن ربات به یوتیوب</h1>

<div class="card warn center">
  رمز عبور گوگل را <b>هرگز</b> در این صفحه یا هیچ سایتی جز google.com وارد نکنید.<br>
  <span class="small">دکمه زیر صفحهٔ <b>رسمی گوگل</b> را باز می‌کند — رمز فقط به گوگل داده می‌شود؛ این صفحه اصلاً آن را نمی‌بیند.</span>
</div>

<div class="card center stepbox" style="flex-direction:column; gap:.8rem;">
  <div style="width:100%"><b>قدم ۱ — ورود با گوگل:</b></div>
  <button class="gbtn" onclick="googleLogin()">
    <span class="g">G</span> ورود با گوگل (Sign in with Google)
  </button>
  <div class="small" id="loginHint">در پنجرهٔ بازشده وارد حساب خود شوید (ترجیحاً پنجرهٔ خصوصی مرورگر).</div>
</div>

<div class="divider"></div>

<h2>مراحل تکمیل اتصال</h2>

<div class="step active" id="s1">
  <div class="num">۱</div>
  <div>با دکمهٔ بالا وارد یوتیوب/گوگل شوید و مطمئن شوید در youtube.com لاگین هستید.</div>
</div>

<div class="step" id="s2">
  <div class="num">۲</div>
  <div>
    از همان پنجره، با افزونهٔ «Get cookies.txt LOCALLY» (Chrome/Firefox) فایل
    <span class="mono" style="display:inline;padding:.1rem .3rem">cookies.txt</span> را خروجی بگیرید.
    <div class="small">خروجی از پنجرهٔ خصوصی = دوام بیشتر کوکی (یوتیوب کمتر می‌چرخاند).</div>
  </div>
</div>

<div class="step" id="s3">
  <div class="num">۳</div>
  <div>
    فایل را آپلود کنید تا بررسی شود:
    <div style="margin-top:.5rem">
      <label class="btn"><input type="file" id="f" accept=".txt" onchange="upload()">📂 انتخاب فایل cookies.txt</label>
    </div>
  </div>
</div>

<div class="step" id="s4">
  <div class="num">۴</div>
  <div>
    محتوا را کپی کنید و در تنظیمات مخزن گیت‌هاب به عنوان Secret بگذارید (نام: <span class="tag">YT_COOKIES</span>):
    <div style="margin:.5rem 0">
      <button class="btn alt" onclick="copyContent()">📋 کپی محتوای cookies.txt</button>
      <a class="btn alt" href="https://github.com/Kimfandogh7/you/settings/secrets/actions" target="_blank" rel="noopener">opens GitHub Secrets ↗</a>
    </div>
    <div class="small">بعد از ذخیرهٔ Secret، ربات در اجراهای بعدی به‌صورت خودکار از کوکی استفاده می‌کند.</div>
  </div>
</div>

<div class="card" id="statusCard" style="display:none">
  <b>نتیجه بررسی:</b><div id="result"></div>
</div>

<h2>🛡️ محافظت از حساب شما</h2>
<div class="card ok">
  • کوکی فقط <b>پشتیبان</b> است — اول راه‌های بدون حساب امتحان می‌شوند؛ حساب فقط وقتی لازم است استفاده می‌شود.<br>
  • بین هر دانلود <b>۵ تا ۱۵ ثانیه</b> تصادفی فاصله؛ دانلودها همیشه <b>سریالی</b> (نه هم‌زمان).<br>
  • سقف نرم حدود <b>۲۰ ویدیو در ساعت</b> — خیلی کمتر از سقف حدودی یوتیوب (≈۳۰۰/ساعت).<br>
  • هیچ محدودیتی روی <b>کیفیت (تا 4K)</b> یا قابلیت‌های ربات نیست؛ فقط نرخ ارسال برای ایمنی آرام است.
</div>

<div class="card small" id="serverStatus">در حال بررسی وضعیت سرور…</div>

<script>
const TOKEN = "__TOKEN__";
function googleLogin(){
  document.getElementById('s2').classList.add('active');
  document.getElementById('loginHint').innerHTML =
    '✅ پنجره گوگل باز شد — بعد از لاگین، به همین صفحه برگردید و قدم ۲ را انجام دهید.';
  window.open('https://accounts.google.com/ServiceLogin?hl=fa&continue=https%3A%2F%2Fwww.youtube.com%2F',
              '_blank', 'noopener');
}
async function upload(){
  const f = document.getElementById('f').files[0];
  if(!f) return;
  try{
    const r = await fetch('/upload', {method:'POST', headers:{'X-Vault-Token':TOKEN}, body: await f.arrayBuffer()});
    const j = await r.json();
    const card = document.getElementById('statusCard'); card.style.display='block';
    const res = document.getElementById('result');
    if(j.ok){
      card.className='card ok';
      res.textContent = '✅ فایل معتبر — ' + j.youtube_lines + ' کوکی یوتیوب/گوگل پیدا شد. حالا قدم ۴ را انجام دهید.';
      document.getElementById('s3').classList.add('active');
      document.getElementById('s4').classList.add('active');
      document.getElementById('s4').scrollIntoView({behavior:'smooth'});
    } else {
      card.className='card warn';
      res.textContent = '❌ مشکل:\n' + (j.issues||[]).join('\n');
      document.getElementById('s3').classList.add('active');
    }
  }catch(e){ alert('خطا در آپلود: '+e); }
}
async function copyContent(){
  try{
    const r = await fetch('/content'); const t = await r.text();
    if(!t || t.startsWith('{')){ alert('هنوز فایل معتبری آپلود نشده است'); return; }
    await navigator.clipboard.writeText(t);
    alert('کپی شد ✔ حالا در صفحه Secrets گیت‌هاب Paste کنید.');
    document.getElementById('s4').classList.add('active');
  }catch(e){ alert('خطا: '+e); }
}
fetch('/status').then(r=>r.json()).then(j=>{
  const el = document.getElementById('serverStatus');
  el.innerHTML = j.uploaded
    ? 'وضعیت سرور: فایل کوکی موجود است (آپلود: ' + j.uploaded_at + ') — ' + j.lines + ' خط'
    : 'وضعیت سرور: هنوز فایلی آپلود نشده است.';
  if(j.uploaded){
    document.getElementById('s2').classList.add('active');
    document.getElementById('s3').classList.add('active');
  }
}).catch(()=>{});
</script>
</body>
</html>

"""


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # quieter logs
        log.info("%s %s", self.address_string(), fmt % args)

    def _send(self, code: int, body: bytes, ctype: str = "text/plain; charset=utf-8") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj: dict) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def _client_ip(self) -> str:
        xff = self.headers.get("X-Forwarded-For")
        if xff:
            return xff.split(",")[0].strip()
        return self.client_address[0]

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            html = PAGE.replace("__TOKEN__", UPLOAD_TOKEN)
            self._send(200, html.encode(), "text/html; charset=utf-8")
        elif path == "/health":
            self._json(200, {"ok": True})
        elif path == "/status":
            meta = read_meta()
            self._json(200, {
                "uploaded": COOKIES_FILE.exists(),
                "uploaded_at": meta.get("uploaded_at"),
                "lines": meta.get("lines"),
                "validation": meta.get("validation"),
            })
        elif path == "/content":
            # who may read the cookies: only GitHub Actions egress IPs
            ip = self._client_ip()
            if not is_github_action_ip(ip):
                log.warning("denied /content from %s", ip)
                self._json(403, {"ok": False, "error": f"forbidden for {ip}"})
                return
            if not COOKIES_FILE.exists():
                self._json(404, {"ok": False, "error": "no cookies"})
                return
            self._send(200, COOKIES_FILE.read_bytes(), "text/plain; charset=utf-8")
        else:
            self._json(404, {"ok": False, "error": "not found"})

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        if path != "/upload":
            self._json(404, {"ok": False, "error": "not found"})
            return
        if self.headers.get("X-Vault-Token") != UPLOAD_TOKEN:
            self._json(403, {"ok": False, "error": "bad token"})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > 2 * 1024 * 1024:
            self._json(400, {"ok": False, "error": "empty or too large"})
            return
        body = self.rfile.read(length)
        try:
            text = body.decode("utf-8", errors="replace")
        except Exception:
            self._json(400, {"ok": False, "error": "decode failed"})
            return
        result = validate_cookies(text)
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        COOKIES_FILE.write_text(text, encoding="utf-8")
        write_meta({
            "uploaded_at": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()),
            "lines": result["total_lines"],
            "validation": result,
        })
        log.info("cookies uploaded: ok=%s lines=%s", result["ok"], result["total_lines"])
        self._json(200, result)


def main() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    load_gh_cidrs(force=True)
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    log.info("cookie vault listening on 0.0.0.0:%s upload_token=%s", PORT, UPLOAD_TOKEN)
    server.serve_forever()


if __name__ == "__main__":
    main()
