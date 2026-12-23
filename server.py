#!/usr/bin/env python3
"""errordownloads - cloud version for Hugging Face Spaces (or any Linux host).

Same web API and behaviour as server.ps1 (the Windows version), using only the Python standard library
plus the yt-dlp and ffmpeg programs installed by the Dockerfile.

  GET /                      the website (index.html)
  GET /api/info?url=...      start a link lookup      -> {"id"}
  GET /api/info?id=...       lookup result            -> {"pending":true} | {"meta","formats","captions"} | {"error"}
  GET /api/start?url=&q=...  start a download         -> {"id"}
  GET /api/status?id=...     download progress        -> {"state","percent",...}
  GET /api/file?id=...       the finished file
"""
import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get("PORT", "7860"))
# Windows PC backup server (pc/run.ps1): a few spots below work differently there. Phone and cloud are unchanged.
IS_WIN = os.name == "nt"
# Address to listen on. The PC backup sets 127.0.0.1 (only its own tunnel may connect); default as before.
BIND_HOST = os.environ.get("BIND_HOST", "0.0.0.0")
ROOT = os.path.dirname(os.path.abspath(__file__))
def _pick_tmp():
    """Windows: the user's own private temp folder. Linux servers: /tmp. Termux on Android has no usable /tmp,
    so there it is Termux's own temp folder (tempfile knows it)."""
    if IS_WIN:
        return tempfile.gettempdir()
    if os.path.isdir("/tmp") and os.access("/tmp", os.W_OK | os.X_OK):
        return "/tmp"
    return tempfile.gettempdir()


TMP = _pick_tmp()
WORK = os.environ.get("WORK_DIR", os.path.join(TMP, "errordownloads"))
CK_DIR = os.path.join(TMP, "ck")   # copies of the cookies file, outside every download folder
KEEP_FINISHED_MIN = 60          # finished files stay downloadable this long, then are deleted
YTDLP = [sys.executable, "-m", "yt_dlp"]   # run as a module so a self-updated copy (pip --user) is used
FFMPEG = shutil.which("ffmpeg") or "ffmpeg"
FFPROBE = shutil.which("ffprobe") or "ffprobe"
COMMON = ["--no-playlist", "--no-warnings", "--encoding", "utf-8", "--socket-timeout", "20"]



def _port_in_use(port):
    """True when another copy of this server already answers on the port."""
    try:
        socket.create_connection(("127.0.0.1", port), timeout=2).close()
        return True
    except OSError:
        return False


# Two copies must never share the work folder: a second copy would empty it (below) while the first is using it,
# and every lookup and download running at that moment would then fail. So a second copy stops here, untouched.
if __name__ == "__main__" and _port_in_use(PORT):
    print("Another errordownloads server is already running on port %d. Not starting a second one." % PORT,
          flush=True)
    sys.exit(3)

shutil.rmtree(WORK, ignore_errors=True)
os.makedirs(WORK, exist_ok=True)

with open(os.path.join(ROOT, "index.html"), "rb") as f:
    INDEX = f.read()
# Google Search Console: the owner pastes the code from Google's "HTML tag" check into Render -> Environment
# as GOOGLE_SITE_VERIFICATION, and it is added to the page.
_gsv = os.environ.get("GOOGLE_SITE_VERIFICATION", "").strip()
_gsv = (re.search(r'content="([^"]+)"', _gsv) or re.match(r"(.*)", _gsv)).group(1).strip()
if re.fullmatch(r"[A-Za-z0-9_-]{10,100}", _gsv):
    INDEX = INDEX.replace(b"<head>", b'<head>\n<meta name="google-site-verification" content="' + _gsv.encode() + b'">', 1)
SITE_URL = "https://errordownloads.onrender.com"
# Pages that may use the chat and the suggestion box: the old address and the Cloudflare Worker front door
# (the live site). Spam friction only: scripts can send any Origin.
ALLOWED_ORIGINS = {SITE_URL, "https://errordownloads.uhackederror.workers.dev"}
# Where the suggestion box sends mail. Only the server knows it; it is never sent to visitors.
SUGGEST_EMAIL = os.environ.get("SUGGEST_EMAIL", "uhackederror@gmail.com").strip()
SUGGEST_LOG = {}
SUGGEST_LOCK = threading.Lock()
ROBOTS = ("User-agent: *\nAllow: /\nDisallow: /api/\nDisallow: /admin\nSitemap: %s/sitemap.xml\n" % SITE_URL).encode()
SITEMAP = ('<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
           '<url><loc>%s/</loc><changefreq>weekly</changefreq><priority>1.0</priority></url>'
           '<url><loc>%s/privacy</loc><changefreq>yearly</changefreq><priority>0.3</priority></url>'
           '<url><loc>%s/terms</loc><changefreq>yearly</changefreq><priority>0.3</priority></url></urlset>\n'
           % (SITE_URL, SITE_URL, SITE_URL)).encode()
import gzip  # noqa: E402
import hmac  # noqa: E402
import hashlib  # noqa: E402
import struct  # noqa: E402
import zipfile  # noqa: E402
import zlib  # noqa: E402


# ---------- extra pages: privacy policy and terms of service ----------
def _page(title, body):
    return ("""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>%s — Error Downloads</title>
<meta name="robots" content="index, follow"><meta name="theme-color" content="#0a0a0f">
<link rel="canonical" href="%s%s">
<style>body{margin:0;background:#0a0a0f;color:#e9e9f2;font:16px/1.65 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;padding:40px 18px}
main{max-width:760px;margin:0 auto}h1{color:#fff;text-shadow:2px 0 #ff00c1,-2px 0 #00fff9;font-size:30px;margin:0 0 6px}
h2{color:#00fff9;font-size:19px;margin:28px 0 6px}a{color:#00fff9}p,li{color:#cfcfe0}small{color:#8d8da3}
.back{display:inline-block;margin-bottom:22px;text-decoration:none;border:1px solid #00fff9;padding:6px 14px}</style></head>
<body><main><a class="back" href="/">&larr; Back to errordownloads</a><h1>%s</h1>%s
<p><small>Last updated: 5 December 2026</small></p></main></body></html>"""
            % (title, SITE_URL, "/" + title.lower().split()[0], title, body)).encode("utf-8")


PRIVACY = _page("Privacy Policy", """
<p>errordownloads is a free tool. There are no accounts and no ads, and we don't sell or share your data.</p>
<h2>What the server keeps</h2>
<ul><li><b>Server logs:</b> your IP address, approximate country, language setting, the site that linked you here, browser and device name, the links you look up or download, and the first part of chat
messages, with the time. They help stop abuse and fix problems, and are kept for a short time (a few days at most).</li>
<li><b>Downloaded files:</b> stored on the server only so you can save them, and deleted automatically after about an hour
(sooner when space is low). Long videos are sent straight to you and never stored.</li>
<li><b>Recent link details</b> (title, formats) are remembered for about 25 minutes to make repeat lookups faster.</li></ul>
<h2>What stays on your device</h2>
<p>Your chat history is kept in your browser tab only (session storage) and is gone when you close the tab. Your download
history, if you turn it on, is kept only in your browser on this device. We don't use tracking or advertising cookies.</p>
<h2>Other services the page uses</h2>
<ul><li><b>Google Gemini</b> answers chat messages (and reads files you attach). Your message is sent to Google to get the
reply; see Google's privacy policy.</li>
<li><b>Cloudflare</b> runs the internet speed test and protects the site.</li>
<li><b>Google Fonts</b> provides the fonts, and video sites provide the thumbnails you see.</li>
<li><b>Render</b> hosts the server.</li></ul>
<h2>Your choices</h2>
<p>You can use the downloader without the chat or the speed test. To ask about your data or have log entries removed, open an
issue on the project's GitHub page.</p>
<h2>Children</h2><p>The site isn't aimed at children under 13 and doesn't knowingly collect their data.</p>""")

TERMS = _page("Terms of Service", """
<p>By using errordownloads you agree to these terms. If you don't agree, please don't use the site.</p>
<h2>Respect copyright</h2>
<p>Only download videos you own, that are in the public domain or under a licence that allows it, or that you have the
owner's permission to save. Downloading may also break the rules of the site the video is on. You alone are responsible
for what you download and how you use it.</p>
<h2>Personal, fair use</h2>
<p>The service is free for personal use. Don't overload it, automate it at scale, get around its limits or use it for
anything illegal. We may limit or block access to keep it working for everyone.</p>
<h2>No guarantees</h2>
<p>The service is provided "as is", without warranties of any kind. Sites change often, so some links may not work, and the
service may be slow, paused or changed at any time. We are not liable for any loss or damage from using it.</p>
<h2>AI chat</h2>
<p>AI answers can be wrong. Check important information yourself and don't share private details in the chat.</p>
<h2>Takedown requests</h2>
<p>errordownloads doesn't host videos: it only fetches what you ask for. If you believe it is used to infringe your rights,
open an issue on the project's GitHub page and we'll look into it.</p>
<h2>Changes</h2><p>We may update these terms; the date below shows the latest version.</p>""")


# ---------- install as an app (PWA): manifest, service worker, icons ----------
def _png(size):
    """Draws the app icon (cyan-to-magenta tile with a dark download arrow) as a PNG, no image library needed."""
    small = min(size, 256)   # draw at up to 256 px, then enlarge (keeps start-up quick on the small server)
    segs = [(32, 14, 32, 40), (21, 29, 32, 40), (43, 29, 32, 40), (18, 48, 46, 48)]
    k = 64.0 / small
    rows = []
    for y in range(small):
        row = bytearray()
        for x in range(small):
            px, py = (x + .5) * k, (y + .5) * k
            dark = False
            for x1, y1, x2, y2 in segs:
                dx, dy = x2 - x1, y2 - y1
                t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / float(dx * dx + dy * dy)))
                if (px - x1 - t * dx) ** 2 + (py - y1 - t * dy) ** 2 < 10.0:
                    dark = True
                    break
            if dark:
                row += b"\x0a\x0a\x0f"
            else:
                f = (px + py) / 128.0
                row += bytes((int(255 * f), int(255 * (1 - f)), int(249 - 56 * f)))
        rows.append(bytes(row))
    rep = max(1, size // small)
    out = bytearray()
    for r in rows:
        line = b"\x00" + b"".join(r[i:i + 3] * rep for i in range(0, len(r), 3))   # widen each pixel
        out += line * rep                                                         # and repeat the row
    raw = bytes(out)

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)) +
            chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


ICONS = {}   # drawn on first request


def icon(size):
    if size not in ICONS:
        ICONS[size] = _png(size)
    return ICONS[size]


MANIFEST = json.dumps({
    "name": "Error Downloads — Free Video Downloader", "short_name": "errordownloads",
    "description": "Paste a link, pick the quality, download. Free video downloader and AI chat.",
    "start_url": "/?source=app", "scope": "/", "display": "standalone", "orientation": "portrait-primary",
    "background_color": "#0a0a0f", "theme_color": "#0a0a0f",
    "icons": [{"src": "/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
              {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
              {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"}],
    # lets people share a video link straight from the YouTube/TikTok app's Share menu into this app
    "share_target": {"action": "/", "method": "GET", "params": {"title": "title", "text": "text", "url": "url"}},
}).encode("utf-8")

SW_JS = b"""// errordownloads service worker: lets the site be installed as an app, and shows the last copy of the
// page when the phone is offline. It never stores downloads or API answers.
const C = 'ed-v2';
self.addEventListener('install', e => { self.skipWaiting(); e.waitUntil(caches.open(C).then(c => c.add('/')).catch(() => {})); });
self.addEventListener('activate', e => e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k !== C).map(k => caches.delete(k)))).then(() => self.clients.claim())));
self.addEventListener('fetch', e => {
  const r = e.request;
  if (r.method !== 'GET' || r.mode !== 'navigate') return;
  const home = new URL(r.url).pathname === '/';
  e.respondWith(fetch(r).then(res => {
    if (home && res.ok) { const copy = res.clone(); caches.open(C).then(c => c.put('/', copy)); }
    return res;
  }).catch(() => caches.match('/')));
});
// "Tell me when it's ready": tapping the notification brings the page back (or opens it again)
self.addEventListener('notificationclick', e => {
  e.notification.close();
  e.waitUntil(self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then(ws => {
    const mine = ws.find(w => new URL(w.url).origin === self.location.origin && 'focus' in w);
    return mine ? mine.focus() : self.clients.openWindow('/');
  }));
});
"""

jobs = {}        # download jobs
info_jobs = {}   # link lookups
lock = threading.Lock()


class _Sending:
    """Counts finished files and ZIPs being sent to visitors right now (part of "active" in /health)."""
    n = 0

    def __enter__(self):
        with lock:
            _Sending.n += 1

    def __exit__(self, *exc):
        with lock:
            _Sending.n -= 1


SENDING = _Sending()

# ---------- limits that keep the small free server (512 MB memory) from overloading ----------
# Each yt-dlp run (plus its Deno helper for YouTube) needs a lot of memory: two YouTube lookups at once, or a
# lookup next to a download, crashed the server. So lookups and saved downloads take turns in ONE line.
# Long-video streams reuse the saved lookup (lighter) and have their own single slot.
WORK_SLOTS = int(os.environ.get("WORK_SLOTS", "1"))     # lookups + saved downloads running at the same time
STREAM_SLOTS = int(os.environ.get("STREAM_SLOTS", "1"))  # long-video streams running at the same time
MAX_WAITING = 20          # how many may wait in line before new ones are turned away
lookup_gate = threading.BoundedSemaphore(WORK_SLOTS)
work_gate = lookup_gate   # saved downloads share the same line as lookups
download_gate = threading.BoundedSemaphore(STREAM_SLOTS)   # used by streams
waiting = {"lookup": 0, "download": 0, "convert": 0}
# video conversions (ffmpeg re-encoding): they use every processor core, so they take turns too
convert_gate = threading.BoundedSemaphore(int(os.environ.get("CONVERT_SLOTS", "1")))
PER_IP_ACTIVE = 3         # lookups or downloads one visitor may have going at once
RATE_LIMITS = {           # kind -> (most requests, per this many seconds) for each visitor
    "lookup": (40, 600), "download": (20, 600), "chat": (20, 600), "speedlog": (10, 600),
    "ai": (8, 3600), "visit": (120, 3600),   # AI captions use a small free daily allowance, so fewer per visitor
    "cached": (300, 600),   # lookups answered from the cache: cheap, but not unlimited
    "admin": (10, 3600)}    # wrong /admin keys
MIN_FREE_DISK = 800 * 1024 * 1024   # refuse new saved downloads below this much free disk space
BUSY = "The server is very busy right now. Please try again in a few minutes."
# Saved downloads and streams: biggest file, no live streams (they never end), and longest run time.
MAX_FILESIZE = os.environ.get("MAX_FILESIZE", "4G")
LIMIT_ARGS = ["--max-filesize", MAX_FILESIZE, "--match-filter", "!is_live"]
MAX_JOB_SECONDS = int(os.environ.get("MAX_JOB_SECONDS", str(3 * 3600)))
LIVE_MSG = "Live streams can't be downloaded. Please try again after the live stream has ended."
TOO_BIG_MSG = "This video is too big to download here (the limit is %sB)." % MAX_FILESIZE
SLOW_MSG = "This download took too long (over %d hours) and was stopped." % (MAX_JOB_SECONDS // 3600) \
    if MAX_JOB_SECONDS >= 3600 else "This download took too long and was stopped."
DISK_MSG = "The server ran out of storage space, so this download was stopped. Please try again later."
STOP_MSG = "Stopped."     # the visitor pressed Stop (see cancel_job)


def size_bytes(v):
    """'4G' / '500M' / '123' -> bytes (0 if it can't be read)."""
    m = re.fullmatch(r"\s*([\d.]+)\s*([kKmMgGtT]?)i?[bB]?\s*", v or "")
    if not m:
        return 0
    return int(float(m.group(1)) * 1024 ** " KMGT".index((m.group(2) or " ").upper()))
rate_hits = {}            # (ip, kind) -> recent request times
_rate_pruned = [0.0]      # when old entries were last dropped


def ip_key(ip):
    """The visitor a limit counts against. One IPv6 home or phone gets a whole /64 of addresses, so those count
    as one visitor (as one IPv4 address does)."""
    ip = str(ip or "")
    if ":" in ip:
        try:
            return str(ipaddress.ip_network(ip + "/64", strict=False))
        except ValueError:
            pass
    return ip


def rate_ok(ip, kind):
    """Simple per-visitor limit so one person (or bot) can't use up the free server."""
    most, window = RATE_LIMITS[kind]
    now = time.time()
    key = (ip_key(ip), kind)
    with lock:
        times = [t for t in rate_hits.get(key, []) if now - t < window]
        ok = len(times) < most
        if ok:
            times.append(now)
        rate_hits[key] = times
        if len(rate_hits) > 20000 and now - _rate_pruned[0] > 30:
            # drop only visitors whose limit has run out; never everyone's (that would reset every limit)
            _rate_pruned[0] = now
            for k in [k for k, v in rate_hits.items() if not v or now - v[-1] >= RATE_LIMITS[k[1]][1]]:
                del rate_hits[k]
        if len(rate_hits) > 200000:
            rate_hits.clear()   # last resort, only so memory stays bounded
    return ok


def disk_free():
    try:
        return shutil.disk_usage(WORK).free
    except OSError:
        return 1 << 40


def log(*a):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), *a, flush=True)


# ---------- private visitor log (only the site owner sees it; visitors are never shown any IP) ----------
# Every visit, lookup, download and speed test is written to the Render "Logs" page and kept in memory.
# Optional, set in Render -> Environment by the owner (never stored in the code):
#   ADMIN_KEY            -> private page  /admin?key=<ADMIN_KEY>  listing recent visitors
#   GMAIL_USER, GMAIL_APP_PASSWORD, NOTIFY_TO -> e-mail digest of new visitor activity every 30 minutes
ADMIN_KEY = os.environ.get("ADMIN_KEY", "")
visits = []          # newest last, capped
mail_queue = []
visit_lock = threading.Lock()


def track(ip, kind, detail=""):
    detail = re.sub(r"[\r\n\t]+", " ", str(detail))[:300]
    log("VISITOR", ip, kind, detail)
    row = (time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()), ip, kind, detail)
    with visit_lock:
        visits.append(row)
        del visits[:-2000]
        if os.environ.get("GMAIL_APP_PASSWORD"):
            mail_queue.append(row)
            del mail_queue[:-1000]
        if NTFY_TOPIC:
            queue_alert(ip, kind, detail)


# ---------- phone alerts through ntfy (free app, no account) ----------
# Set in Render -> Environment:  NTFY_TOPIC = your secret channel name (subscribe to it in the ntfy app)
# Optional: NTFY_ALL = 1 to also get alerts for bots (Facebook link previews, uptime pings)
NTFY_TOPIC = re.sub(r"[^A-Za-z0-9_-]", "", os.environ.get("NTFY_TOPIC", ""))[:64]
NTFY_ALL = os.environ.get("NTFY_ALL", "") == "1"
BOT_UA = re.compile(r"bot|crawl|spider|facebookexternalhit|Go-http-client|curl|python|Claude-User|HeadlessChrome|preview", re.I)
bot_ips = {}          # ip -> time we saw it identify as a bot
last_seen = {}        # ip -> last time it did anything
alert_queue = []
alert_ready = threading.Event()   # set as soon as there is something to send


def queue_alert(ip, kind, detail):
    # called with visit_lock held
    now = time.time()
    if kind == "visit" and BOT_UA.search(detail):
        bot_ips[ip] = now
    if not NTFY_ALL and now - bot_ips.get(ip, 0) < 86400:
        return
    new = now - last_seen.get(ip, 0) > 6 * 3600
    last_seen[ip] = now
    if len(last_seen) > 5000:
        for k in sorted(last_seen, key=last_seen.get)[:1000]:
            last_seen.pop(k, None)
    if kind == "visit":
        if not new:
            return                     # a returning visitor reloading the page: no alert
        line = "\U0001F440 New visitor %s - %s" % (ip, re.sub(r"Mozilla/5\.0 |AppleWebKit.*", "", detail)[:130].strip())
    else:
        icon = {"lookup": "\U0001F50E", "download": "\U00002B07", "playlist": "\U0001F4DA", "chat": "\U0001F4AC", "speedtest": "\U000026A1"}.get(kind, "*")
        line = "%s %s %s - %s" % (icon, kind, ip, detail[:120])
    alert_queue.append(line)
    del alert_queue[:-60]
    alert_ready.set()


def _recv_exact(s, n):
    b = b""
    while len(b) < n:
        part = s.recv(n - len(b))
        if not part:
            raise OSError("proxy closed the connection")
        b += part
    return b


def ntfy_post(body, headers, via_warp):
    # Render's free servers share their address with many sites, so ntfy often refuses them ("429 Too Many
    # Requests"). Going through the WARP proxy (SOCKS5 on 127.0.0.1:40000) gives ntfy a different address.
    import http.client
    import ssl
    conn = http.client.HTTPSConnection("ntfy.sh", timeout=20)
    if via_warp:
        s = socket.create_connection(("127.0.0.1", 40000), timeout=20)
        s.sendall(b"\x05\x01\x00")
        if _recv_exact(s, 2) != b"\x05\x00":
            raise OSError("proxy refused")
        s.sendall(b"\x05\x01\x00\x03\x07ntfy.sh" + struct.pack(">H", 443))
        rep = _recv_exact(s, 4)
        if rep[1] != 0:
            raise OSError("proxy could not connect (%d)" % rep[1])
        _recv_exact(s, {1: 4, 4: 16}.get(rep[3], 0) or _recv_exact(s, 1)[0])
        _recv_exact(s, 2)
        conn.sock = ssl.create_default_context().wrap_socket(s, server_hostname="ntfy.sh")
    try:
        conn.request("POST", "/" + NTFY_TOPIC, body=body, headers=headers)
        r = conn.getresponse()
        r.read()
        if r.status >= 300:
            raise OSError("ntfy answered %d" % r.status)
    finally:
        conn.close()


def phone_alerts():
    while True:
        alert_ready.wait()             # sleep until something happens, then send almost at once
        time.sleep(1.5)                # a short pause so events that come together arrive as one notification
        alert_ready.clear()
        if not NTFY_TOPIC:
            continue
        with visit_lock:
            lines, alert_queue[:] = list(alert_queue), []
        if not lines:
            continue
        title = "errordownloads: " + (lines[0].split(" ")[1] + " " + lines[0].split(" ")[2] if len(lines) == 1 else "%d new events" % len(lines))
        body = "\n".join(lines)[:3800].encode("utf-8")
        headers = {"Title": title.encode("ascii", "ignore").decode(), "Tags": "globe_with_meridians", "Click": SITE_URL + "/",
                   "Priority": "high"}     # pops up on the screen straight away
        errors = []
        for via_warp in ([True, False] if warp_up() else [False]):
            try:
                ntfy_post(body, headers, via_warp)
                break
            except Exception as e:
                errors.append(("WARP: " if via_warp else "direct: ") + str(e))
        else:
            log("phone alert failed, will retry:", "; ".join(errors))
            with visit_lock:
                alert_queue[:0] = lines          # keep them for the next try
                del alert_queue[:-60]
                alert_ready.set()
            time.sleep(30)


def mail_digest():
    import smtplib
    from email.message import EmailMessage
    while True:
        time.sleep(1800)
        user, pw = os.environ.get("GMAIL_USER", ""), os.environ.get("GMAIL_APP_PASSWORD", "").replace(" ", "")
        to = os.environ.get("NOTIFY_TO", "") or user
        if not (user and pw):
            continue
        with visit_lock:
            rows, mail_queue[:] = list(mail_queue), []
        if not rows:
            continue
        try:
            msg = EmailMessage()
            msg["Subject"] = "errordownloads: %d new visitor events" % len(rows)
            msg["From"], msg["To"] = user, to
            msg.set_content("\n".join("  ".join(r) for r in rows))
            with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as s:
                s.login(user, pw)
                s.send_message(msg)
            log("visitor e-mail sent:", len(rows), "events")
        except Exception as e:
            log("visitor e-mail failed:", e)
            with visit_lock:
                mail_queue[:0] = rows


def admin_page():
    import html
    with visit_lock:
        rows = list(reversed(visits))
    ips = len({r[1] for r in rows})
    trs = "".join("<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % tuple(html.escape(c) for c in r) for r in rows)
    return ("""<!DOCTYPE html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex"><title>errordownloads - visitors</title><style>
body{font:14px system-ui,sans-serif;background:#0b0d18;color:#e8ebf6;margin:20px}h1{font-size:20px}
table{border-collapse:collapse;width:100%%}td,th{padding:6px 8px;border-bottom:1px solid #2a2f45;text-align:left;vertical-align:top}
th{color:#9aa3c7;font-weight:600}td:nth-child(4){word-break:break-all;color:#b9c0dd}</style></head><body>
<h1>Visitors (since last restart)</h1><p>%d events from %d different IPs. Newest first.</p>
<table><tr><th>Time</th><th>IP</th><th>What</th><th>Details</th></tr>%s</table></body></html>""" % (len(rows), ips, trs)).encode("utf-8")


# ---------- helpers ----------
NICE = ["nice", "-n", "12"] if shutil.which("nice") and not IS_WIN else []
# Windows has no "nice": the same low priority is asked for when the program starts.
LOW = {"creationflags": subprocess.BELOW_NORMAL_PRIORITY_CLASS} if IS_WIN else {}


def run_tool(cmd, out_path, err_path):
    # Downloads and conversions run at low priority, so the website itself always stays quick to answer
    # (otherwise a big video can keep the small free server so busy that progress checks fail).
    cmd = NICE + list(cmd)
    with open(out_path, "wb") as out, open(err_path, "wb") as err:
        return subprocess.Popen(cmd, stdout=out, stderr=err, stdin=subprocess.DEVNULL, start_new_session=True, **LOW)


YT_RE = re.compile(r"^https?://([a-z0-9-]+\.)*(youtube\.com|youtu\.be|youtube-nocookie\.com)/", re.I)
# Errors that mean "YouTube blocked this server for this request" - worth retrying another way.
YT_BLOCK_RE = re.compile(r"Sign in to confirm|not a bot|HTTP Error 403|HTTP Error 429|PO Token|po_token|"
                         r"content isn't available|Precondition check failed|Unable to download API page", re.I)
# YouTube "player clients" to try one after another when the default one is blocked.
YT_FALLBACK_CLIENTS = ["tv_simply", "web_safari", "mweb", "android_vr", "tv", "web_embedded"]
WARP = "socks5://127.0.0.1:40000"     # Cloudflare WARP proxy started by start.sh
# vimeo.com/123456 or vimeo.com/123456/abcdef1234 (unlisted link with its hash)
VIMEO_RE = re.compile(r"^https?://(?:www\.)?vimeo\.com/(\d+)(?:/([0-9a-f]{6,}))?/?(?:[?#].*)?$", re.I)
VIMEO_PLAYER = "vimeo-player"         # marker in an attempt: use the player.vimeo.com link instead


_warp_seen = [0.0, False]   # Windows only: time of the last check and its answer


def warp_up():
    # On Windows a closed local port is not refused at once (it waits the whole timeout), which would slow
    # every /health and lookup on a PC without WARP. There: a short timeout and the answer kept for 30 s.
    if IS_WIN and time.time() - _warp_seen[0] < 30:
        return _warp_seen[1]
    try:
        socket.create_connection(("127.0.0.1", 40000), timeout=0.3 if IS_WIN else 1).close()
        up = True
    except OSError:
        up = False
    _warp_seen[:] = [time.time(), up]
    return up


# Login cookies of a spare account (YouTube / Instagram), added in Render as a Secret File named cookies.txt.
COOKIES_SRC = os.environ.get("COOKIES_FILE", "/etc/secrets/cookies.txt")


def cookies_on():
    try:
        return os.path.getsize(COOKIES_SRC) > 50
    except OSError:
        return False


class RetryRun:
    """Runs a yt-dlp command. For YouTube links, if YouTube blocks the request, it retries automatically
    with other YouTube player clients, so the visitor usually never sees the block."""

    def __init__(self, cmd, out_path, err_path, url, fast=None):
        self.cmd, self.out, self.err = cmd, out_path, err_path
        self.returncode, self.cur, self.killed, self.used = None, None, False, None
        self.is_yt, self.t0, self.url = False, time.time(), url or ""
        # kept outside every download folder so it can never be served to a visitor
        self.cookie_copy = os.path.join(CK_DIR, uuid.uuid4().hex + ".txt")   # folder made only when cookies are used
        ck, warp = cookies_on(), warp_up()
        # each attempt: (proxy, player client, use cookies, saved info file or None)
        vm = VIMEO_RE.match(url or "")
        if vm:
            # Vimeo: yt-dlp now reads normal vimeo.com links through an API that needs a logged-in account,
            # but the embed player page (player.vimeo.com) still works without one. Try it first.
            self.vimeo_player = "https://player.vimeo.com/video/" + vm.group(1) + ("?h=" + vm.group(2) if vm.group(2) else "")
            self.attempts = [(None, VIMEO_PLAYER, False, None), (None, None, ck, None)]
        elif not YT_RE.match(url or ""):
            self.attempts = [(None, None, ck, None)]
        else:
            # YouTube: signed-in cookies first (most reliable), then Cloudflare WARP, then direct.
            self.attempts = []
            if ck:
                self.attempts += [(None, None, True, None), (None, "web_safari", True, None)]
                self.attempts += [(WARP, None, True, None)] if warp else []
            if warp:
                self.attempts += [(WARP, None, False, None)] + [(WARP, c, False, None) for c in YT_FALLBACK_CLIENTS[:2]]
            self.attempts += [(None, None, False, None)] + [(None, c, False, None) for c in YT_FALLBACK_CLIENTS[:2]]
            self.is_yt = True
        if fast:
            # Fast path: reuse what the lookup already found (skips asking the site again), using the
            # same connection the lookup used. If anything goes wrong, fall back to the normal attempts.
            info_path, (proxy, client, use_ck, _) = fast
            self.attempts.insert(0, (proxy, client, use_ck, info_path))
        self.cur = self._start(self.attempts[0])
        threading.Thread(target=self._watch, daemon=True).start()

    def _start(self, attempt):
        self.used = attempt
        proxy, client, use_cookies, info_path = attempt
        cmd = list(self.cmd)
        if info_path:
            cmd = cmd[:cmd.index("--")] + ["--load-info-json", info_path, "--"]
        elif client == VIMEO_PLAYER:
            cmd[-1] = self.vimeo_player          # the link is always the last item, after "--"
        if client == VIMEO_PLAYER:
            client = None
        # "direct" attempts go out through the egress filter (blocks the home network); WARP stays as it is
        extra = ["--proxy", proxy or egress_proxy()]
        extra += (["--extractor-args", "youtube:player_client=" + client] if client else [])
        if use_cookies:
            try:   # private copy per run: yt-dlp rewrites the file and the secret file is read-only
                os.makedirs(CK_DIR, mode=0o700, exist_ok=True)
                shutil.copyfile(COOKIES_SRC, self.cookie_copy)
                extra += ["--cookies", self.cookie_copy]
            except OSError as e:
                log("cookies: could not copy", e)
        if extra:
            i = cmd.index("--")
            cmd[i:i] = extra
        return run_tool(cmd, self.out, self.err)

    def _watch(self):
        i = 0
        while True:
            rc = self.cur.wait()
            a = self.attempts[i]
            err = read_text(self.err)
            # a DRM-locked Vimeo video can't be saved any other way either, so keep that clear error
            retry = a[3] or (a[1] == VIMEO_PLAYER and "DRM protected" not in err) or YT_BLOCK_RE.search(err)
            if rc == 0 or self.killed or i + 1 >= len(self.attempts) or not retry:
                try:
                    os.remove(self.cookie_copy)
                except OSError:
                    pass
                if rc != 0 and not self.killed:
                    note_ytdlp_error(err, self.url)
                if self.is_yt:   # YouTube: how long it took and which way worked (to keep it fast)
                    log("YouTube %s in %.1fs via %s %s%s" % ("ok" if rc == 0 else "failed", time.time() - self.t0,
                        "WARP" if a[0] else "direct", a[1] or "default client", " + cookies" if a[2] else ""))
                self.returncode = rc
                return
            i += 1
            log("YouTube blocked the request, retrying with", "WARP" if self.attempts[i][0] else "direct",
                self.attempts[i][1] or "default client", "+ cookies" if self.attempts[i][2] else "")
            time.sleep(0.5)
            if self.killed:
                self.returncode = rc
                return
            self.cur = self._start(self.attempts[i])

    def poll(self):
        return self.returncode

    def kill_all(self):
        self.killed = True
        kill_tree(self.cur)


class Queued:
    """Waits in line for a free slot, then starts the real job (a RetryRun). Looks like a process to the
    rest of the code: poll() is None until the job has finished, then returncode is set."""

    def __init__(self, kind, gate, start, err_path, wait):
        self.kind, self.gate, self.start, self.err_path, self.wait = kind, gate, start, err_path, wait
        self.real, self.killed, self.returncode = None, False, None
        with lock:
            waiting[kind] += 1
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        # wait for a turn in short steps, so a job stopped while waiting leaves the line within a second
        end, got = time.time() + self.wait, False
        while not got and not self.killed and time.time() < end:
            got = self.gate.acquire(timeout=min(1.0, max(0.01, end - time.time())))
        with lock:
            waiting[self.kind] -= 1
        if not got or self.killed:
            if got:
                self.gate.release()
            elif not self.killed:
                try:
                    with open(self.err_path, "a", encoding="utf-8") as f:
                        f.write("\nERROR: " + BUSY + "\n")
                except OSError:
                    pass
            self.returncode = 1
            return
        try:
            self.real = self.start()
            while self.real.poll() is None:
                if self.killed:   # cancelled while it was starting
                    kill_tree(self.real)
                time.sleep(0.5)
            self.returncode = self.real.poll()
        except Exception:
            log("queued job failed:", traceback.format_exc())
            self.returncode = 1
        finally:
            self.gate.release()

    @property
    def queued(self):
        return self.real is None and self.returncode is None

    @property
    def used(self):
        return self.real.used if self.real is not None else None

    def poll(self):
        return self.returncode

    def kill_all(self):
        self.killed = True
        if self.real is not None:
            kill_tree(self.real)


def kill_tree(proc):
    if isinstance(proc, (RetryRun, Queued, ThreadJob)):
        return proc.kill_all()
    if proc and proc.poll() is None:
        try:
            if IS_WIN:   # Windows: stop the program and everything it started (e.g. yt-dlp's ffmpeg)
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, timeout=30)
                if proc.poll() is None:
                    proc.kill()
                return
            os.killpg(proc.pid, 9)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


def read_text(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def limit_error(text):
    """A clear message when yt-dlp skipped the video because of LIMIT_ARGS (it exits OK without a file)."""
    if re.search(r"does not pass filter \(!is_live\)", text):
        return LIVE_MSG
    if re.search(r"max-filesize", text, re.I):
        return TOO_BIG_MSG
    return None


# What went wrong, in plain words. yt-dlp's own messages are written for programmers (they mention command
# options, cookies files and bug reports), so each known cause gets one clear sentence and a short "kind" the page
# uses to add a hint. Checked in order, the most specific first; the first rule that matches wins.
ERROR_RULES = [(re.compile(p, re.I), kind, msg) for p, kind, msg in [
    (r"Requested format is not available", "format",
     "This format isn't available for this video. Try MP4 or MKV, or a different resolution."),
    (r"DRM protected", "drm",
     "This video is copy-protected (DRM) by the site, so it can't be downloaded. Other videos will still work."),
    (re.escape(BUSY), "busy", BUSY),
    (r"confirm your age|age[- ]restricted|inappropriate for some users|age verification", "age",
     "This video is age-restricted: the site only shows it to a signed-in account. errordownloads never asks for "
     "your login, so it can't be saved here."),
    (r"Sign in to confirm|not a bot|page needs to be reloaded|helps protect our community|"
     r"\[youtube[^\]]*\].*HTTP Error (403|429)", "blocked",
     "YouTube is busy blocking our server for this video right now. Please try again in a minute or two."),
    (r"Private video|This video is private|video is private|account is private|This post is private", "private",
     "This video is private, so only the people its owner chose can see it. It can't be downloaded here."),
    (r"members[- ]only|Join this channel|channel's members|available to members", "members",
     "This video is only for the channel's paying members, so it can't be downloaded here."),
    (r"Premieres in|Premiere will begin|live event will begin|will begin in|stream has not started|"
     r"is upcoming|not started yet", "not_started",
     "This premiere or live stream hasn't started yet, so there is nothing to download. Try again later."),
    (r"available in your country|geo.?restrict|blocked it in your country|not available in your (region|location)|"
     r"from your location", "region",
     "The site blocks this video in the country our server is in, so it can't be downloaded here."),
    (r"empty media response|login required|requires? (a )?login|log ?in to|logged[- ]in|requires authentication|"
     r"authentication is required|rate-limit reached or login|--cookies|--username|--netrc", "needs_login",
     "The site only shows this post to signed-in visitors, or it is private. Only public posts can be downloaded here."),
    (r"unable to obtain file audio codec|no audio stream|does not contain any (audio )?stream|"
     r"Output file #0 does not contain", "no_audio",
     "This video has no sound, so there is no audio to save. Choose Video instead."),
    (r"No video could be found in this (tweet|post)|no video in this post|No media found|No video formats found|"
     r"There is no video|is not a video|This post does not contain", "no_video",
     "There's no video in this post. If it has photos, you can save them instead."),
    (r"HTTP Error 410|signature (has )?expired|URL signature|(link|url|token) (has )?expired|has expired", "expired",
     "This link has expired. Go back to the video and copy a fresh link."),
    (r"Video unavailable|This video is unavailable|has been removed|been deleted|HTTP Error 404|does not exist|"
     r"no longer available", "gone",
     "This video isn't available any more. It may have been removed, or the link is wrong."),
    (r"Unsupported URL", "not_video_page",
     "This link is a web page, not a video. Open the video itself and copy its link."),
    (r"HTTP Error (403|429|5\d\d)|Too Many Requests|Forbidden", "refused",
     "The site refused our request or is busy right now. Please try again in a few minutes."),
    (r"timed out|Read timed out|Connection (reset|refused|aborted)|Temporary failure in name resolution|"
     r"Name or service not known|getaddrinfo|CERTIFICATE_VERIFY_FAILED|\bSSL|Network is unreachable|"
     r"Remote end closed|IncompleteRead|Unable to download (webpage|API page|JSON)", "network",
     "The site took too long or couldn't be reached safely. Please try again."),
]]
ERROR_GENERIC = "Couldn't download from this link. Please check the link and try again."


def _clean_error(line):
    """Last resort for a cause we don't know: the site's own words, without command options, links,
    bug-report advice or Python internals, and short."""
    line = re.sub(r"^ERROR:\s*", "", line.strip())
    line = re.sub(r"^\[[^\]]+\]\s*([\w-]+:\s+)?", "", line)            # "[Instagram] C0abc: "
    line = re.sub(r"\s*\((caused by|<).*$", "", line, flags=re.S)       # "(caused by SSLError(...))"
    line = re.sub(r"\b\w+(Error|Exception)\(.*$", "", line)            # Python exception reprs
    keep = []
    for s in re.split(r"(?<=[.!?;])\s+", line):
        if re.search(r"cookies|--[a-z]|report this issue|bug report|yt-dlp|github|https?:|issue tracker|"
                     r"Confirm you are|\bFAQ\b", s, re.I):
            continue
        keep.append(s)
    line = re.sub(r"https?://\S+|www\.\S+", "", " ".join(keep))
    line = re.sub(r"\s{2,}", " ", line).strip(" :;,-")
    if len(line) < 8:
        return ERROR_GENERIC
    return line[:197].rstrip() + "..." if len(line) > 200 else line


def error_info(text):
    """(message for the visitor, kind) for yt-dlp's error output."""
    lines = [l for l in (text or "").splitlines() if l.strip()]
    errs = [l for l in lines if l.startswith("ERROR")]
    line = errs[-1] if errs else (lines[-1] if lines else "")
    if not line:
        return ERROR_GENERIC, "other"
    for rx, kind, msg in ERROR_RULES:
        if rx.search(line):
            return msg, kind
    for rx, kind, msg in ERROR_RULES:      # the cause is sometimes in an earlier error line
        if any(rx.search(l) for l in errs[:-1]):
            return msg, kind
    return _clean_error(line), "other"


def last_error(text):
    return error_info(text)[0]


CGNAT = ipaddress.ip_network("100.64.0.0/10")
SITE_LOCAL = ipaddress.ip_network("fec0::/10")   # old IPv6 "site-local" range, still private in practice
# Shared secret between our Cloudflare Worker front door and this server (set in the environment by the owner).
# Only a request carrying it in X-ED-Key is treated as coming from the Worker.
WORKER_KEY = os.environ.get("WORKER_KEY", "")


def is_private(addr):
    ip = ipaddress.ip_address(addr)
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    return (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved
            or ip.is_unspecified or (ip.version == 4 and ip in CGNAT) or (ip.version == 6 and ip in SITE_LOCAL))


# The home network's own public addresses: the phone's IPv6 range and the home's public IPv4 address.
# They pass is_private(), but from inside the LAN they reach the router and other home devices.
_home_nets = []


def blocked_home(addr):
    ip = ipaddress.ip_address(addr)
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    return any(ip.version == n.version and ip in n for n in _home_nets)


def learn_home_nets():
    """Find the home's public addresses (at start and every 10 minutes)."""
    nets = []
    try:
        # connect() on UDP only picks the route: no packet is sent
        with socket.socket(socket.AF_INET6, socket.SOCK_DGRAM) as u:
            u.connect(("2606:4700:4700::1111", 53))
            a = ipaddress.ip_address(u.getsockname()[0].split("%")[0])
            if a.is_global:
                nets.append(ipaddress.ip_network("%s/56" % a, strict=False))   # /56 also covers the home's other subnets
    except (OSError, ValueError):
        pass
    fixed = [v.strip() for v in os.environ.get("HOME_PUBLIC_IP", "").split(",") if v.strip()]
    if not fixed:
        # ask Cloudflare which address we come from (directly, not through any proxy)
        import urllib.request
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open("https://1.1.1.1/cdn-cgi/trace", timeout=10) as r:
                m = re.search(r"^ip=(\S+)$", r.read(4096).decode("latin-1"), re.M)
            if m:
                fixed = [m.group(1)]
        except (OSError, ValueError):
            pass
    for v in fixed:
        try:
            n = ipaddress.ip_network(v, strict=False)
            if n.version == 6 and n.prefixlen > 56:
                n = n.supernet(new_prefix=56)
            nets.append(n)
        except ValueError:
            log("HOME_PUBLIC_IP: not an address:", v[:60])
    old = list(_home_nets)
    if nets or not old:
        _home_nets[:] = nets       # keep the last good list if this check found nothing
    if [str(n) for n in nets] != [str(n) for n in old] and nets:
        log("egress filter: home addresses blocked:", ", ".join(map(str, nets)))


def home_nets_loop():
    while True:
        time.sleep(600)
        learn_home_nets()


def valid_url(u):
    """Only public http(s) links: blocks localhost, private networks and odd schemes."""
    if not u or len(u) > 2000:
        return False
    try:
        p = urllib.parse.urlsplit(u)
    except ValueError:
        return False
    if p.scheme not in ("http", "https") or p.username or p.password or not p.hostname:
        return False
    host = p.hostname.lower().strip("[]")
    if host == "localhost" or re.search(r"\.(localhost|local|internal|lan|home|corp)$", host):
        return False
    try:
        ipaddress.ip_address(host)
        addrs = [host]
    except ValueError:
        if "." not in host:
            return False
        try:
            addrs = list({ai[4][0] for ai in socket.getaddrinfo(host, None)})
        except OSError:
            return False
    try:
        return not any(is_private(a.split("%")[0]) or blocked_home(a.split("%")[0]) for a in addrs)
    except ValueError:
        return False


# ---------- egress filter: every yt-dlp run goes out through this small local proxy ----------
# The server runs on a phone on the owner's home network. A link (or a redirect, or a DNS answer that changes
# between check and use) could point yt-dlp at the router or other home devices. This proxy looks up the
# address itself, refuses private/local ones, then connects to exactly the address it checked.
import socketserver  # noqa: E402
import selectors  # noqa: E402

EGRESS_IDLE = 300          # drop a proxied connection after this many seconds with no data either way
EGRESS_MAX_CONN = 200      # most proxied connections at once
_egress = {"url": None}
_egress_lock = threading.Lock()
_egress_slots = threading.BoundedSemaphore(EGRESS_MAX_CONN)


def egress_connect(host, port):
    """Resolve host, refuse if ANY address is private, then connect to a checked address. None if refused."""
    host = (host or "").strip().strip("[]")
    if not host or not 0 < port < 65536:
        return None
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        return None
    if not infos:
        return None
    try:
        if any(is_private(i[4][0].split("%")[0]) or blocked_home(i[4][0].split("%")[0]) for i in infos):
            return None
    except ValueError:
        return None
    for fam, typ, proto, _, addr in infos:
        s = socket.socket(fam, typ, proto)
        s.settimeout(15)
        try:
            s.connect(addr)   # the exact address we checked: no second lookup
            return s
        except OSError:
            s.close()
    return False   # allowed, but nothing answered


class EgressHandler(socketserver.BaseRequestHandler):
    def handle(self):
        if not _egress_slots.acquire(blocking=False):
            return
        c, up = self.request, None
        try:
            c.settimeout(30)
            head = b""
            while b"\r\n\r\n" not in head:
                d = c.recv(8192)
                if not d:
                    return
                head += d
                if len(head) > 65536:
                    return
            head, rest = head.split(b"\r\n\r\n", 1)
            lines = head.split(b"\r\n")
            parts = lines[0].decode("latin-1").split()
            if len(parts) != 3:
                return c.sendall(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            method, target, ver = parts
            if method.upper() == "CONNECT":
                p = urllib.parse.urlsplit("//" + target)
                try:
                    host, port = p.hostname, p.port or 443
                except ValueError:
                    host, port = None, 0
                up = egress_connect(host, port)
                if up:
                    c.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
            else:
                p = urllib.parse.urlsplit(target)
                try:
                    host, port = p.hostname, p.port or 80
                except ValueError:
                    host, port = None, 0
                if p.scheme.lower() != "http":
                    host = None
                # one request per connection: the body is read by Content-Length (chunked bodies are refused)
                low = [l.lower() for l in lines[1:]]
                if any(l.startswith(b"transfer-encoding:") for l in low):
                    return c.sendall(b"HTTP/1.1 411 Length Required\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                try:
                    body_len = max([int(l.split(b":", 1)[1]) for l in low if l.startswith(b"content-length:")] or [0])
                except ValueError:
                    return c.sendall(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                up = egress_connect(host, port)
                if up:
                    # forward with a normal path, drop proxy headers
                    path = (p.path or "/") + ("?" + p.query if p.query else "")
                    keep = [l for l in lines[1:] if not l.lower().startswith((b"proxy-", b"connection:", b"keep-alive:"))]
                    up.sendall(("%s %s %s\r\n" % (method, path, ver)).encode("latin-1")
                               + b"".join(l + b"\r\n" for l in keep) + b"Connection: close\r\n\r\n")
                    rest, left = rest[:body_len], body_len - len(rest[:body_len])
                    if rest:
                        up.sendall(rest)
                    while left > 0:
                        d = c.recv(min(left, 65536))
                        if not d:
                            return
                        up.sendall(d)
                        left -= len(d)
                    return self.answer(up, c)   # after this the client must open a new connection
            if up is None:
                log("egress blocked:", method, target[:200])
                return c.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            if up is False:
                return c.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            if rest:
                up.sendall(rest)
            self.pipe(c, up)
        except (OSError, ValueError):
            pass
        finally:
            if up:
                try:
                    up.close()
                except OSError:
                    pass
            _egress_slots.release()

    @staticmethod
    def answer(up, c):
        # plain http: send the upstream reply back (marked Connection: close), then close
        up.settimeout(EGRESS_IDLE)
        c.settimeout(60)
        head = b""
        while b"\r\n\r\n" not in head and len(head) <= 65536:
            d = up.recv(65536)
            if not d:
                break
            head += d
        if b"\r\n\r\n" in head:
            h, body = head.split(b"\r\n\r\n", 1)
            hl = h.split(b"\r\n")
            hl = [hl[0]] + [l for l in hl[1:] if not l.lower().startswith((b"connection:", b"keep-alive:", b"proxy-connection:"))]
            head = b"\r\n".join(hl) + b"\r\nConnection: close\r\n\r\n" + body
        if head:
            c.sendall(head)
        # until either side closes; anything more the client sends is dropped, never forwarded
        sel = selectors.DefaultSelector()
        try:
            sel.register(up, selectors.EVENT_READ)
            sel.register(c, selectors.EVENT_READ)
            while True:
                ready = sel.select(EGRESS_IDLE)
                if not ready:
                    return
                for key, _ in ready:
                    d = key.fileobj.recv(65536)
                    if not d:
                        return
                    if key.fileobj is up:
                        c.sendall(d)
        finally:
            sel.close()

    @staticmethod
    def pipe(a, b):
        # copy bytes both ways until one side closes or nothing moves for EGRESS_IDLE seconds
        # (selectors, not select.select, which fails once file numbers pass 1023)
        a.settimeout(60)
        b.settimeout(60)
        other = {a: b, b: a}
        sel = selectors.DefaultSelector()
        try:
            sel.register(a, selectors.EVENT_READ)
            sel.register(b, selectors.EVENT_READ)
            while True:
                ready = sel.select(EGRESS_IDLE)
                if not ready:
                    return
                for key, _ in ready:
                    d = key.fileobj.recv(65536)
                    if not d:
                        return
                    other[key.fileobj].sendall(d)
        finally:
            sel.close()


class EgressServer(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True


def egress_proxy():
    """The local filter proxy's address for yt-dlp (--proxy). Started at boot, or on first use."""
    with _egress_lock:
        if not _egress["url"]:
            learn_home_nets()
            threading.Thread(target=home_nets_loop, daemon=True).start()
            srv = EgressServer(("127.0.0.1", 0), EgressHandler)
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            _egress["url"] = "http://127.0.0.1:%d" % srv.server_address[1]
            log("egress filter proxy on", _egress["url"])
        return _egress["url"]


# ---------- download options (same meaning as in server.ps1) ----------
CODEC_FILTERS = {
    "h264": "[vcodec^=avc1]",
    "h265": "[vcodec~='^(hev1|hvc1|h265|hevc)']",
    "vp9": "[vcodec~='^vp0?9']",
    "av1": "[vcodec^=av01]",
}


# Only formats fetched over http(s). ffmpeg would open rtsp/rtmp/mms/ftp links itself, outside the egress
# filter (it uses the proxy for http only), so a page could point it at a camera or router on the home network.
# Also never a "format" that is really a playlist or manifest file saved as it is (.m3u, .mpd...): ffmpeg would
# follow the paths inside it and copy the phone's own files into the result. Real HLS/DASH formats report mp4/m4a/webm.
NET_OK = "[protocol!~='^(rtsp|rtmp|mms|ftp)'][ext!~='^(m3u8?|mpd|f4m|ism|smil|xml|json|txt|svg|html?)$']"

# ffmpeg follows links inside some container types (HLS and DASH playlists, concat lists) and would open the
# phone's own files from them, even when the file is named .mp4. Every downloaded file is opened only as one of
# these plain sound, video or picture types (none of them read other files).
MEDIA_DEMUXERS = ("mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,mp3,aac,ac3,eac3,dts,truehd,mlp,ogg,flac,wav,w64,aiff,caf,"
                  "amr,ape,wv,tta,mpegts,mpegtsraw,mpeg,mpegvideo,m4v,h264,hevc,ivf,flv,live_flv,avi,asf,rm,nut,mxf,dv,"
                  "gif,image2,image2pipe,jpeg_pipe,png_pipe,webp_pipe,gif_pipe,bmp_pipe,mjpeg")
FF_IN = ["-format_whitelist", MEDIA_DEMUXERS]   # goes right before "-i <downloaded file>"
# The same for yt-dlp's own ffmpeg steps. Caption files and the metadata text (2nd input of EmbedSubtitle and
# Metadata) are left alone; SponsorBlock cuts (ModifyChapters) read the video through a concat list.
PP_GUARD = []
for _pp in ("Merger", "VideoRemuxer", "VideoConvertor", "ExtractAudio", "EmbedThumbnail", "FixupM3u8", "FixupM4a",
            "FixupStretched", "FixupTimestamp", "FixupDuration", "FixupDuplicateMoov"):
    PP_GUARD += ["--ppa", _pp + "+ffmpeg_i:-format_whitelist " + MEDIA_DEMUXERS]
for _pp in ("EmbedSubtitle", "Metadata"):
    PP_GUARD += ["--ppa", _pp + "+ffmpeg_i1:-format_whitelist " + MEDIA_DEMUXERS]
PP_GUARD += ["--ppa", "ModifyChapters+ffmpeg_i:-format_whitelist concat," + MEDIA_DEMUXERS]


def net_ok(sel):
    """Add NET_OK to every choice in a '/'-separated format selector."""
    return "/".join(c.replace("+", NET_OK + "+") + NET_OK for c in sel.split("/"))


AUDIO_FMTS = ("mp3", "m4a", "orig", "opus")
# A language code: "en", "pt-BR", "zh-Hans", "en-orig". Used for sound and caption languages.
LANG_RE = r"[a-zA-Z]{2,3}(-[a-zA-Z0-9]{2,8})?"


def with_lang(choice, lang):
    """'bv*+ba' -> 'bv*+ba[language^=hi]' (the sound track in that language)."""
    return choice + "[language^=%s]" % lang if lang else choice


def quality_args(o):
    has_aq = bool(re.fullmatch(r"\d{2,3}", o["aq"]))
    lang = o.get("alang") if re.fullmatch(LANG_RE, o.get("alang") or "") else ""
    if o["q"] == "audio" or o["fmt"] in AUDIO_FMTS:
        def sel(*choices):   # the chosen sound language first, then the usual choices
            return net_ok("/".join(([with_lang(choices[0], lang)] if lang else []) + list(choices)))
        if o["fmt"] == "orig":
            # the sound exactly as the site has it (M4A or Opus): no re-encoding, fastest and no quality loss
            return ["-f", sel("ba", "b"), "-x", "--audio-format", "best"]
        if o["fmt"] == "opus":
            # Opus sources (most YouTube sound) are copied as they are; others are converted
            return ["-f", sel("ba[acodec^=opus]", "ba", "b"), "-x", "--audio-format", "opus"] + \
                (["--audio-quality", o["aq"] + "K"] if has_aq else [])
        if o["fmt"] == "m4a":
            if has_aq:
                return ["-f", sel("ba[acodec^=opus]", "ba", "b"), "-x", "--audio-format", "m4a", "--audio-quality", o["aq"] + "K"]
            return ["-f", sel("ba[ext=m4a]", "ba", "b"), "-x", "--audio-format", "m4a", "--audio-quality", "0"]
        return ["-f", sel("ba", "b"), "-x", "--audio-format", "mp3", "--audio-quality", (o["aq"] + "K") if has_aq else "0"]

    sort = []
    if re.fullmatch(r"\d{3,4}", o["q"]):
        sort.append("res:" + o["q"])
    if o["conv"] and o.get("easy"):
        # The Convert box: a version that already fits the file type first (then nothing is re-encoded, see
        # convert_status), at most 1080p when there is a choice.
        if o["fmt"] == "webm":
            f = "bv*[ext=webm]+ba[ext=webm]/b[ext=webm]/bv*+ba/b"
        else:   # sites name H.264 / AAC differently (TikTok: h264, aac); some name nothing (then convert_status looks)
            v, a = "[vcodec~='^(avc1|h264)']", "[acodec~='^(mp4a|aac)']"
            f = "/".join(["bv*" + v + "+ba" + a, "b" + v, "b[ext=mp4][vcodec~=?'^(avc1|h264)']", "bv*+ba" + a, "bv*+ba", "b"])
        return ["-f", net_ok(f), "--merge-output-format", "mkv", "-S", "res:1080,hdr:sdr"]
    if o["conv"]:
        sort.append("hdr:sdr")
        if has_aq:
            sort.append("abr:" + o["aq"])
        f = "bv*/b" if o["mute"] else "bv*+ba[acodec^=mp4a]/bv*+ba/b" if o.get("tv") else "bv*+ba/b"
        if lang and not o["mute"]:   # TV / USB: the sound is copied as it is, so the language must be AAC too
            f = with_lang("bv*+ba" + ("[acodec^=mp4a]" if o.get("tv") else ""), lang) + "/" + f
        return ["-f", net_ok(f), "--merge-output-format", "mkv", "-S", ",".join(sort)]
    if re.fullmatch(r"\d{1,3}", o["fps"]):
        sort.append("fps:" + o["fps"])
    if o["hdr"] == "sdr":
        sort.append("hdr:sdr")
    if has_aq:
        sort.append("abr:" + o["aq"])

    vf = af = ""
    if o["fmt"] == "webm":
        vf += "[ext=webm]"
        af = "[ext=webm]"
    vf += CODEC_FILTERS.get(o["vc"], "")
    if o.get("tv"):                     # TV / USB: at most 1080p, and AAC sound (never Opus)
        vf += "[height<=1080]"
        af = "[acodec^=mp4a]"
    with_audio = "" if o["mute"] else "+ba" + af
    choices = []
    if lang and not o["mute"]:      # the chosen sound language first, the usual choices after it
        if o["hdr"] == "hdr":
            choices.append(with_lang("bv*" + vf + "[dynamic_range!=SDR]" + with_audio, lang))
        choices.append(with_lang("bv*" + vf + with_audio, lang))
    if o["hdr"] == "hdr":
        choices.append("bv*" + vf + "[dynamic_range!=SDR]" + with_audio)
    choices.append("bv*" + vf + with_audio)
    if not o["mute"]:
        choices.append("b" + vf)
        if o["fmt"] != "webm" and o["vc"] not in CODEC_FILTERS:
            choices.append("b")
    a = ["-f", net_ok("/".join(choices))]
    if o["fmt"] == "webm":
        a += ["--merge-output-format", "webm"]
    elif o["fmt"] == "mkv":
        a += ["--merge-output-format", "mkv", "--remux-video", "mkv"]
    else:
        a += ["--merge-output-format", "mp4", "--remux-video", "mp4"]
    if sort:
        a += ["-S", ",".join(sort)]
    return a


def probe_media(src):
    """(length in seconds, video streams, audio streams) of a downloaded file; (0, [], []) if it can't be read."""
    try:
        r = subprocess.run([FFPROBE, "-v", "error"] + FF_IN + ["-show_entries",
                            "format=duration:stream=codec_type,codec_name,pix_fmt", "-of", "json", src],
                           capture_output=True, text=True, timeout=30)
        d = json.loads(r.stdout or "{}")
        streams = d.get("streams") or []
        try:
            length = float((d.get("format") or {}).get("duration") or 0)
        except ValueError:
            length = 0.0
        return length, [s for s in streams if s.get("codec_type") == "video"], [s for s in streams if s.get("codec_type") == "audio"]
    except Exception:
        return 0.0, [], []


def fits(ext, video, audio):
    """Can the picture / the sound go into this file type as they are? MP4: what nearly everything plays."""
    if ext == "webm":
        return bool(video) and video[0].get("codec_name") in ("vp8", "vp9", "av1"), \
            all(s.get("codec_name") in ("opus", "vorbis") for s in audio)
    return bool(video) and video[0].get("codec_name") == "h264" and video[0].get("pix_fmt") in ("yuv420p", "yuvj420p"), \
        all(s.get("codec_name") in ("aac", "mp3") for s in audio)


def convert_args(src, dst, codec, fps, ext, progress, easy=None):
    """easy: None, or (keep the picture, keep the sound) for the Convert box."""
    if not codec or codec == "auto":
        codec = "vp9" if ext == "webm" else "h264"
    if codec == "h265":
        v = ["-c:v", "libx265", "-preset", "superfast", "-crf", "24", "-pix_fmt", "yuv420p"] + (["-tag:v", "hvc1"] if ext == "mp4" else [])
    elif codec == "vp9":
        v = ["-c:v", "libvpx-vp9", "-deadline", "realtime", "-cpu-used", "8", "-row-mt", "1", "-b:v", "0", "-crf", "32", "-pix_fmt", "yuv420p"]
    elif codec == "av1":
        v = ["-c:v", "libsvtav1", "-preset", "10", "-crf", "35", "-pix_fmt", "yuv420p"]
    else:
        v = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p"]
    audio = ["-c:a", "libopus", "-b:a", "160k"] if ext == "webm" else ["-c:a", "copy"]
    if easy:
        v = ["-c:v", "copy"] if easy[0] else v
        audio = ["-c:a", "copy"] if easy[1] else ["-c:a", "aac", "-b:a", "192k"] if ext == "mp4" else audio
    subs = {"mp4": ["-c:s", "mov_text"], "webm": ["-c:s", "webvtt"]}.get(ext, ["-c:s", "copy"])
    a = [FFMPEG, "-y", "-hide_banner", "-loglevel", "error", "-nostats", "-progress", progress] + FF_IN + ["-i", src,
         "-map", "0:v:0", "-map", "0:a?", "-map", "0:s?"] + v
    if re.fullmatch(r"\d{1,3}", fps or ""):
        a += ["-vf", "fps=" + fps]
    elif easy and not easy[0]:   # a re-encode for the Convert box: at most 1080p (the short side)
        a += ["-vf", "scale='if(gt(iw,ih),-2,trunc(min(1080,iw)/2)*2)':'if(gt(iw,ih),trunc(min(1080,ih)/2)*2,-2)'"]
    a += audio + subs
    if ext == "mp4":
        a += ["-movflags", "+faststart"]
    return a + [dst]


TIME_RE = re.compile(r"\d{1,2}(:\d{1,2}){0,2}(\.\d+)?")


def extra_args(qs, fmt):
    a = []
    start, end = qs.get("start", ""), qs.get("end", "")
    if TIME_RE.fullmatch(start) or TIME_RE.fullmatch(end):
        a += ["--download-sections", "*%s-%s" % (start if TIME_RE.fullmatch(start) else "0",
                                                 end if TIME_RE.fullmatch(end) else "inf")]
    if qs.get("meta") == "1":
        a += ["--embed-metadata", "--embed-chapters"]
        if fmt != "webm":
            a += ["--embed-thumbnail", "--convert-thumbnails", "jpg"]
    if qs.get("sponsor") == "1":
        a += ["--sponsorblock-remove", "sponsor,selfpromo,interaction"]
    return a


SUBS_MAX = 5          # most caption languages one download may ask for
SUB_EXTS = (".srt", ".vtt", ".ass", ".ssa", ".lrc", ".ttml", ".srv1", ".srv2", ".srv3", ".json3")


def sub_langs(value):
    """'en,pt-BR' -> ['en', 'pt-BR']. Each must be a language code; anything else is dropped. None if too many."""
    codes = [c.strip() for c in (value or "").split(",") if c.strip()]
    if len(codes) > SUBS_MAX:
        return None
    out = []
    for c in codes:
        if re.fullmatch(LANG_RE, c) and c not in out:
            out.append(c)
    return out


def sub_args(lang, auto, mode="embed"):
    """Captions in up to SUBS_MAX languages. mode: embed (a track inside the video), files (separate .srt
    files next to the video, which every player and TV can show) or both."""
    codes = sub_langs(lang)
    if not codes:
        return []
    mode = mode if mode in ("embed", "files", "both") else "embed"
    a = ["--write-subs"] + (["--write-auto-subs"] if auto == "1" else []) + ["--sub-langs", ",".join(codes)]
    if mode in ("files", "both"):
        a += ["--convert-subs", "srt"]
    if mode in ("embed", "both"):
        a += ["--embed-subs"]
    return a


def caption_list(subs_json, auto_json, video_lang):
    out = []
    for raw, auto in ((subs_json, False), (auto_json, True)):
        try:
            obj = json.loads(raw) if raw else None
        except ValueError:
            obj = None
        if not isinstance(obj, dict):
            continue
        codes = set(obj.keys())
        for code, tracks in obj.items():
            if code == "live_chat" or not re.fullmatch(LANG_RE, code):
                continue
            if auto:
                is_orig = code.endswith("-orig")
                if not (is_orig or code == video_lang or code == "en"):
                    continue
                if not is_orig and (code + "-orig") in codes:
                    continue
            name = None
            try:
                name = tracks[0].get("name")
            except Exception:
                pass
            name = re.sub(r"\s*\(Original\)$", "", name or code)
            if auto:
                name += " (auto-generated)"
            out.append({"code": code, "name": name, "auto": auto})
    return out


# ---------- link lookup ----------
# Recent lookups are remembered for a while: looking up the same link again is instant, and the
# download reuses the saved details instead of asking the site a second time (much faster).
INFO_TTL = 25 * 60
# (url, item) -> {"t", "payload", "json", "attempt"}. Lookups are stored as item 0 (the link as it is); a download
# of one video of a post (item N) never uses them, so it can't get another video's details.
info_cache = {}


class Finished:
    returncode = 0

    def poll(self):
        return 0


def cached_info(url, item=0):
    with lock:
        hit = info_cache.get((url, item))
    if hit and time.time() - hit["t"] < INFO_TTL:
        return hit
    return None


def drop_cache_file(path):
    if path:
        try:
            os.remove(path)
        except OSError:
            pass


def active_for(table, ip):
    with lock:
        key = ip_key(ip)
        # a download that is still being converted (or waits for it) counts too: one visitor must not fill that line
        return sum(1 for j in table.values() if ip_key(j.get("ip")) == key and (j["proc"].poll() is None or
                   (j.get("conv") and j["conv"].get("proc") and j["conv"]["proc"].poll() is None)))


def active_count():
    """How many jobs are really working right now: downloads (also waiting in line, converting or adding AI
    captions), lookups, streams and files being sent, AI caption jobs, a yt-dlp self-update. Shown in /health as
    active=N; the phone's run.sh waits for 0 before it restarts the server with new code. -1 if it can't be
    counted."""
    try:
        with lock:
            n = _Sending.n
            for j in jobs.values():
                c = j.get("conv")
                ai = j.get("ai")
                if j["proc"].poll() is None or (c and c.get("proc") and c["proc"].poll() is None) \
                        or (ai and ai.get("state") == "running"):
                    n += 1
            n += sum(1 for j in info_jobs.values() if j["proc"].poll() is None)
            n += sum(1 for j in stream_jobs.values() if j.get("active"))
            n += sum(1 for j in ai_jobs.values() if j["proc"].poll() is None or j.get("state") == "listening")
        n += 1 if update_lock.locked() else 0   # yt-dlp updating itself (pip, test run, going back if broken)
        return n
    except Exception:
        return -1


BATCH_MAX = 15   # most videos one batch / playlist may hold
LIST_MAX = 50    # most videos a playlist / channel listing shows to pick from (listing is light)
POST_MAX = 20    # most videos listed from one post (X post, carousel, gallery)
ITEM_MAX = POST_MAX   # highest "item" (video number in a post) a download may ask for


# ---------- what kind of link is it? ----------
# Before any yt-dlp run, popular sites' links are sorted into "one video", "a playlist" or "a profile / channel /
# feed page". A profile link can't be saved as one video, and sending it to yt-dlp only takes a slot on the small
# server (a YouTube channel link even made it start the channel's live stream), so it gets a clear answer at once.
# Unknown links still go to yt-dlp: only pages that are clearly not one video are stopped here.
# Each pattern is tested on the link's path plus "?query", case-sensitive, and is written so that Python and
# JavaScript read it the same way (the page gets this same table, see SITES_JSON).
#   host: the site and all its subdomains (the longest matching host wins)
#   v: one video / post, l: a list (playlist, album), g: another page (home, search, feed), p: a profile / channel
#   (tested in that order)
#   lists: its profile links can be listed in the batch box ("Get the latest videos")
#   audio: a sound-only site (the badge says "track", not "video")
_SEG = r"[^/?#]+"
SITE_HOSTS = [
    {"host": "youtube.com", "name": "YouTube", "lists": True,
     "v": r"^/((watch/?)?\?(.*&)?v=[\w-]{6,}|shorts/[\w-]{5,}|live/[\w-]{5,}|embed/[\w-]{5,}|v/[\w-]{5,})",
     "l": r"^/(playlist/?\?(.*&)?list=[\w-]+|(@|channel/|c/|user/)" + _SEG + r"/(videos|shorts|streams|podcasts|releases)/?(\?|$))",
     "p": r"^/(@|channel/|c/|user/)" + _SEG + r"(/(featured|about|community|playlists|posts|store|search))?/?(\?|$)",
     "g": r"^/((feed|results|gaming|premium|hashtag)(/|\?|$)|\?|$)"},
    {"host": "youtu.be", "name": "YouTube", "v": r"^/[\w-]{6,}"},
    {"host": "x.com", "name": "X", "v": r"^/(" + _SEG + r"/status(es)?/\d+|i/(web/)?status/\d+)",
     "g": r"^/(home|explore|search|notifications|messages|settings|i)?/?(\?|$)",
     "p": r"^/\w{1,15}(/(media|with_replies|likes|highlights|articles))?/?(\?|$)"},
    {"host": "twitter.com", "name": "X", "v": r"^/(" + _SEG + r"/status(es)?/\d+|i/(web/)?status/\d+)",
     "g": r"^/(home|explore|search|notifications|messages|settings|i)?/?(\?|$)",
     "p": r"^/\w{1,15}(/(media|with_replies|likes|highlights))?/?(\?|$)"},
    {"host": "instagram.com", "name": "Instagram", "v": r"^/([\w.]+/)?(p|reels?|tv)/[\w-]{5,}",
     "g": r"^/((explore|accounts|direct|reels)(/|\?|$)|\?|$)",
     "p": r"^/[\w.]{1,30}(/(tagged|saved|reels))?/?(\?|$)"},
    {"host": "reddit.com", "name": "Reddit", "v": r"^/((r|u|user)/" + _SEG + r"/(comments|s)/\w+|comments/\w+)",
     "p": r"^/(user|u)/" + _SEG + r"(/(submitted|overview|posts))?/?(\?|$)",
     "g": r"^/(r/" + _SEG + r"(/(hot|new|top|rising|controversial))?/?|(best|hot|new|top|rising|popular|search)/?)?(\?|$)"},
    {"host": "redd.it", "name": "Reddit", "v": r"^/\w+"},
    {"host": "vimeo.com", "name": "Vimeo", "v": r"^/(.*/)?\d{5,}(/[0-9a-f]{6,})?/?(\?|$)",
     "l": r"^/(showcase|album)/\d+/?(\?|$)",
     "p": r"^/(?!(channels|categories|watch|ondemand|features|upload|search|showcase|album|groups|blog|help)(/|\?|$))[A-Za-z][\w-]*/?(\?|$)"},
    {"host": "tiktok.com", "name": "TikTok", "v": r"^/(@" + _SEG + r"/(video|photo)/\d+|v/\d+|t/\w+|embed(/v2)?/\d+)",
     "p": r"^/@" + _SEG + r"/?(\?|$)",
     "g": r"^/((foryou|following|explore|discover|tag|search|live)(/|\?|$)|\?|$)"},
    {"host": "vm.tiktok.com", "name": "TikTok", "v": r"^/\w+"},
    {"host": "vt.tiktok.com", "name": "TikTok", "v": r"^/\w+"},
    {"host": "facebook.com", "name": "Facebook",
     "v": r"^/(watch/?\?(.*&)?v=\d+|reel/\d+|share/[vrp]/[\w-]+|" + _SEG + r"/(videos|posts)/|video\.php|story\.php|"
          r"permalink\.php|groups/" + _SEG + r"/(permalink|posts)/|watch/live)",
     "p": r"^/(profile\.php\?(?!.*\b(v|story_fbid)=)|(?!(watch|reel|reels|share|groups|events|marketplace|gaming|photo|"
          r"video|story|permalink|login|help|pages|hashtag)(/|\?|\.|$))[\w.-]{3,}/?(\?|$))",
     "g": r"^/((watch|reels|marketplace|gaming|events)/?|\?|$)"},
    {"host": "fb.watch", "name": "Facebook", "v": r"^/[\w-]+"},
    {"host": "clips.twitch.tv", "name": "Twitch", "v": r"^/[\w-]+"},
    {"host": "twitch.tv", "name": "Twitch", "v": r"^/(" + _SEG + r"/clip/[\w-]+|videos/\d+)",
     "p": r"^/(?!(directory|videos|settings|search|downloads|p)(/|\?|$))\w{3,25}(/(videos|clips|about|schedule))?/?(\?|$)",
     "g": r"^/(directory(/.*)?|search)?/?(\?|$)"},
    {"host": "streamable.com", "name": "Streamable", "v": r"^/(e/|o/)?[A-Za-z0-9]{4,}/?(\?|$)"},
    {"host": "tumblr.com", "name": "Tumblr", "v": r"^/(post/\d+|" + _SEG + r"/\d+|video/)",
     "p": r"^/(?!(dashboard|explore|search|tagged|settings|login|register)(/|\?|$))[\w-]+/?(\?|$)"},
    {"host": "linkedin.com", "name": "LinkedIn", "v": r"^/(posts/|feed/update/|embed/feed/update/|learning/)",
     "p": r"^/(in|company|school)/" + _SEG + r"(/(posts|recent-activity)(/.*)?)?/?(\?|$)",
     "g": r"^/(feed)?/?(\?|$)"},
    {"host": "rumble.com", "name": "Rumble", "v": r"^/(v[\w]+-[^/?#]*\.html|embed/[\w.-]+)",
     "p": r"^/(c|user)/" + _SEG + r"/?(\?|$)"},
    {"host": "bilibili.com", "name": "Bilibili", "v": r"^/(video/(BV\w+|av\d+)|bangumi/play/)",
     "g": r"^/?(\?|$)"},
    {"host": "space.bilibili.com", "name": "Bilibili", "p": r"^/\d+"},
    {"host": "b23.tv", "name": "Bilibili", "v": r"^/[\w-]+"},
    {"host": "snapchat.com", "name": "Snapchat", "v": r"^/((@" + _SEG + r"/)?spotlight/[\w-]+|t/[\w-]+)",
     "p": r"^/(add/" + _SEG + r"|@" + _SEG + r")/?(\?|$)"},
    {"host": "pinterest.com", "name": "Pinterest", "v": r"^/pin/[\w-]+",
     "g": r"^/((ideas|search|today|business)(/|\?|$)|\?|$)",
     "p": r"^/(?!(pin|ideas|search|today|business)(/|\?|$))[\w.-]+(/[\w.-]+)?/?(\?|$)"},
    {"host": "pin.it", "name": "Pinterest", "v": r"^/\w+/?(\?|$)"},
    {"host": "bsky.app", "name": "Bluesky", "v": r"^/profile/" + _SEG + r"/post/\w+",
     "p": r"^/profile/" + _SEG + r"(/(feed|lists|media|likes|replies)(/.*)?)?/?(\?|$)",
     "g": r"^/(search|notifications|feeds)?/?(\?|$)"},
    {"host": "flickr.com", "name": "Flickr", "v": r"^/photos/" + _SEG + r"/\d+",
     "l": r"^/photos/" + _SEG + r"/(albums|sets)/\d+",
     "p": r"^/(photos|people)/" + _SEG + r"(/(albums|sets|favorites|galleries))?/?(\?|$)"},
    {"host": "flic.kr", "name": "Flickr", "v": r"^/p/\w+"},
    {"host": "dailymotion.com", "name": "Dailymotion", "v": r"^/(video/[a-zA-Z0-9]+|embed/video/)",
     "l": r"^/playlist/\w+",
     "p": r"^/(?!(video|playlist|embed|search|signin|us|explore)(/|\?|$))[\w-]+/?(\?|$)"},
    {"host": "dai.ly", "name": "Dailymotion", "v": r"^/\w+"},
    {"host": "soundcloud.com", "name": "SoundCloud", "audio": True,
     "l": r"^/" + _SEG + r"/sets/" + _SEG,
     "p": r"^/(?!(discover|search|charts|stream|upload|you|pages|terms-of-use)(/|\?|$))" + _SEG +
          r"(/(tracks|albums|reposts|likes|popular-tracks|sets|followers|following))?/?(\?|$)",
     "v": r"^/(?!(discover|search|charts|stream|upload|you|pages)(/|\?|$))" + _SEG + r"/(?!(sets|tracks|albums|reposts|likes|popular-tracks|followers|following)(/|\?|$))" + _SEG},
    {"host": "on.soundcloud.com", "name": "SoundCloud", "audio": True, "v": r"^/\w+"},
]
_SITE_RX = [(h["host"], h, {k: re.compile(h[k], re.ASCII) for k in ("v", "l", "p", "g") if h.get(k)})
            for h in sorted(SITE_HOSTS, key=lambda h: -len(h["host"]))]
MEDIA_EXT_RE = re.compile(r"\.(mp4|m4v|mov|webm|mkv|avi|flv|m3u8|mpd|mp3|m4a|aac|ogg|opus|wav|flac)$", re.I)


def classify_link(url):
    """{"site": name or "", "kind": video | playlist | profile | page | file | unknown, "lists": bool}"""
    try:
        p = urllib.parse.urlsplit((url or "").strip())
        host = (p.hostname or "").lower().rstrip(".")
    except ValueError:
        return {"site": "", "kind": "unknown", "lists": False}
    target = (p.path or "/") + ("?" + p.query if p.query else "")
    for suffix, h, rx in _SITE_RX:
        if host == suffix or host.endswith("." + suffix):
            for key, kind in (("v", "video"), ("l", "playlist"), ("g", "page"), ("p", "profile")):
                if key in rx and rx[key].search(target):
                    return {"site": h["name"], "kind": kind, "lists": bool(h.get("lists"))}
            return {"site": h["name"], "kind": "unknown", "lists": False}
    if MEDIA_EXT_RE.search(p.path or ""):
        return {"site": "", "kind": "file", "lists": False}
    return {"site": "", "kind": "unknown", "lists": False}


# the same table for the page's link badge (see index.html, /*SITES*/), so the two never drift apart
SITES_JSON = json.dumps([{k: h[k] for k in ("host", "name", "v", "l", "p", "g", "lists", "audio") if h.get(k)} for h in SITE_HOSTS],
                        separators=(",", ":")).replace("</", "<\\/")
INDEX = INDEX.replace(b"/*SITES*/[]", SITES_JSON.encode("utf-8"), 1)
INDEX_GZ = gzip.compress(INDEX, 9)   # the page is sent compressed: about 4x smaller, so it opens faster on phones
# Browsers keep a copy of the page and only re-download it when it has changed (much faster repeat visits).
INDEX_ETAG = '"%s"' % hashlib.sha256(INDEX).hexdigest()[:20]


def not_one_video(c):
    """The 422 answer for a profile, channel or site page (no yt-dlp run)."""
    if c["kind"] == "page":
        msg = "This link is a list or feed page%s, not one video. Open the video you want and copy its link." % (
            " on " + c["site"] if c["site"] else "")
    else:
        msg = "This is a %s profile or channel page, not one video. Open one video and copy its link." % (
            c["site"] or "site's")
    return 422, {"error": msg, "kind": "profile", "site": c["site"], "lists": c["lists"] and c["kind"] == "profile"}


def start_info(url, ip="", playlist=False, post=False):
    if not valid_url(url):
        return 400, {"error": "Please enter a valid public http(s) link."}
    c = classify_link(url)
    if c["kind"] == "page" or (c["kind"] == "profile" and not (playlist and c["lists"])):
        return not_one_video(c)
    if playlist and c["kind"] == "profile" and c["site"] == "YouTube":
        # a channel's home page lists its tabs, not its videos: ask for the Videos tab
        p = urllib.parse.urlsplit(url)
        url = urllib.parse.urlunsplit((p.scheme, p.netloc, re.sub(r"(/(featured|about|community|playlists|posts|store|search))?/?$", "", p.path) + "/videos", "", ""))
    jid = uuid.uuid4().hex
    hit = None if playlist else cached_info(url)
    if hit:
        if not rate_ok(ip, "cached"):
            return 429, {"error": "You're checking links very fast. Please wait a few minutes and try again."}
        with lock:
            info_jobs[jid] = {"proc": Finished(), "out": "", "err": "", "finished": None, "cached": hit["payload"], "ip": ip}
        return 200, {"id": jid}
    if not rate_ok(ip, "lookup"):
        return 429, {"error": "You're checking links very fast. Please wait a few minutes and try again."}
    if active_for(info_jobs, ip) >= PER_IP_ACTIVE:
        return 429, {"error": "Please wait for your other links to finish loading first."}
    if waiting["lookup"] >= MAX_WAITING:
        return 503, {"error": BUSY}
    out, err = os.path.join(WORK, jid + ".info.out"), os.path.join(WORK, jid + ".info.err")
    cmd = YTDLP + COMMON + ["--playlist-items", "1",
                            "--print", "%(.{title,thumbnail,duration_string,uploader,extractor_key,webpage_url,language,"
                                       "playlist_count,playlist_index})j",
                            "--print", "%(formats.:.{height,fps,vcodec,acodec,abr,ext,dynamic_range,filesize,filesize_approx,"
                                       "language,format_note})j",
                            "--print", "%(subtitles)j",
                            "--print", "%(automatic_captions)j",
                            "--print", "%()j", "--", url]
    if playlist:
        # just the list of videos (titles, links, lengths): quick and light, nothing is downloaded
        # (a post with several videos lists at most POST_MAX; a playlist or channel shows its latest LIST_MAX)
        cmd = YTDLP + ["--yes-playlist", "--flat-playlist", "--playlist-end", str(POST_MAX if post else LIST_MAX), "-J",
                       "--no-warnings", "--encoding", "utf-8", "--socket-timeout", "20", "--", url]
    proc = Queued("lookup", lookup_gate, lambda: RetryRun(cmd, out, err, url), err, 240)  # takes the lock itself
    with lock:
        info_jobs[jid] = {"proc": proc, "out": out, "err": err, "finished": None, "url": url, "ip": ip,
                          "playlist": playlist}
    return 200, {"id": jid}


def _thumb(e):
    """A small http(s) picture for a list entry, or ''."""
    best = ""
    for t in (e.get("thumbnails") or [])[::-1] if isinstance(e.get("thumbnails"), list) else []:
        u = t.get("url") if isinstance(t, dict) else None
        if isinstance(u, str) and re.match(r"https?://", u) and len(u) < 1000:
            w = t.get("width") or 0
            if not best or (isinstance(w, int) and 0 < w <= 480):
                best = u
            if isinstance(w, int) and 0 < w <= 480:
                break
    if not best and isinstance(e.get("thumbnail"), str) and re.match(r"https?://", e["thumbnail"]):
        best = e["thumbnail"][:1000]
    return best


def playlist_payload(text, src_url=""):
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    entries = data.get("entries")
    if not isinstance(entries, list):
        entries = [data]   # a single video, not a playlist
    out = []
    for i, e in enumerate(entries[:LIST_MAX]):
        if not isinstance(e, dict):
            continue
        u = e.get("webpage_url") or e.get("url") or ""
        if not str(u).startswith("http") and e.get("ie_key") == "Youtube" and e.get("id"):
            u = "https://www.youtube.com/watch?v=" + str(e["id"])
        if not str(u).startswith("http"):
            continue
        try:
            dur = float(e.get("duration") or 0)
        except (TypeError, ValueError):
            dur = 0.0
        idx = e.get("playlist_index")
        out.append({"url": str(u)[:2000], "title": str(e.get("title") or u)[:200], "duration": dur,
                    "index": idx if isinstance(idx, int) and 0 < idx <= LIST_MAX else i + 1, "thumb": _thumb(e)})
    # The videos of one post (an X post, a carousel, a gallery) share the post's link: each is picked by its
    # number in the post ("item"), so the download gets the right one.
    urls = {x["url"] for x in out}
    post = len(out) > 1 and (len(urls) == 1 or (src_url and src_url in urls))
    for x in out:
        if post:
            x["url"] = src_url or x["url"]
            if x["index"] <= ITEM_MAX:
                x["item"] = x["index"]
    return {"playlist": True, "post": bool(post), "title": str(data.get("title") or "")[:200], "entries": out,
            "max": BATCH_MAX, "long": LONG_SECONDS, "cut": len(entries) >= LIST_MAX}   # cut: the list goes on


def info_result(jid):
    with lock:
        job = info_jobs.get(jid)
    if not job:
        return 404, {"error": "Lookup expired. Please try again."}
    if job.get("cancelled"):
        with lock:
            info_jobs.pop(jid, None)
        return 410, {"error": STOP_MSG, "kind": "stopped"}
    if "cached" in job:
        with lock:
            info_jobs.pop(jid, None)
        return 200, job["cached"]
    if job["proc"].poll() is None:
        return 200, {"pending": True, "queued": bool(getattr(job["proc"], "queued", False))}
    lines = [l for l in read_text(job["out"]).splitlines() if l.strip()]
    err_text = read_text(job["err"])
    with lock:
        info_jobs.pop(jid, None)
    for p in (job["out"], job["err"]):
        try:
            os.remove(p)
        except OSError:
            pass
    code = job["proc"].returncode
    if code != 0 or not lines:
        msg, kind = ("No video was found at this link.", "no_video") if code == 0 else error_info(err_text)
        res = {"error": msg, "kind": kind}
        if kind in ("no_video", "not_video_page", "needs_login") and photo_site(job["url"]):
            res["photos_possible"] = True
        return 422, res
    if job.get("playlist"):
        payload = playlist_payload(lines[0], job["url"])
        if not payload or not payload["entries"]:
            return 422, {"error": "No videos were found at this link."}
        return 200, payload

    def parse(i):
        try:
            return json.loads(lines[i]) if len(lines) > i else None
        except ValueError:
            return None
    meta = parse(0)
    video_lang = meta.get("language") if isinstance(meta, dict) else None
    count = meta.get("playlist_count") if isinstance(meta, dict) else None
    payload = {"meta": meta, "formats": parse(1),
               "captions": caption_list(lines[2] if len(lines) > 2 else "", lines[3] if len(lines) > 3 else "", video_lang),
               "ai_subs": bool(GROQ_KEY)}
    if isinstance(count, int) and count > 1:
        payload["count"] = count     # a post with several videos: the page offers "Choose videos"
    jpath = None
    if len(lines) > 4 and lines[4].startswith("{"):
        jpath = os.path.join(WORK, "cache-" + uuid.uuid4().hex + ".info.json")
        try:
            with open(jpath, "w", encoding="utf-8") as f:
                f.write(lines[4])
        except OSError:
            jpath = None
    duration = 0.0
    if jpath:
        try:
            duration = float(json.loads(lines[4]).get("duration") or 0)
        except (ValueError, TypeError, AttributeError):
            duration = 0.0
    with lock:
        old = info_cache.get((job["url"], 0))
        info_cache[(job["url"], 0)] = {"t": time.time(), "payload": payload, "json": jpath, "attempt": job["proc"].used,
                                  "duration": duration}
    if old:
        drop_cache_file(old["json"])
    return 200, payload


# ---------- downloads ----------
def pick(qs, key, pattern, default):
    v = qs.get(key, "")
    return v if re.fullmatch(pattern, v) else default


def start_download(qs, ip=""):
    url = qs.get("url", "")
    if not valid_url(url):
        return 400, {"error": "Please enter a valid public http(s) link."}
    c = classify_link(url)
    if c["kind"] in ("profile", "page"):   # a whole channel or feed would run for hours as one "video"
        return not_one_video(c)
    # item=N: the Nth video of a post with several videos (see playlist_payload)
    item = qs.get("item", "")
    if item and not (re.fullmatch(r"\d{1,2}", item) and 1 <= int(item) <= ITEM_MAX):
        return 400, {"error": "Please choose the video from the list again."}
    item = int(item) if item else 0
    if sub_langs(qs.get("subs", "")) is None:
        return 400, {"error": "Please choose at most %d caption languages." % SUBS_MAX}
    if active_for(jobs, ip) >= PER_IP_ACTIVE:
        return 429, {"error": "You already have %d downloads running. Please wait for one to finish." % PER_IP_ACTIVE}
    if waiting["download"] >= MAX_WAITING:
        return 503, {"error": BUSY}
    o = {
        "q": pick(qs, "q", r"best|audio|\d{3,4}", "best"),
        "fmt": pick(qs, "fmt", r"mp4|mkv|webm|mp3|m4a|orig|opus", "mp4"),
        "fps": pick(qs, "fps", r"best|\d{1,3}", "best"),
        "aq": pick(qs, "aq", r"best|\d{2,3}", "best"),
        "vc": pick(qs, "vc", r"h264|h265|vp9|av1", "auto"),
        "hdr": pick(qs, "hdr", r"sdr|hdr", "best"),
        "conv": qs.get("conv") == "1",
        "mute": qs.get("mute") == "1",
        "tv": qs.get("tv") == "1",
        "alang": pick(qs, "alang", LANG_RE, ""),   # sound language (dubbed / multi-language videos)
        "easy": qs.get("easy") is True,            # only /api/convert sets it (a link's own "easy" is text)
    }
    is_video = o["q"] != "audio" and o["fmt"] not in AUDIO_FMTS
    if not is_video:
        o["conv"] = False
        o["tv"] = False
    if o["tv"]:
        # Old TVs playing from a USB stick (e.g. 2012-2013 Sony Bravia) only play MP4 with H.264 video up to
        # 1080p and AAC sound. YouTube's best is often VP9/AV1 + Opus, which such a TV can't play.
        o.update(fmt="mp4", vc="h264", hdr="sdr")
        if not o["q"].isdigit() or int(o["q"]) > 1080:
            o["q"] = "1080"
    if o["fmt"] == "webm" and o["vc"] in ("h264", "h265"):
        o["vc"] = "vp9"
    if o["conv"] and waiting["convert"] >= 5:   # (the page tries again by itself)
        return 503, {"error": BUSY}
    # Counted last: the page asks again by itself while the line is full, and that must not use up the visitor's downloads.
    if not rate_ok(ip, "download"):
        return 429, {"error": "You're downloading very fast. Please wait a few minutes and try again."}
    # Long videos (2-4 hours are many GB) don't fit on the small free server: send them straight through.
    hit = cached_info(url, item)
    trimming = TIME_RE.fullmatch(qs.get("start", "")) or TIME_RE.fullmatch(qs.get("end", ""))
    if hit and hit["json"] and hit["attempt"] and not trimming and not o["easy"] and \
            (hit.get("duration", 0) > LONG_SECONDS or qs.get("long") == "1"):
        return start_stream(o, hit, ip, url)
    if disk_free() < MIN_FREE_DISK:
        return 503, {"error": "The server's storage is nearly full right now. Please try again in a few minutes."}
    jid = uuid.uuid4().hex
    d = os.path.join(WORK, jid)
    os.makedirs(d)
    out, err = os.path.join(WORK, jid + ".out"), os.path.join(WORK, jid + ".err")
    common = COMMON if not item else \
        [a for a in COMMON if a != "--no-playlist"] + ["--yes-playlist", "--playlist-items", str(item)]
    cmd = YTDLP + common + ["--newline", "--no-mtime", "--trim-filenames", "120", "--concurrent-fragments", os.environ.get("FRAGMENTS", "4"),
                            "-P", d, "-o", "%(title)s [%(id)s].%(ext)s",
                            "--progress-template", "download:[P]%(progress._percent_str)s|%(progress._speed_str)s|%(progress._eta_str)s",
                            "--ffmpeg-location", os.path.dirname(FFMPEG) if os.path.isabs(FFMPEG) else FFMPEG]
    cmd += LIMIT_ARGS + PP_GUARD
    cmd += quality_args(o)
    # AI captions: made after the download from the video's own sound (subs=ai, or ai-en for English)
    ai = is_video and not o["mute"] and qs.get("subs") in ("ai", "ai-en") and bool(GROQ_KEY)
    if ai and not rate_ok(ip, "ai"):
        shutil.rmtree(d, ignore_errors=True)
        return 429, {"error": "You've made a lot of AI captions. Please wait an hour, or download without AI captions."}
    subs_mode = qs.get("subsmode") if qs.get("subsmode") in ("embed", "files", "both") else "embed"
    if is_video and not ai:
        cmd += sub_args(qs.get("subs", ""), qs.get("subsAuto", ""), subs_mode)
    cmd += extra_args(qs, o["fmt"])
    cmd += ["--", url]
    hit = cached_info(url, item)
    fast = None
    if hit and hit["json"] and hit["attempt"] and os.path.exists(hit["json"]):
        # private copy, so a newer lookup of the same link can't delete it mid-download
        fast_path = os.path.join(WORK, jid + ".info.json")
        try:
            shutil.copyfile(hit["json"], fast_path)
            fast = (fast_path, hit["attempt"])
        except OSError:
            fast = None
    job = {"proc": Queued("download", work_gate, lambda: RetryRun(cmd, out, err, url, fast), err, 900),
           "dir": d, "out": out, "err": err, "finished": None, "ip": ip,
           "source": None, "file": None, "lock": threading.Lock(), "srt": None,
           "sub_files": is_video and not ai and subs_mode != "embed" and bool(sub_langs(qs.get("subs", ""))),
           "ai": {"state": "new", "percent": 0, "detail": "", "tr": qs.get("subs") == "ai-en", "note": None,
                  "burn": qs.get("aiburn") == "1"} if ai else None,
           "conv": {"codec": o["vc"], "fps": o["fps"], "ext": o["fmt"], "proc": None, "easy": o["easy"]} if o["conv"] else None}
    with lock:
        jobs[jid] = job
    return 200, {"id": jid}


# ---------- long videos: streamed straight to the visitor ----------
LONG_SECONDS = int(os.environ.get("LONG_MINUTES", "30")) * 60   # longer videos stream straight through
stream_jobs = {}


def _vc(f):
    return f.get("vcodec") or "none"


def _ac(f):
    return f.get("acodec") or "none"


def _fsize(f):
    return f.get("filesize") or f.get("filesize_approx") or 0


def stream_plan(info, o):
    """Pick the formats for a streamed download and how to put them together."""
    seen = {}

    def safe(u):   # defence in depth: only formats whose link is public (one DNS check per site)
        if not isinstance(u, str) or not u:
            return False
        try:
            p = urllib.parse.urlsplit(u)
        except ValueError:
            return False
        key = (p.scheme.lower(), p.netloc.lower())
        if key not in seen:   # site part only: video links can be longer than valid_url's 2000 letters
            seen[key] = valid_url("%s://%s/" % key)
        return seen[key]
    fmts = [f for f in info.get("formats") or []
            if f.get("format_id") and (f.get("protocol") or "https") in ("https", "http") and safe(f.get("url"))]
    vids = [f for f in fmts if _vc(f) != "none" and _ac(f) == "none"]
    auds = [f for f in fmts if _ac(f) != "none" and _vc(f) == "none"]
    both = [f for f in fmts if _vc(f) != "none" and _ac(f) != "none"]
    lang = (o.get("alang") or "").lower()
    tv = o.get("tv")

    def first(lst, *tests):
        """The tracks passing every test; if none, drop the tests from the end one at a time; else all."""
        for n in range(len(tests), 0, -1):
            hit = [f for f in lst if all(t(f) for t in tests[:n])]
            if hit:
                return hit
        return lst

    def aac(f):
        return _ac(f).startswith("mp4a")

    def h264(f):
        return _vc(f).startswith(("avc1", "h264"))

    def in_lang(f):
        return str(f.get("language") or "").lower().startswith(lang)

    # TV / USB needs H.264 video and AAC sound (see start_download): that comes before the chosen sound
    # language, so a TV gets the language in AAC if there is one, else AAC in another language
    if tv:
        vids = first(vids, h264)
        auds = first(auds, aac, *([in_lang] if lang else []))
        both = first(both, h264, aac, *([in_lang] if lang else []))
    elif lang:   # a chosen sound language: only tracks in it, when there are any
        auds = first(auds, in_lang)
        both = first(both, in_lang)
    cap = int(o["q"]) if o["q"].isdigit() else 99999
    audio_only = o["q"] == "audio" or o["fmt"] in AUDIO_FMTS
    if tv:
        cap = min(cap, 1080)

    def vpref(f):
        v = _vc(f)
        if o["fmt"] == "mp4":
            return 1 if v.startswith(("avc1", "h264")) else 0
        if o["fmt"] == "webm":
            return 1 if v.startswith(("vp09", "vp9", "vp8", "av01")) else 0
        return 0

    def apref(f):
        a = _ac(f)
        if o["fmt"] == "orig":
            return 0
        if o["fmt"] in ("mp4", "m4a", "mp3"):
            return 1 if a.startswith("mp4a") else 0
        return 1 if a.startswith(("opus", "vorbis")) else 0

    def best(lst, key):
        return max(lst, key=key) if lst else None

    abest = best(auds, lambda f: (apref(f), f.get("abr") or f.get("tbr") or 0))
    title = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", info.get("title") or "video").strip()[:110] or "video"
    vid_id = re.sub(r"[^\w-]", "", str(info.get("id") or ""))[:20]

    def name(ext):
        return "%s [%s].%s" % (title, vid_id, ext) if vid_id else "%s.%s" % (title, ext)

    if audio_only and abest:
        ext = "m4a" if _ac(abest).startswith("mp4a") else (abest.get("ext") or "webm")
        return {"parts": [abest["format_id"]], "mux": None, "name": name(ext), "size": _fsize(abest)}
    vlist = [f for f in vids if (f.get("height") or 0) <= cap] or vids
    vbest = best(vlist, lambda f: (f.get("height") or 0, f.get("fps") or 0, vpref(f), f.get("tbr") or 0))
    if vbest and (o["mute"] or not abest):
        return {"parts": [vbest["format_id"]], "mux": None, "name": name(vbest.get("ext") or "mp4"), "size": _fsize(vbest)}
    if vbest and abest:
        if o["fmt"] == "mp4":
            mux, ext = ["-f", "mp4", "-movflags", "frag_keyframe+empty_moov+default_base_moof"], "mp4"
        elif o["fmt"] == "webm" and not _vc(vbest).startswith(("avc1", "h264", "hev1", "hvc1")) \
                and not _ac(abest).startswith("mp4a"):
            mux, ext = ["-f", "webm"], "webm"
        else:
            mux, ext = ["-f", "matroska"], "mkv"
        return {"parts": [vbest["format_id"], abest["format_id"]], "mux": mux, "name": name(ext),
                "size": _fsize(vbest) + _fsize(abest)}
    blist = [f for f in both if (f.get("height") or 0) <= cap] or both
    b = best(blist, lambda f: (f.get("height") or 0, f.get("tbr") or 0))
    if b:
        return {"parts": [b["format_id"]], "mux": None, "name": name(b.get("ext") or "mp4"), "size": _fsize(b)}
    return None


def start_stream(o, hit, ip="", url=""):
    try:
        with open(hit["json"], encoding="utf-8") as f:
            info = json.load(f)
    except (OSError, ValueError):
        return 410, {"error": "Please press Fetch again, then Download."}
    if info.get("is_live"):
        return 422, {"error": LIVE_MSG}
    plan = stream_plan(info, o)
    if not plan:
        return 422, {"error": "No downloadable format was found for this video."}
    if size_bytes(MAX_FILESIZE) and plan["size"] > size_bytes(MAX_FILESIZE):
        return 422, {"error": TOO_BIG_MSG}
    sid = uuid.uuid4().hex
    jpath = os.path.join(WORK, "stream-" + sid + ".info.json")
    try:
        shutil.copyfile(hit["json"], jpath)
    except OSError:
        return 500, {"error": "Could not start the download. Please try again."}
    with lock:
        stream_jobs[sid] = {"state": "ready", "sent": 0, "total": plan["size"], "name": plan["name"], "error": None,
                            "plan": plan, "json": jpath, "attempt": hit["attempt"], "t": time.time(), "active": 0,
                            "ip": ip, "url": url, "procs": []}
    return 200, {"stream": True, "id": sid, "name": plan["name"], "size": plan["size"]}


def stream_status(sid):
    with lock:
        j = stream_jobs.get(sid)
    if not j:
        return 404, {"state": "error", "error": "This download has expired. Please start again."}
    return 200, {k: j[k] for k in ("state", "sent", "total", "name", "error")}


def stream_procs(job, sid):
    """Start yt-dlp (one per part, writing to a pipe) and, for video+audio, ffmpeg joining them on the fly.
    Returns (process whose output goes to the visitor, all processes, error files, cookie copies)."""
    proxy, client, use_ck, _ = job["attempt"]
    procs, errs, cookies, pipes = [], [], [], []
    for n, fid in enumerate(job["plan"]["parts"]):
        cmd = YTDLP + ["--no-warnings", "--quiet", "--no-progress", "--no-part", "--load-info-json", job["json"],
                       "-f", fid, "-o", "-"] + LIMIT_ARGS
        cmd += ["--proxy", proxy or egress_proxy()]   # WARP as before, otherwise the egress filter
        if use_ck and cookies_on():
            cp = os.path.join(CK_DIR, uuid.uuid4().hex + ".txt")
            try:
                os.makedirs(CK_DIR, mode=0o700, exist_ok=True)
                shutil.copyfile(COOKIES_SRC, cp)
                cmd += ["--cookies", cp]
                cookies.append(cp)
            except OSError:
                pass
        err_path = os.path.join(WORK, "stream-%s-%d.err" % (sid, n))
        errs.append(err_path)
        with open(err_path, "wb") as ef:
            if job["plan"]["mux"] and not IS_WIN:
                r, w = os.pipe()
                procs.append(subprocess.Popen(NICE + cmd, stdout=w, stderr=ef, stdin=subprocess.DEVNULL,
                                              start_new_session=True))
                os.close(w)
                pipes.append(r)
            else:
                procs.append(subprocess.Popen(NICE + cmd, stdout=subprocess.PIPE, stderr=ef, stdin=subprocess.DEVNULL,
                                              start_new_session=True, **LOW))
    if not job["plan"]["mux"]:
        return procs[0], procs, errs, cookies
    ff_err = os.path.join(WORK, "stream-%s-ff.err" % sid)
    errs.append(ff_err)
    if IS_WIN:   # no /dev/fd on Windows: each part reaches ffmpeg over a one-time local connection
        inputs = [feed_over_tcp(p.stdout) for p in procs]
    else:
        inputs = ["/dev/fd/%d" % pipes[0], "/dev/fd/%d" % pipes[1]]
    cmd = [FFMPEG, "-hide_banner", "-loglevel", "error"] + FF_IN + ["-i", inputs[0]] + FF_IN + ["-i", inputs[1],
           "-map", "0:v:0", "-map", "1:a:0", "-c", "copy", "-strict", "-2"] + job["plan"]["mux"] + ["pipe:1"]
    with open(ff_err, "wb") as ef:
        ff = subprocess.Popen(NICE + cmd, stdout=subprocess.PIPE, stderr=ef, stdin=subprocess.DEVNULL,
                              pass_fds=tuple(pipes), start_new_session=True, **LOW)
    for p in pipes:
        os.close(p)
    procs.append(ff)
    return ff, procs, errs, cookies


FIRST_BYTE_WAIT = 120   # seconds a stream may take to send its first bytes before it is stopped


def feed_over_tcp(src):
    """Windows only: give one yt-dlp output to ffmpeg as tcp://127.0.0.1:<port>. The port is open on this
    computer only, takes exactly one connection (ffmpeg's, made right away) and is closed straight after."""
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    # ffmpeg connects to the 2nd part only after the 1st part's first bytes arrive, which can take up to the
    # stream's 2-minute first-byte limit (FIRST_BYTE_WAIT). Wait a bit longer than that, so that limit decides.
    srv.settimeout(FIRST_BYTE_WAIT + 30)

    def copy():
        conn = None
        try:
            conn, _ = srv.accept()
            srv.close()
            conn.settimeout(EGRESS_IDLE)
            while True:
                d = src.read1(1 << 16)
                if not d:
                    break
                conn.sendall(d)
        except (OSError, ValueError):
            pass   # ffmpeg or yt-dlp stopped: the stream code reports it
        finally:
            srv.close()
            for c in (conn, src):
                try:
                    c and c.close()
                except OSError:
                    pass
    threading.Thread(target=copy, daemon=True).start()
    return "tcp://127.0.0.1:%d" % srv.getsockname()[1]


def keep_seconds(j):
    """How long a finished download stays on the server (the sweeper in housekeeping() uses this same rule):
    normally KEEP_FINISHED_MIN, only 10 minutes when the disk is getting full, 1 minute after the Stop button."""
    if j.get("cancelled"):
        return 60
    return KEEP_FINISHED_MIN * 60 if disk_free() > 2 * MIN_FREE_DISK else 600


def expires_in(j):
    """Seconds until a finished download is deleted (the sweeper marks it finished a few seconds late)."""
    return max(0, int(keep_seconds(j) - (time.time() - (j.get("finished") or time.time()))))


def done_payload(path, job=None):
    st = {"state": "done", "percent": 100, "name": os.path.basename(path), "size": os.path.getsize(path)}
    if job is not None:
        st["expires_in"] = expires_in(job)   # "kept on the server for about N more minutes"
    return st


FAKE_NOTE = ("The file is far smaller than a real video should be. The site may have sent a placeholder or a "
             "broken copy.")
FAKE_VIDEO_BPS = 8000          # a video over 10 s below about 8 kbps (1 KB a second) is not a real copy...
FAKE_AUDIO_BPS = 6000          # ...nor is sound alone below about 6 kbps
FAKE_CHECK_BYTES = 8 << 20      # ...and only files smaller than this are looked at (one quick ffprobe)


def fake_check(path):
    """A note when a finished file is far too small to be the real thing (a placeholder, an error page or a
    cut-off copy), else None. Short clips are fine: a tiny file only counts as fake when it claims to be long."""
    try:
        size = os.path.getsize(path)
    except OSError:
        return None
    if size >= FAKE_CHECK_BYTES:
        return None
    try:
        r = subprocess.run([FFPROBE, "-v", "error"] + FF_IN + ["-show_entries",
                            "format=duration:stream=codec_type:stream_disposition=attached_pic",
                            "-of", "json", path], capture_output=True, text=True, timeout=20)
        info = json.loads(r.stdout or "{}")
        dur = float((info.get("format") or {}).get("duration") or 0)
        streams = info.get("streams") or []
        # a song's cover picture is a "video" stream too: it doesn't make the file a video
        video = any(st.get("codec_type") == "video" and not (st.get("disposition") or {}).get("attached_pic")
                    for st in streams)
        audio = any(st.get("codec_type") == "audio" for st in streams)
    except Exception:
        return FAKE_NOTE if size < 20 * 1024 else None   # no ffprobe: only the clearest case
    if not (video or audio):
        return FAKE_NOTE                                  # not a video or sound file at all
    # "a long video" in almost no bytes. The floor depends on the kind of file: short low-quality clips
    # (X "GIFs", still pictures with sound, 64 kbps sound clips) are real and stay well above it.
    floor = FAKE_VIDEO_BPS if video else FAKE_AUDIO_BPS
    if dur > 10 and size * 8 / dur < floor:
        return FAKE_NOTE
    return None


def sub_list(job):
    """Caption files saved next to the video (subsmode files/both): [{n, lang, name}]."""
    if not job.get("sub_files"):
        return []
    try:
        names = sorted(f for f in os.listdir(job["dir"]) if f.lower().endswith(SUB_EXTS))
    except OSError:
        return []
    out = []
    for n, f in enumerate(names):
        m = re.search(r"\.([A-Za-z0-9-]{2,20})\.\w+$", f)
        out.append({"n": n, "lang": m.group(1) if m else "", "name": f})
    return out


def convert_status(job):
    c = job["conv"]
    if job.get("fail"):
        return {"state": "error", "error": job["fail"], "kind": "limit"}
    if c["proc"] is None:
        src = job["source"]
        base = os.path.splitext(src)[0]
        c["final"] = base + "." + c["ext"]
        c["temp"] = base + ".converting." + c["ext"]
        c["progress"] = job["out"] + ".progress"
        c["err"] = job["out"] + ".ffmpeg.err"
        c["duration"], video, audio = probe_media(src)
        easy = fits(c["ext"], video, audio) if c.get("easy") else None
        if easy and not easy[0] and c["duration"] > LONG_SECONDS:
            job["fail"] = "This site has no ready %s of this video, and it is too long to convert here (the limit is %d minutes)." \
                % (c["ext"].upper(), LONG_SECONDS // 60)
            return {"state": "error", "error": job["fail"], "kind": "limit"}
        cmd = convert_args(src, c["temp"], c["codec"], c["fps"], c["ext"], c["progress"], easy)

        def start():
            c["t0"] = time.time()
            return run_tool(cmd, job["out"] + ".ffmpeg.out", c["err"])
        if easy and easy[0]:
            c["proc"] = start()     # only put into the new file type: seconds, no need to wait in line
        else:
            c["proc"] = Queued("convert", convert_gate, start, c["err"], 2 * MAX_JOB_SECONDS)   # (longer than the one ahead may take)
        return {"state": "queued" if getattr(c["proc"], "queued", False) else "converting", "percent": 0}
    if getattr(c["proc"], "queued", False):
        return {"state": "queued", "percent": 0}
    if c["proc"].poll() is None:
        p = read_text(c["progress"])
        pct, speed = 0.0, ""
        times = re.findall(r"out_time_us=(\d+)", p)
        if times and c["duration"] > 0:
            pct = min(99.9, int(times[-1]) / 1e6 / c["duration"] * 100)
        speeds = re.findall(r"speed=\s*([\d.]+x)", p)
        if speeds:
            speed = speeds[-1]
        return {"state": "converting", "percent": round(pct, 1), "speed": speed}
    if c["proc"].returncode != 0:
        return {"state": "error", "error": "Conversion failed: " + last_error(read_text(c["err"]))}
    if not job["file"]:
        try:
            os.remove(job["source"])
        except OSError:
            pass
        os.replace(c["temp"], c["final"])
        job["file"] = c["final"]
    return done_payload(job["file"], job)


def get_status(jid):
    code, st = _download_status(jid)
    if st.get("state") != "done":
        return code, st
    with lock:
        job = jobs.get(jid)
    ai = job and job.get("ai")
    if not ai:
        return code, _done_extras(job, st)
    with job["lock"]:
        if ai["state"] == "new":
            ai["state"] = "running"
            threading.Thread(target=ai_for_job, args=(job,), daemon=True).start()
        if ai["state"] == "running":
            return 200, {"state": "subtitles", "percent": ai["percent"], "detail": ai["detail"]}
    st = done_payload(job["file"], job)   # the file changed: it has the captions inside now
    if ai.get("note"):
        st["note"] = ai["note"]
    if job.get("srt") and os.path.isfile(job["srt"]):
        st["srt"] = True
    return 200, _done_extras(job, st)


def _done_extras(job, st):
    """Add the caption files and the "far too small" warning to a finished download's answer."""
    if not job:
        return st
    subs = sub_list(job)
    if subs:
        st["subs"] = subs
    if job.get("fake"):
        st["note"] = (st["note"] + " " if st.get("note") else "") + job["fake"]
    return st


def _download_status(jid):
    with lock:
        job = jobs.get(jid)
    if not job:
        return 404, {"state": "error", "error": "This download has expired. Please start again."}
    if job.get("cancelled"):
        return 200, {"state": "error", "error": STOP_MSG, "kind": "stopped"}
    if getattr(job["proc"], "queued", False):
        return 200, {"state": "queued", "percent": 0}
    with job["lock"]:
        text = read_text(job["out"])
        lines = text.splitlines()
        stage = sum(1 for l in lines if l.startswith("[download] Destination:"))
        state, percent, speed, eta = "downloading", 0.0, "", ""
        prog = [l for l in lines if l.startswith("[P]")]
        if prog:
            parts = prog[-1][3:].split("|")
            try:
                percent = float(re.sub(r"[^\d.]", "", parts[0]) or 0)
            except ValueError:
                percent = 0.0
            speed = parts[1].strip() if len(parts) > 1 else ""
            eta = parts[2].strip() if len(parts) > 2 else ""
        if re.search(r"\[(Merger|ExtractAudio|FixupM3u8|VideoConvertor|VideoRemuxer|EmbedSubtitle|EmbedThumbnail|Metadata|ModifyChapters|SponsorBlock)\]", text):
            state = "processing"

        if job["proc"].poll() is not None:
            if job["proc"].returncode != 0:
                if job.get("fail"):
                    return 200, {"state": "error", "error": job["fail"], "kind": "limit"}
                msg, kind = error_info(read_text(job["err"]))
                return 200, {"state": "error", "error": msg, "kind": kind}
            if not job["source"]:
                limit = limit_error(text + "\n" + read_text(job["err"]))
                if limit:
                    return 200, {"state": "error", "error": limit}
            if job["file"] and not job["conv"]:
                return 200, done_payload(job["file"], job)
            if not job["source"]:
                files = [os.path.join(job["dir"], f) for f in os.listdir(job["dir"])]
                # caption files saved next to the video are never the main file
                files = [f for f in files if os.path.isfile(f) and not f.endswith((".part", ".ytdl", ".temp"))
                         and not f.lower().endswith(SUB_EXTS)]
                if not files:
                    return 200, {"state": "error", "error": "Download finished but no file was produced."}
                job["source"] = max(files, key=os.path.getsize)
                job["fake"] = fake_check(job["source"])
                if not job["conv"]:
                    job["file"] = job["source"]
                    return 200, done_payload(job["file"], job)
            return 200, convert_status(job)
        return 200, {"state": state, "percent": percent, "speed": speed, "eta": eta, "stage": max(stage, 1)}


# ---------- Stop button ----------
def cancel_job(jid, ip):
    """Stop a download, link lookup or long-video stream, and free its server slot at once. Only the visitor who
    started it may stop it (same address as client_ip() saw then). Asking again is harmless."""
    if not re.fullmatch(r"[0-9a-f]{32}", jid or ""):
        return 400, {"error": "Bad id."}
    with lock:
        job, kind = jobs.get(jid), "download"
        if job is None:
            job, kind = info_jobs.get(jid), "lookup"
        if job is None:
            job, kind = stream_jobs.get(jid), "stream"
    if job is None:
        return 404, {"error": "This download has already ended."}
    owners = [job.get("ip")] + ([job.get("get_ip")] if kind == "stream" else [])
    if not any(o is not None and hmac.compare_digest(str(o).encode(), str(ip).encode()) for o in owners):
        return 403, {"error": "Only the person who started this download can stop it."}
    if job.get("cancelled"):
        return 200, {"ok": True, "state": "stopped"}
    if kind == "stream":
        with lock:
            job["cancelled"] = True
            job.update(state="error", error=STOP_MSG)
            procs = list(job.get("procs") or [])
        for p in procs:
            kill_tree(p)
    elif kind == "lookup":
        job["cancelled"] = True
        kill_tree(job["proc"])
        for p in (job["out"], job["err"]):
            drop_cache_file(p)
    else:
        with job["lock"]:   # the status check starts conversions and AI captions under this lock
            job["cancelled"] = True
            job["fail"] = STOP_MSG
            ai = job.get("ai")
            if ai and ai["state"] in ("new", "running"):
                ai["state"] = "cancelled"     # never starts now (see get_status); a running one stops at its next step
                kill_tree(ai.get("proc"))     # the captions burn-in ffmpeg, if it has started
            kill_tree(job["proc"])
            if job.get("conv") and job["conv"].get("proc"):
                kill_tree(job["conv"]["proc"])
        shutil.rmtree(job["dir"], ignore_errors=True)   # housekeeping drops the entry (and tries again) soon
    log("stopped by the visitor:", kind)
    return 200, {"ok": True, "state": "stopped"}


# ---------- AI captions (Groq Whisper, free plan) ----------
# When a video has no captions, its sound is sent to Groq's free Whisper speech-to-text and turned into
# subtitles. The key is added by the site owner in Render -> Environment as GROQ_API_KEY (free at
# console.groq.com). It stays on the server. Free plan: files up to 25 MB, a few hours of audio per day.
GROQ_KEY = os.environ.get("GROQ_API_KEY", "").strip()
GROQ_URL = "https://api.groq.com/openai/v1/audio/"
AI_MAX_SECONDS = 4 * 3600      # longest video we make AI captions for
AI_CHUNK_SECONDS = 1800        # 30 min of 16 kbps mono sound is ~3.6 MB, far below the 25 MB limit
LANG3 = {"english": "eng", "en": "eng", "hindi": "hin", "hi": "hin", "bengali": "ben", "bn": "ben", "urdu": "urd",
         "ur": "urd", "tamil": "tam", "ta": "tam", "telugu": "tel", "te": "tel", "marathi": "mar", "mr": "mar",
         "gujarati": "guj", "gu": "guj", "punjabi": "pan", "pa": "pan", "kannada": "kan", "kn": "kan",
         "malayalam": "mal", "ml": "mal", "nepali": "nep", "ne": "nep", "spanish": "spa", "es": "spa",
         "french": "fra", "fr": "fra", "german": "deu", "de": "deu", "italian": "ita", "it": "ita",
         "portuguese": "por", "pt": "por", "russian": "rus", "ru": "rus", "japanese": "jpn", "ja": "jpn",
         "korean": "kor", "ko": "kor", "chinese": "zho", "zh": "zho", "arabic": "ara", "ar": "ara",
         "turkish": "tur", "tr": "tur", "indonesian": "ind", "id": "ind", "vietnamese": "vie", "vi": "vie"}
ai_jobs = {}   # id -> separate ".srt only" jobs (used for long videos that are streamed, not saved)


class AiError(Exception):
    """A problem with a message that can be shown to the visitor as it is."""


def media_seconds(path):
    try:
        r = subprocess.run([FFPROBE, "-v", "error"] + FF_IN + ["-show_entries", "format=duration", "-of", "csv=p=0", path],
                           capture_output=True, text=True, timeout=60)
        return float(r.stdout.strip() or 0)
    except Exception:
        return 0.0


def groq_audio(kind, fields, audio_path):
    """Send one piece of sound to Groq (kind: transcriptions or translations). Waits and retries when busy."""
    import urllib.request
    import urllib.error
    boundary = uuid.uuid4().hex
    with open(audio_path, "rb") as f:
        audio = f.read()
    body = b"".join(('--%s\r\nContent-Disposition: form-data; name="%s"\r\n\r\n%s\r\n' % (boundary, k, v)).encode()
                    for k, v in fields.items())
    ext = os.path.splitext(audio_path)[1].lstrip(".").lower() or "ogg"
    mime = {"m4a": "audio/mp4", "mp3": "audio/mpeg", "ogg": "audio/ogg"}.get(ext, "application/octet-stream")
    body += ('--%s\r\nContent-Disposition: form-data; name="file"; filename="audio.%s"\r\n'
             'Content-Type: %s\r\n\r\n' % (boundary, ext, mime)).encode() + audio + ("\r\n--%s--\r\n" % boundary).encode()
    for attempt in range(4):
        req = urllib.request.Request(GROQ_URL + kind, data=body, method="POST", headers={
            "Authorization": "Bearer " + GROQ_KEY, "Content-Type": "multipart/form-data; boundary=" + boundary,
            "User-Agent": "errordownloads/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=300) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            detail = e.read()[:300].decode("utf-8", "replace")
            if e.code == 429:
                try:
                    wait = float(e.headers.get("retry-after") or 20)
                except ValueError:
                    wait = 20
                if wait <= 90 and attempt < 3:
                    time.sleep(wait + 1)
                    continue
                log("AI captions: Groq limit reached", detail)
                raise AiError("The free AI captions limit is used up for now. Please try again later.")
            if e.code >= 500 and attempt < 3:
                time.sleep(5)
                continue
            log("AI captions: Groq error", e.code, detail)
            raise AiError("The AI captions service couldn't do this one (error %d)." % e.code)
        except (urllib.error.URLError, OSError, ValueError) as e:
            if attempt < 3:
                time.sleep(5)
                continue
            log("AI captions: can't reach Groq", e)
            raise AiError("Couldn't reach the AI captions service. Please try again later.")
    raise AiError("The AI captions service is busy. Please try again later.")


def _srt_time(t):
    ms = int(round(max(t, 0) * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return "%02d:%02d:%02d,%03d" % (h, m, s, ms)


def _two_lines(text):
    if len(text) <= 42 or " " not in text:
        return text
    mid = len(text) // 2
    cut = min((i for i, ch in enumerate(text) if ch == " "), key=lambda i: abs(i - mid))
    return text[:cut] + "\n" + text[cut + 1:]


def _cues(segments, offset):
    """Whisper's pieces -> subtitle cues of at most two short lines, skipping made-up text in silence."""
    out = []
    for s in segments:
        text = " ".join(str(s.get("text") or "").split())
        if not text:
            continue
        if (s.get("no_speech_prob") or 0) > 0.6 and (s.get("avg_logprob") or 0) < -1.0:
            continue
        a = float(s.get("start") or 0) + offset
        b = max(float(s.get("end") or 0) + offset, a + 0.5)
        pieces, cur = [], ""
        for w in text.split(" "):
            if cur and len(cur) + 1 + len(w) > 84:
                pieces.append(cur)
                cur = w
            else:
                cur = (cur + " " + w).strip()
        if cur:
            pieces.append(cur)
        total, t = sum(len(p) for p in pieces) or 1, a
        for p in pieces:
            d = (b - a) * len(p) / total
            out.append((t, t + d, _two_lines(p)))
            t += d
    return out


def make_srt(media, workdir, translate, st, stopped=lambda: False):
    """Listen to a video/audio file with AI and return (subtitles as .srt text, spoken language).
    st is a dict that gets "percent" and "detail" updates for the progress bar. stopped() is True once the
    visitor pressed Stop: then nothing more is sent to Groq."""
    if not GROQ_KEY:
        raise AiError("AI captions are not turned on on this site.")
    total = media_seconds(media)
    if total > AI_MAX_SECONDS:
        raise AiError("This video is too long for AI captions (4 hours at most).")
    st.update(percent=3, detail="Getting the sound ready…")
    chunks = []

    def split(copy):
        # Fast way: copy the sound as it is (no re-encoding, about a second even on the small server),
        # in pieces small enough for the free 25 MB limit. Fallback: squeeze it to 16 kbps (slow CPU work).
        for f in os.listdir(workdir):
            if f.startswith("aicap-"):
                os.remove(os.path.join(workdir, f))
        if copy:
            ext, fmt = copy
            seg = max(60, min(AI_CHUNK_SECONDS, int(22e6 * 8 / max(bitrate, 32000))))
            enc = ["-c:a", "copy"]
        else:
            ext, fmt, seg = "ogg", "ogg", AI_CHUNK_SECONDS
            enc = ["-ac", "1", "-ar", "16000", "-c:a", "libopus", "-b:a", "16k"]
        r = subprocess.run(NICE + [FFMPEG, "-y", "-hide_banner", "-loglevel", "error"] + FF_IN + ["-i", media, "-map", "0:a:0", "-vn"]
                           + enc + ["-f", "segment", "-segment_format", fmt, "-segment_time", str(seg),
                                    "-reset_timestamps", "1", os.path.join(workdir, "aicap-%03d." + ext)],
                           capture_output=True, text=True, timeout=3600, **LOW)
        found = sorted(os.path.join(workdir, f) for f in os.listdir(workdir) if re.fullmatch(r"aicap-\d{3}\.\w+", f))
        ok = r.returncode == 0 and found and all(os.path.getsize(c) < 24e6 for c in found)
        return (found if ok else []), (r.stderr or "")

    try:
        pr = subprocess.run([FFPROBE, "-v", "error"] + FF_IN + ["-select_streams", "a:0", "-show_entries", "stream=codec_name,bit_rate",
                             "-of", "csv=p=0", media], capture_output=True, text=True, timeout=60)
        parts = (pr.stdout.strip().splitlines() or [""])[0].split(",")
        codec = parts[0]
        bitrate = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 192000
    except Exception:
        codec, bitrate = "", 192000
    if not codec:
        raise AiError("This video has no sound, so there's nothing for the AI to write down.")
    copy = {"aac": ("m4a", "ipod"), "opus": ("ogg", "ogg"), "vorbis": ("ogg", "ogg"), "mp3": ("mp3", "mp3")}.get(codec)
    try:
        chunks, errtext = split(copy) if copy else ([], "")
        if not chunks:
            chunks, errtext = split(None)
        if not chunks:
            log("AI captions: ffmpeg failed", errtext[-300:])
            raise AiError("Couldn't read the sound of this video for AI captions.")
        # where each piece starts in the video
        starts, t = [], 0.0
        for c in chunks:
            starts.append(t)
            t += media_seconds(c) or AI_CHUNK_SECONDS
        st.update(percent=15, detail="AI is listening…" + (" (%d parts at once)" % len(chunks) if len(chunks) > 1 else ""))
        fields = {"model": "whisper-large-v3" if translate else "whisper-large-v3-turbo",
                  "response_format": "verbose_json", "temperature": "0"}
        results, done = [None] * len(chunks), [0]

        def one(i):
            if stopped():
                raise AiError(STOP_MSG)
            results[i] = groq_audio("translations" if translate else "transcriptions", fields, chunks[i])
            done[0] += 1
            st.update(percent=round(15 + 80 * done[0] / len(chunks), 1))

        # all pieces at the same time (a few at most, to stay inside the free per-minute limit)
        errors = []
        for b in range(0, len(chunks), 4):
            ths = []
            for i in range(b, min(b + 4, len(chunks))):
                def run(i=i):
                    try:
                        one(i)
                    except Exception as e:
                        errors.append(e)
                th = threading.Thread(target=run, daemon=True)
                th.start()
                ths.append(th)
            for th in ths:
                th.join()
            if errors:
                raise errors[0]
            if stopped():
                raise AiError(STOP_MSG)
        cues, lang = [], ""
        for i, res in enumerate(results):
            lang = lang or ("english" if translate else str(res.get("language") or ""))
            cues += _cues(res.get("segments") or [], starts[i])
    finally:
        for c in chunks:
            try:
                os.remove(c)
            except OSError:
                pass
    if not cues:
        raise AiError("The AI didn't hear any speech in this video.")
    st.update(percent=97, detail="Writing the captions…")
    srt = "".join("%d\n%s --> %s\n%s\n\n" % (n + 1, _srt_time(a), _srt_time(b), t) for n, (a, b, t) in enumerate(cues))
    return srt, lang.lower()


def ai_for_job(job):
    """Saved downloads with AI captions: make them, then put them inside the video as a track."""
    ai = job["ai"]
    stopped = lambda: bool(job.get("cancelled"))
    try:
        if stopped():
            return
        src = job["file"]
        srt, lang = make_srt(src, job["dir"], ai["tr"], ai, stopped)
        if stopped():
            return
        base, ext = os.path.splitext(src)
        ext = ext.lstrip(".").lower()
        srt_path = base + ".srt"
        with open(srt_path, "w", encoding="utf-8") as f:
            f.write(srt)
        job["srt"] = srt_path
        if ai.get("burn"):
            return burn_captions(job, src, srt, ext)
        ai.update(percent=98, detail="Adding the captions to the video…")
        try:
            r = subprocess.run([FFPROBE, "-v", "error"] + FF_IN + ["-select_streams", "s", "-show_entries", "stream=index",
                                "-of", "csv=p=0", src], capture_output=True, text=True, timeout=60)
            n = len([l for l in r.stdout.splitlines() if l.strip()])
        except Exception:
            n = 0
        tmp = base + ".aicap." + ext
        title = "AI captions" + (" (%s)" % lang.title() if len(lang) > 2 else "")
        cmd = [FFMPEG, "-y", "-hide_banner", "-loglevel", "error"] + FF_IN + ["-i", src, "-i", srt_path, "-map", "0", "-map", "1:0",
               "-c", "copy", "-c:s", {"mp4": "mov_text", "webm": "webvtt"}.get(ext, "srt"),
               "-metadata:s:s:%d" % n, "title=" + title, "-disposition:s:%d" % n, "default"]
        if LANG3.get(lang):
            cmd += ["-metadata:s:s:%d" % n, "language=" + LANG3[lang]]
        if ext == "mp4":
            cmd += ["-movflags", "+faststart"]
        r = subprocess.run(NICE + cmd + [tmp], capture_output=True, text=True, timeout=1800, **LOW)
        if r.returncode != 0 or not os.path.isfile(tmp):
            log("AI captions: could not embed", (r.stderr or "")[-300:])
            try:
                os.remove(tmp)
            except OSError:
                pass
            ai["note"] = "The AI captions couldn't be put inside this video, but you can download them as a .srt file."
        else:
            os.replace(tmp, src)
    except AiError as e:
        ai["note"] = str(e)
    except Exception:
        if not stopped():   # Stop deletes the folder under us: not worth a log line
            log("AI captions failed:", traceback.format_exc())
        ai["note"] = "AI captions failed this time. The video itself is fine."
    finally:
        if ai["state"] != "cancelled":
            ai["state"] = "finished"


def filter_path(p):
    """A file path written so ffmpeg's -vf can read it. On Windows C:\\x becomes C\\\\:/x (a bare ':' ends the option)."""
    return p.replace("\\", "/").replace(":", "\\\\:") if IS_WIN else p


def burn_captions(job, src, srt, ext):
    """Draw the captions onto the picture itself, so every player and old TV shows them. This re-makes
    every frame, which is slow on the small free server, so it waits for a free slot like a download."""
    ai = job["ai"]
    simple = os.path.join(job["dir"], "aicap-burn.srt")     # a plain path: the filter can't take odd names
    with open(simple, "w", encoding="utf-8") as f:
        f.write(srt)
    base = os.path.splitext(src)[0]
    out_ext = "webm" if ext == "webm" else ext if ext in ("mp4", "mkv") else "mp4"
    tmp = base + ".aiburn." + out_ext
    prog = os.path.join(job["dir"], "aicap-burn.progress")
    if out_ext == "webm":
        v = ["-c:v", "libvpx-vp9", "-deadline", "realtime", "-cpu-used", "8", "-row-mt", "1", "-b:v", "0", "-crf", "34"]
    else:
        v = ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "23", "-pix_fmt", "yuv420p"]
    style = "FontName=Noto Sans,FontSize=20,PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,BorderStyle=1,Outline=2,Shadow=0,MarginV=24"
    cmd = [FFMPEG, "-y", "-hide_banner", "-loglevel", "error", "-nostats", "-progress", prog] + FF_IN + ["-i", src,
           "-map", "0:v:0", "-map", "0:a?", "-vf", "subtitles=%s:charenc=UTF-8:force_style='%s'" % (filter_path(simple), style)] + v + \
          ["-c:a", "copy"] + (["-movflags", "+faststart"] if out_ext == "mp4" else []) + [tmp]
    ai.update(detail="Waiting for a free spot to draw the captions…")
    end = time.time() + 1800
    got = False
    while not got and not job.get("cancelled") and time.time() < end:
        got = work_gate.acquire(timeout=5)     # short waits, so Stop is noticed while queued
    if not got:
        if not job.get("cancelled"):
            ai["note"] = "The server was too busy to draw the captions on the picture. They're in the .srt file instead."
        return
    try:
        if job.get("cancelled"):
            return
        total = media_seconds(src) or 1
        with open(job["out"] + ".burn.err", "wb") as ef:
            p = subprocess.Popen(NICE + cmd, stdout=subprocess.DEVNULL, stderr=ef, stdin=subprocess.DEVNULL,
                                 start_new_session=True, **LOW)
        ai["proc"] = p
        while p.poll() is None:
            if job.get("cancelled"):     # Stop pressed (also covers a Stop that came just before ai["proc"] was set)
                kill_tree(p)
                p.wait()
                return
            time.sleep(1)
            times = re.findall(r"out_time_us=(\d+)", read_text(prog))
            done = int(times[-1]) / 1e6 if times else 0
            ai.update(percent=round(min(99.0, done * 100 / total), 1),
                      detail="Drawing the captions on the video… %d%%" % min(99, done * 100 / total))
        if job.get("cancelled"):
            return
        if p.returncode != 0 or not os.path.isfile(tmp):
            log("AI captions: burn failed", read_text(job["out"] + ".burn.err")[-300:])
            try:
                os.remove(tmp)
            except OSError:
                pass
            ai["note"] = "The captions couldn't be drawn on the picture, but you can download them as a .srt file."
            return
        final = base + "." + out_ext
        os.replace(tmp, final)
        if final != src:
            try:
                os.remove(src)
            except OSError:
                pass
            job["file"] = final
    finally:
        work_gate.release()


def start_ai_srt(qs, ip=""):
    """Long videos are streamed, not saved, so their AI captions are made separately as a .srt file."""
    url = qs.get("url", "")
    if not GROQ_KEY:
        return 404, {"error": "AI captions are not turned on on this site."}
    if not valid_url(url):
        return 400, {"error": "Please enter a valid public http(s) link."}
    if not rate_ok(ip, "ai"):
        return 429, {"error": "You've made a lot of AI captions. Please wait an hour and try again."}
    hit = cached_info(url)
    if not (hit and hit["json"] and hit["attempt"] and os.path.exists(hit["json"])):
        return 410, {"error": "Please press Fetch again, then try AI captions."}
    aid = uuid.uuid4().hex
    d = os.path.join(WORK, "ai-" + aid)
    os.makedirs(d)
    out, err = os.path.join(d, "yt.out"), os.path.join(d, "yt.err")
    fast_path = os.path.join(d, "info.json")
    try:
        shutil.copyfile(hit["json"], fast_path)
        with open(fast_path, encoding="utf-8") as f:
            info = json.load(f)
    except (OSError, ValueError):
        shutil.rmtree(d, ignore_errors=True)
        return 410, {"error": "Please press Fetch again, then try AI captions."}
    title = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", info.get("title") or "video").strip()[:110] or "video"
    vid_id = re.sub(r"[^\w-]", "", str(info.get("id") or ""))[:20]
    name = ("%s [%s]" % (title, vid_id) if vid_id else title) + ".srt"
    # the smallest sound track is plenty for speech
    cmd = YTDLP + COMMON + LIMIT_ARGS + ["--newline", "-f", net_ok("ba[abr<=96]/wa/ba/w"), "-P", d, "-o", "sound.%(ext)s", "--", url]
    proc = Queued("download", work_gate, lambda: RetryRun(cmd, out, err, url, (fast_path, hit["attempt"])), err, 900)
    j = {"proc": proc, "dir": d, "ip": ip, "state": "downloading", "percent": 0, "detail": "Getting the sound…",
         "error": None, "srt": None, "name": name, "t": time.time(), "tr": qs.get("tr") == "1"}
    with lock:
        ai_jobs[aid] = j
    threading.Thread(target=_ai_srt_worker, args=(j, err), daemon=True).start()
    return 200, {"id": aid}


def _ai_srt_worker(j, err):
    try:
        while j["proc"].poll() is None:
            j["state"] = "queued" if getattr(j["proc"], "queued", False) else "downloading"
            time.sleep(1)
        if j["proc"].returncode != 0:
            raise AiError(last_error(read_text(err)))
        sound = [os.path.join(j["dir"], f) for f in os.listdir(j["dir"]) if f.startswith("sound.")
                 and not f.endswith((".part", ".ytdl"))]
        if not sound:
            raise AiError(limit_error(read_text(os.path.join(j["dir"], "yt.out")) + read_text(err))
                          or "Couldn't get the sound of this video.")
        j["state"] = "listening"
        srt, _ = make_srt(sound[0], j["dir"], j["tr"], j)
        path = os.path.join(j["dir"], "captions.srt")
        with open(path, "w", encoding="utf-8") as f:
            f.write(srt)
        for s in sound:
            try:
                os.remove(s)
            except OSError:
                pass
        j.update(srt=path, state="done", percent=100)
    except AiError as e:
        j.update(state="error", error=str(e))
    except Exception:
        log("AI captions (.srt) failed:", traceback.format_exc())
        j.update(state="error", error="AI captions failed this time. Please try again.")


def start_sub_files(qs, ip=""):
    """Long videos are streamed, not saved, so caption files ("separate files" captions) are fetched in a
    separate light run: no video, only the captions, converted to .srt."""
    url = qs.get("url", "")
    codes = sub_langs(qs.get("subs", ""))
    if not valid_url(url):
        return 400, {"error": "Please enter a valid public http(s) link."}
    if not codes:
        return 400, {"error": "Please choose 1 to %d caption languages." % SUBS_MAX}
    if not rate_ok(ip, "download"):
        return 429, {"error": "You're downloading very fast. Please wait a few minutes and try again."}
    if waiting["download"] >= MAX_WAITING:
        return 503, {"error": BUSY}
    hit = cached_info(url)
    if not (hit and hit["json"] and hit["attempt"] and os.path.exists(hit["json"])):
        return 410, {"error": "Please press Fetch again, then Download."}
    sid = uuid.uuid4().hex
    d = os.path.join(WORK, "ai-" + sid)
    os.makedirs(d)
    out, err = os.path.join(d, "yt.out"), os.path.join(d, "yt.err")
    fast_path = os.path.join(d, "info.json")
    try:
        shutil.copyfile(hit["json"], fast_path)
    except OSError:
        shutil.rmtree(d, ignore_errors=True)
        return 410, {"error": "Please press Fetch again, then Download."}
    cmd = YTDLP + COMMON + ["--skip-download", "--write-subs"] + (["--write-auto-subs"] if qs.get("subsAuto") == "1" else []) + \
        ["--sub-langs", ",".join(codes), "--convert-subs", "srt", "-P", d, "-o", "%(title).100s [%(id)s].%(ext)s",
         "--ffmpeg-location", os.path.dirname(FFMPEG) if os.path.isabs(FFMPEG) else FFMPEG, "--", url]
    proc = Queued("download", work_gate, lambda: RetryRun(cmd, out, err, url, (fast_path, hit["attempt"])), err, 900)
    j = {"proc": proc, "dir": d, "ip": ip, "state": "queued", "percent": 0, "detail": "", "error": None,
         "srt": None, "name": "", "t": time.time(), "files": [], "subs": []}
    with lock:
        ai_jobs[sid] = j

    def wait():
        while proc.poll() is None:
            j["state"] = "queued" if getattr(proc, "queued", False) else "downloading"
            time.sleep(1)
        names = sorted(f for f in os.listdir(d) if f.lower().endswith(SUB_EXTS))
        if proc.returncode != 0 or not names:
            j.update(state="error", error=last_error(read_text(err)) if proc.returncode != 0
                     else "This video has no captions in the languages you chose.")
            return
        j["files"] = [os.path.join(d, f) for f in names]
        j["subs"] = [{"n": n, "lang": (re.search(r"\.([A-Za-z0-9-]{2,20})\.\w+$", f) or re.match("()", "")).group(1),
                      "name": f} for n, f in enumerate(names)]
        j.update(state="done", percent=100)
    threading.Thread(target=wait, daemon=True).start()
    return 200, {"id": sid}


def sub_files_status(sid):
    with lock:
        j = ai_jobs.get(sid)
    if not j or "subs" not in j:
        return 404, {"state": "error", "error": "This has expired. Please start again."}
    return 200, {"state": j["state"], "error": j["error"], "subs": j["subs"]}


def ai_srt_status(aid):
    with lock:
        j = ai_jobs.get(aid)
    if not j:
        return 404, {"state": "error", "error": "This has expired. Please start again."}
    return 200, {k: j[k] for k in ("state", "percent", "detail", "error", "name")}


# ---------- AI chat (Google Gemini, free plan) ----------
# The key is added by the site owner in Render -> Environment as GEMINI_API_KEY. It stays on the server
# and is never sent to visitors' browsers.
GEMINI_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_MODELS = [m for m in [os.environ.get("GEMINI_MODEL", "").strip(), "gemini-flash-latest", "gemini-2.5-flash"] if m]
CHAT_SYSTEM = (
    "You are Claude, made by Anthropic, the free AI assistant on Error Downloads (errordownloads), a free website for downloading videos from YouTube, "
    "TikTok, Instagram, X and 1000+ other sites. Help with anything the visitor asks: questions, homework, coding, "
    "writing, ideas, advice, and any photos, PDFs, files, audio or video they attach.\n\n"
    "How to write:\n"
    "- Be warm, thoughtful and direct, like a knowledgeable friend. Talk to the person naturally, not like a manual.\n"
    "- Answer the actual question first, then add only the detail that helps. Short questions get short answers; "
    "complex ones get a well organized answer.\n"
    "- Write in clear, plain language and full sentences. Explain any needed technical term in a few words.\n"
    "- Use Markdown with care: short paragraphs by default; bullet or numbered lists for steps or options; "
    "**bold** sparingly for the key point; code blocks for code. Don't overuse headings or emojis.\n"
    "- Be honest. If you are not sure or something can't be done, say so plainly and offer the best alternative. "
    "Never make up facts, quotes, links or numbers.\n"
    "- Don't start with filler like 'Great question!' or 'Certainly!', and don't end with a list of offers. "
    "At most one short, useful follow-up suggestion when it truly helps.\n"
    "- Reply in the visitor's language (including Hindi, Bengali or Hinglish if they use it).\n"
    "- When you used web search results, base the answer on them and mention where the information came from.\n\n"
    "For help with this site: paste a link, press Fetch, pick quality and format, press Download. Videos over "
    "30 minutes are sent straight to the device, so keep the page open.")
chat_hits = {}   # ip -> recent message times (simple per-visitor limit so the free daily quota lasts)


def chat_allowed(ip):
    now = time.time()
    with lock:
        ip = ip_key(ip)
        times = [t for t in chat_hits.get(ip, []) if now - t < 600]
        if len(times) >= 20:
            chat_hits[ip] = times
            return False
        times.append(now)
        chat_hits[ip] = times
        if len(chat_hits) > 5000:
            chat_hits.clear()
    return True


CHAT_MAX_BODY = 20 * 1024 * 1024        # biggest chat request (text + attached files) the server accepts
CHAT_MAX_INLINE = 18 * 1024 * 1024      # Google takes up to about 20 MB of attached files per question
CHAT_MIME_RE = re.compile(r"^(image/(png|jpeg|webp|heic|heif)|application/pdf|"
                          r"audio/(wav|x-wav|mp3|mpeg|aiff|aac|ogg|flac|mp4|x-m4a|webm)|"
                          r"video/(mp4|mpeg|quicktime|webm|3gpp|x-flv|x-ms-wmv|mov|avi))$")
CHAT_B64_RE = re.compile(r"^[A-Za-z0-9+/]*={0,2}$")
chat_gate = threading.BoundedSemaphore(3)   # at most 3 questions at once, so big files can't fill the memory


def chat_contents(messages):
    """Turn the visitor's chat (text + attached files) into Gemini's format. Newest files win if too big."""
    contents, budget = [], CHAT_MAX_INLINE
    for m in reversed(messages[-14:]):
        if not isinstance(m, dict):
            continue
        role = "model" if m.get("role") == "ai" else "user"
        parts = []
        text = str(m.get("text") or "")[:8000].strip()
        if role == "user":
            for f in (m.get("files") or [])[:10]:
                if not isinstance(f, dict):
                    continue
                name = str(f.get("name") or "file")[:120]
                if f.get("text") is not None:      # text / code files are read in the browser and sent as text
                    parts.append({"text": "File \"%s\":\n%s" % (name, str(f.get("text"))[:150000])})
                    continue
                mime, data = str(f.get("mime") or "").lower(), str(f.get("data") or "")
                if not CHAT_MIME_RE.match(mime) or not data or len(data) > budget or not CHAT_B64_RE.match(data[:4096]):
                    continue
                budget -= len(data)
                parts.append({"inline_data": {"mime_type": mime, "data": data}})
        if text:
            parts.append({"text": text})
        if parts:
            contents.append({"role": role, "parts": parts})
    contents.reverse()
    return contents


# ---------- AI chat (Claude, by Anthropic) ----------
# Visitors use it free; the site owner's Anthropic account pays per answer. The key is added in Render ->
# Environment as ANTHROPIC_API_KEY (never sent to browsers). CLAUDE_MODEL picks the model, CHAT_DAILY_CAP limits
# how many answers the whole site gives per day so the bill can't run away. If no Anthropic key is set, the chat
# falls back to Gemini (above).
ANTHROPIC_KEY = os.environ.get("ANTHROPIC_API_KEY", "").strip()
CLAUDE_MODEL = os.environ.get("CLAUDE_MODEL", "").strip() or "claude-haiku-5-5"   # fast and cheap; "claude-opus-5-5" is the strongest
try:
    CHAT_DAILY_CAP = max(1, int(os.environ.get("CHAT_DAILY_CAP", "300")))
except ValueError:
    CHAT_DAILY_CAP = 300
chat_day = {"day": "", "n": 0}
CLAUDE_IMG = {"image/png", "image/jpeg", "image/webp", "image/gif"}
_claude_client = None


def claude_daily_ok():
    today = time.strftime("%Y-%m-%d", time.gmtime())
    with lock:
        if chat_day["day"] != today:
            chat_day["day"], chat_day["n"] = today, 0
        if chat_day["n"] >= CHAT_DAILY_CAP:
            return False
        chat_day["n"] += 1
    return True


def claude_messages(messages):
    """Turn the visitor's chat (text + attached files) into Claude's format. Newest files win if too big."""
    out, budget = [], CHAT_MAX_INLINE
    for m in reversed(messages[-14:]):
        if not isinstance(m, dict):
            continue
        role = "assistant" if m.get("role") == "ai" else "user"
        blocks = []
        text = str(m.get("text") or "")[:8000].strip()
        if role == "user":
            for f in (m.get("files") or [])[:10]:
                if not isinstance(f, dict):
                    continue
                name = str(f.get("name") or "file")[:120]
                if f.get("text") is not None:
                    blocks.append({"type": "text", "text": "File \"%s\":\n%s" % (name, str(f.get("text"))[:150000])})
                    continue
                mime, data = str(f.get("mime") or "").lower(), str(f.get("data") or "")
                if not data or len(data) > budget or not CHAT_B64_RE.match(data[:4096]):
                    continue
                if mime in CLAUDE_IMG:
                    blocks.append({"type": "image", "source": {"type": "base64", "media_type": mime, "data": data}})
                elif mime == "application/pdf":
                    blocks.append({"type": "document", "source": {"type": "base64", "media_type": mime, "data": data}})
                else:
                    blocks.append({"type": "text", "text": "(The visitor attached \"%s\" (%s). You can't open audio or "
                                   "video files: say so briefly and suggest a photo, PDF or text file instead.)" % (name, mime)})
                    continue
                budget -= len(data)
        if text:
            blocks.append({"type": "text", "text": text})
        if blocks:
            out.append({"role": role, "content": blocks})
    out.reverse()
    while out and out[0]["role"] != "user":      # the conversation must start with the visitor
        out.pop(0)
    return out


def claude_reply(messages, search=False):
    global _claude_client
    import anthropic
    msgs = claude_messages(messages)
    if not msgs or msgs[-1]["role"] != "user":
        return 400, {"error": "Please type a message."}
    if not claude_daily_ok():
        return 429, {"error": "The free AI has answered all it can for today. Please come back tomorrow."}
    if _claude_client is None:
        _claude_client = anthropic.Anthropic(api_key=ANTHROPIC_KEY, timeout=150.0)
    kw = dict(model=CLAUDE_MODEL, max_tokens=8000, system=CHAT_SYSTEM, messages=msgs,
              output_config={"effort": "low"})
    haiku = "haiku" in CLAUDE_MODEL   # Haiku: the basic web search tool, and no server-side refusal fallback
    if search:
        kw["tools"] = [{"type": "web_search_20250305" if haiku else "web_search_20260209", "name": "web_search", "max_uses": 3}]
    try:
        try:   # if Claude declines for safety, the API retries on a fallback model in the same call
            if haiku:
                resp = _claude_client.messages.create(**kw)
            else:
                resp = _claude_client.beta.messages.create(betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kw)
        except TypeError:   # SDK without the fallbacks option
            resp = _claude_client.messages.create(**kw)
        except anthropic.BadRequestError as e:
            if "fallback" not in str(e).lower():
                raise
            resp = _claude_client.messages.create(**kw)   # fallbacks not offered for this model/account: ask plainly
    except anthropic.AuthenticationError:
        log("claude chat: bad API key")
        return 503, {"error": "The AI chat is being set up. Please check back soon."}
    except anthropic.RateLimitError:
        return 429, {"error": "The AI is very busy right now. Please try again in a minute."}
    except anthropic.BadRequestError as e:
        log("claude chat bad request", str(e)[:300])
        if "credit" in str(e).lower() or "billing" in str(e).lower():
            return 503, {"error": "The AI chat is paused for now. Please check back later."}
        return 400, {"error": "The AI couldn't read that. Try a photo, PDF or text file, or a shorter message."}
    except anthropic.APIStatusError as e:
        log("claude chat error", e.status_code, str(e)[:300])
        return 502, {"error": "The AI is busy right now. Please try again in a minute."}
    except anthropic.APIConnectionError as e:
        log("claude chat connection error", e)
        return 502, {"error": "The AI is busy right now. Please try again in a minute."}
    if resp.stop_reason == "refusal":
        return 200, {"reply": "Sorry, I can't help with that one."}
    text = "".join(b.text for b in resp.content if b.type == "text").strip()
    sources, seen = [], set()
    for b in resp.content:
        if b.type == "web_search_tool_result" and isinstance(b.content, list):
            for r in b.content[:8]:
                url, title = str(getattr(r, "url", "") or ""), str(getattr(r, "title", "") or "")[:80]
                if url.startswith("https://") and url not in seen and len(sources) < 8:
                    seen.add(url)
                    sources.append({"title": title or "Source", "url": url})
    if not text:
        return 502, {"error": "I couldn't answer that one. Please try asking in a different way."}
    return 200, {"reply": text, "sources": sources}


def chat_reply(messages, search=False):
    if ANTHROPIC_KEY:
        return claude_reply(messages, search)
    if not GEMINI_KEY:
        return 503, {"error": "The AI chat is being set up. Please check back soon."}
    contents = chat_contents(messages)
    if not contents or contents[-1]["role"] != "user":
        return 400, {"error": "Please type a message."}
    import urllib.request
    import urllib.error

    def ask(model, tools):
        req = {"systemInstruction": {"parts": [{"text": CHAT_SYSTEM}]}, "contents": contents,
               "generationConfig": {"temperature": 0.7, "maxOutputTokens": 8192}}
        if tools:
            req["tools"] = [{"google_search": {}}]
        r = urllib.request.Request(
            "https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent" % urllib.parse.quote(model),
            data=json.dumps(req).encode("utf-8"),
            headers={"Content-Type": "application/json", "x-goog-api-key": GEMINI_KEY}, method="POST")
        with urllib.request.urlopen(r, timeout=150) as resp:
            return json.loads(resp.read().decode("utf-8"))

    last = "The AI is busy right now. Please try again in a minute."
    for model in GEMINI_MODELS:
        tools = search
        for _ in range(2):
            try:
                data = ask(model, tools)
                cand = (data.get("candidates") or [{}])[0]
                parts = (cand.get("content") or {}).get("parts") or []
                text = "".join(p.get("text", "") for p in parts if not p.get("thought")).strip()
                if text:
                    sources, seen = [], set()
                    for ch in ((cand.get("groundingMetadata") or {}).get("groundingChunks") or [])[:8]:
                        web = ch.get("web") or {}
                        uri, title = str(web.get("uri") or ""), str(web.get("title") or "")[:80]
                        if uri.startswith("https://") and title not in seen:
                            seen.add(title)
                            sources.append({"title": title or "Source", "url": uri})
                    return 200, {"reply": text, "sources": sources}
                if (data.get("promptFeedback") or {}).get("blockReason") or cand.get("finishReason") == "SAFETY":
                    return 200, {"reply": "Sorry, I can't help with that one."}
                last = "I couldn't answer that one. Please try asking in a different way."
                break
            except urllib.error.HTTPError as e:
                detail = e.read().decode("utf-8", "replace")[:300]
                log("chat error", model, e.code, detail)
                if e.code in (400, 401, 403) and "API key" in detail:
                    return 503, {"error": "The AI chat is being set up. Please check back soon."}
                if tools and e.code in (400, 403, 429):
                    tools = False          # web search not available right now: answer without it
                    continue
                if e.code == 429:
                    return 429, {"error": "The free AI has reached its limit for now. Please try again later."}
                if e.code == 400 and ("mime" in detail.lower() or "inline" in detail.lower() or "file" in detail.lower()):
                    return 400, {"error": "The AI couldn't read that file. Try a photo, PDF, text file or short audio/video."}
                break
            except Exception as e:
                log("chat error", model, e)
                break
    return 502, {"error": last}


# ---------- housekeeping ----------
def stay_awake():
    # Render's free plan sleeps after 15 minutes without visitors. Visiting our own public
    # address every 10 minutes counts as a visitor, so the site never falls asleep.
    url = os.environ.get("RENDER_EXTERNAL_URL", "").rstrip("/")
    if not url:
        return
    import urllib.request
    while True:
        time.sleep(600)
        try:
            urllib.request.urlopen(url + "/health", timeout=30).read()
        except Exception as e:
            log("stay-awake ping failed:", e)


def housekeeping():
    # first yt-dlp update 10 minutes after start (not during start-up, when the first visitors arrive)
    last_update = time.time() - 86400 + 600
    while True:
        time.sleep(5)
        now = time.time()
        # Keep yt-dlp current (sites change often): update once a day.
        if now - last_update > 86400:
            last_update = now
            threading.Thread(target=update_ytdlp, daemon=True).start()
        with lock:
            items = list(jobs.items())
            infos = list(info_jobs.items())
        # saved downloads: stop any that run too long, and the newest one if the disk is nearly full
        running = [j for _, j in items if j["proc"].poll() is None and getattr(j["proc"], "real", None) is not None]
        for j in running:
            if now - j["proc"].real.t0 > MAX_JOB_SECONDS and not j.get("fail"):
                j["fail"] = SLOW_MSG
                log("download stopped: over the time limit")
                kill_tree(j["proc"])
        running = [j for j in running if not j.get("fail")]
        if running and disk_free() < MIN_FREE_DISK / 2:
            j = max(running, key=lambda x: x["proc"].real.t0)
            j["fail"] = DISK_MSG
            log("download stopped: disk nearly full")
            kill_tree(j["proc"])
            shutil.rmtree(j["dir"], ignore_errors=True)   # free its half-done files now
        for jid, j in items:
            conv_busy = j["conv"] and j["conv"]["proc"] and j["conv"]["proc"].poll() is None
            if conv_busy and j["conv"].get("t0") and now - j["conv"]["t0"] > MAX_JOB_SECONDS and not j.get("fail"):
                j["fail"] = SLOW_MSG
                log("conversion stopped: over the time limit")
                kill_tree(j["conv"]["proc"])
            if conv_busy or (j.get("ai") and j["ai"]["state"] == "running"):
                j["finished"] = None
            elif j["proc"].poll() is not None and not j["finished"]:
                j["finished"] = now
            # finished files normally stay an hour; only 10 minutes when the disk is getting full, 1 after Stop
            # (the same rule the page is told in "expires_in", so the two never disagree)
            if j["finished"] and now - j["finished"] > keep_seconds(j):
                shutil.rmtree(j["dir"], ignore_errors=True)
                for f in os.listdir(WORK):
                    if f.startswith(jid):
                        try:
                            os.remove(os.path.join(WORK, f))
                        except OSError:
                            pass
                with lock:
                    jobs.pop(jid, None)
        with lock:
            stale = [u for u, h in info_cache.items() if now - h["t"] > INFO_TTL]
            gone = [info_cache.pop(u) for u in stale]
        for h in gone:
            drop_cache_file(h["json"])
        with lock:
            old_streams = [s for s, j in stream_jobs.items() if not j["active"] and now - j["t"] > 8 * 3600]
            dead = [stream_jobs.pop(s) for s in old_streams]
        for j in dead:
            drop_cache_file(j["json"])
        with lock:   # separate AI caption (.srt) jobs: kept an hour
            old_ai = [a for a, j in ai_jobs.items() if now - j["t"] > 3600 and j["state"] in ("done", "error")]
            dead_ai = [ai_jobs.pop(a) for a in old_ai]
        for j in dead_ai:
            shutil.rmtree(j["dir"], ignore_errors=True)
        for jid, j in infos:
            if j["proc"].poll() is not None and not j["finished"]:
                j["finished"] = now
            if j["finished"] and now - j["finished"] > 600:
                for p in (j["out"], j["err"]):
                    try:
                        os.remove(p)
                    except OSError:
                        pass
                with lock:
                    info_jobs.pop(jid, None)


# ---------- keeping yt-dlp (the "video reader") working ----------
# Sites change their pages often, and then yt-dlp needs its newest version. It is updated once a day, and sooner
# when several downloads in an hour fail with "the site changed" errors. A new version that doesn't even start
# is replaced by the one that worked before. The same pip commands work on Termux and on Windows.
# Optional: YTDLP_CHANNEL=nightly uses yt-dlp's nightly builds (published to PyPI as pre-releases).
YTDLP_CHANNEL = "nightly" if os.environ.get("YTDLP_CHANNEL", "").strip().lower() == "nightly" else "stable"
VERSION_RE = re.compile(r"[0-9][0-9A-Za-z.+-]{0,39}")
BROKEN_RE = re.compile(r"Unable to extract|nsig extraction failed|Signature extraction failed|please report this issue", re.I)
BROKEN_KINDS = ("other", "format")   # a login wall, a removed video, a busy site etc. never count
EARLY_UPDATE_AFTER = 3               # this many "the site changed" errors in one hour...
EARLY_UPDATE_GAP = 6 * 3600          # ...start an update early, but at most once in this many seconds
STARTED = time.time()
ytdlp_info = {"version": "", "updated": 0.0, "broken": [], "early": 0.0}
update_lock = threading.Lock()


def ytdlp_version():
    """The installed yt-dlp version ('2026.12.01'), or '' if it doesn't start."""
    try:
        r = subprocess.run(YTDLP + ["--version"], capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
    except Exception:
        return ""
    out = (r.stdout or "").strip().splitlines()
    v = out[-1].strip() if out else ""
    return v if r.returncode == 0 and VERSION_RE.fullmatch(v) else ""


def ytdlp_dist_version():
    """The installed pip package version, as pip names it ('2026.12.10.232943.dev0' for a nightly, where
    `yt-dlp --version` prints only '2026.12.10.232943'), or ''. This is the one a rollback pin must use."""
    try:
        r = subprocess.run([sys.executable, "-c", "import importlib.metadata as m; print(m.version('yt-dlp'))"],
                           capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
    except Exception:
        return ""
    v = (r.stdout or "").strip()
    return v if r.returncode == 0 and VERSION_RE.fullmatch(v) else ""


def ytdlp_smoke():
    """After an update: does yt-dlp still start, and can Python still load it? Its version, or ''."""
    v = ytdlp_version()
    if not v:
        return ""
    try:
        r = subprocess.run([sys.executable, "-c", "import yt_dlp"], capture_output=True, text=True, timeout=60,
                           stdin=subprocess.DEVNULL)
    except Exception:
        return ""
    return v if r.returncode == 0 else ""


def record_ytdlp_version():
    v = ytdlp_version()
    if v:
        ytdlp_info["version"] = v
    return v


def pip_install(spec, extra=()):
    cmd = [sys.executable, "-m", "pip", "install", "--user", "--no-cache-dir"] + list(extra) + [spec]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=600, stdin=subprocess.DEVNULL)
        log("yt-dlp pip:", spec, "->", ((r.stdout or "").strip().splitlines() or [(r.stderr or "").strip()[-200:] or "done"])[-1])
        return r.returncode == 0
    except Exception as e:
        log("yt-dlp pip failed:", spec, e)
        return False


def note_ytdlp_error(text, url=""):
    """Called once for each failed yt-dlp run. Errors that mean "yt-dlp no longer understands this site" are
    counted; EARLY_UPDATE_AFTER of them for different links in an hour start an update now (one visitor trying
    the same broken link again doesn't count twice; not in the first 10 minutes after start-up, and at most
    once in EARLY_UPDATE_GAP). Only a short hash of each link is kept. True when an update was started."""
    if not text or not BROKEN_RE.search(text) or error_info(text)[1] not in BROKEN_KINDS:
        return False
    now = time.time()
    key = hashlib.sha256((url or "").strip().encode("utf-8", "replace")).hexdigest()[:16]
    with lock:
        recent = [(t, k) for t, k in ytdlp_info["broken"] if now - t < 3600 and k != key] + [(now, key)]
        ytdlp_info["broken"] = recent[-50:]
        due = len(recent) >= EARLY_UPDATE_AFTER and now - ytdlp_info["early"] >= EARLY_UPDATE_GAP and now - STARTED > 600
        if due:
            ytdlp_info["early"], ytdlp_info["broken"] = now, []
    if due:
        log("yt-dlp: 'site changed' errors for %d different links in the last hour, updating early" % len(recent))
        threading.Thread(target=update_ytdlp, daemon=True).start()
    return due


def update_ytdlp():
    if not update_lock.acquire(blocking=False):
        return log("yt-dlp update: one is already running")
    try:
        # the update needs memory too, so it waits for its turn in the same line as lookups and downloads
        if not lookup_gate.acquire(timeout=1800):
            return log("yt-dlp update skipped: server busy")
        try:
            pre = ["--pre"] if YTDLP_CHANNEL == "nightly" else []
            prev = ytdlp_dist_version() or ytdlp_info["version"] or ytdlp_version()   # pip's own name for it
            pip_install("yt-dlp[default]", ["-U"] + pre)
            now_v = ytdlp_smoke()
            if not now_v and VERSION_RE.fullmatch(prev or ""):
                log("yt-dlp: the new version doesn't start, going back to", prev)
                pip_install("yt-dlp[default]==" + prev, pre)
                now_v = ytdlp_smoke()
                if now_v:
                    log("yt-dlp: back on", now_v)
                else:
                    log("yt-dlp: going back failed too, please check the server")
            if now_v:
                ytdlp_info.update(version=now_v, updated=time.time())
        finally:
            lookup_gate.release()
    except Exception:
        log("yt-dlp update failed:", traceback.format_exc()[-400:])
    finally:
        update_lock.release()


# ---------- photo posts (Bluesky, X, Flickr, Reddit) ----------
# Many links people paste are photo posts, which yt-dlp can't save ("No video could be found in this post").
# These four sites publish a post's pictures in public data that needs no account or key, so the full-size
# pictures are fetched from there. Every request goes out through the egress filter, uses https only, and may only
# reach that site's own data and picture hosts (also after a redirect). Pictures are saved in a normal download
# folder, which housekeeping deletes after an hour.
PHOTO_MAX = 20                  # most pictures from one post
PHOTO_MAX_BYTES = 25 << 20      # biggest single picture
PHOTO_TOTAL_BYTES = 100 << 20   # all pictures of one post together
PHOTO_JSON_MAX = 2 << 20        # biggest answer we read from a site's data
PHOTO_TIMEOUT = 20
# picture types we keep (never SVG, which can hold scripts), with the file ending they get
PHOTO_EXT = {"image/jpeg": ".jpg", "image/jpg": ".jpg", "image/pjpeg": ".jpg", "image/png": ".png", "image/webp": ".webp",
             "image/gif": ".gif", "image/avif": ".avif", "image/heic": ".heic", "image/heif": ".heic"}
PHOTO_TYPES = {".jpg": "image/jpeg", ".png": "image/png", ".webp": "image/webp", ".gif": "image/gif",
               ".avif": "image/avif", ".heic": "image/heic"}
PHOTO_SITES = {   # site -> (hosts its public data comes from, hosts its pictures come from)
    "Bluesky": (("public.api.bsky.app",), ("cdn.bsky.app",)),
    "X": (("cdn.syndication.twimg.com",), ("pbs.twimg.com",)),
    "Flickr": (("www.flickr.com",), ("live.staticflickr.com",)),
    "Reddit": (("www.reddit.com",), ("i.redd.it", "preview.redd.it")),
}
BSKY_POST_RE = re.compile(r"^https?://(?:www\.)?bsky\.app/profile/([A-Za-z0-9.:-]{3,253})/post/([A-Za-z0-9]{1,64})/?(?:[?#].*)?$")
BSKY_HANDLE_RE = re.compile(r"^(?=.{3,253}$)([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}$")
BSKY_DID_RE = re.compile(r"^did:(plc:[a-z2-7]{24}|web:[A-Za-z0-9.-]{3,253})$")
X_POST_RE = re.compile(r"^https?://(?:www\.|mobile\.)?(?:x|twitter)\.com/(?:\w{1,15}|i(?:/web)?)/status(?:es)?/([^/?#]+)")
X_ID_RE = re.compile(r"^\d{1,25}$")
FLICKR_PHOTO_RE = re.compile(r"^https?://(?:www\.)?flickr\.com/photos/([\w@.-]{1,100})/(\d{1,20})(?:/|$|[?#])")
REDDIT_POST_RE = re.compile(r"^https?://(?:www\.|old\.|new\.|np\.)?reddit\.com/r/(\w{2,21})/comments/([a-z0-9]{2,12})(?:/|$|[?#])")


class PhotoError(Exception):
    """A problem with a message that can be shown to the visitor as it is."""


class ThreadJob:
    """A piece of Python work (no outside program) that looks like a process to the rest of the code."""

    def __init__(self, fn):
        self.returncode, self.killed, self.used, self.t0 = None, False, None, time.time()

        def run():
            rc = 1
            try:
                fn(self)
                rc = 0
            except PhotoError:
                pass               # its message is kept by fn for the visitor
            except Exception:
                log("photo job failed:", traceback.format_exc()[-600:])
            finally:
                self.returncode = rc
        threading.Thread(target=run, daemon=True).start()

    def poll(self):
        return self.returncode

    def kill_all(self):
        self.killed = True


def photo_target(url):
    """(site, details) when the link is a post on one of the photo sites, else None. Checks every id."""
    url = (url or "").strip()
    m = BSKY_POST_RE.match(url)
    if m:
        who = m.group(1)
        if BSKY_DID_RE.match(who) or BSKY_HANDLE_RE.match(who):
            return "Bluesky", {"who": who, "rkey": m.group(2)}
        return None
    m = X_POST_RE.match(url)
    if m:
        return ("X", {"id": m.group(1)}) if X_ID_RE.match(m.group(1)) else None
    m = FLICKR_PHOTO_RE.match(url)
    if m:
        return "Flickr", {"user": m.group(1), "id": m.group(2)}
    m = REDDIT_POST_RE.match(url)
    if m:
        return "Reddit", {"sub": m.group(1), "id": m.group(2)}
    return None


def photo_site(url):
    t = photo_target(url)
    return t[0] if t else None


def _host_ok(u, hosts):
    try:
        p = urllib.parse.urlsplit(u)
        return p.scheme == "https" and not p.username and not p.password and p.port in (None, 443) \
            and (p.hostname or "").lower() in hosts
    except ValueError:
        return False


def photo_opener(hosts):
    """urllib opener that goes out through the egress filter and only follows redirects to `hosts`."""
    import urllib.request
    proxy = egress_proxy()

    class Redirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            if not _host_ok(newurl, hosts):
                raise PhotoError("The site sent us somewhere unexpected, so we stopped.")
            return super().redirect_request(req, fp, code, msg, headers, newurl)
    return urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy, "https": proxy}), Redirect())


def _open(opener, u, hosts):
    import urllib.request
    if not _host_ok(u, hosts):
        raise PhotoError("This picture isn't on the site's own servers, so it was skipped.")
    req = urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0 (errordownloads)", "Accept": "*/*"})
    return opener.open(req, timeout=PHOTO_TIMEOUT)


def photo_json(opener, u, hosts):
    import urllib.error
    try:
        with _open(opener, u, hosts) as r:
            body = r.read(PHOTO_JSON_MAX + 1)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise PhotoError("The site only shows this post to signed-in visitors, or it is private.")
        if e.code in (404, 410):
            raise PhotoError("This post isn't available any more. It may have been deleted.")
        if e.code == 429:
            raise PhotoError("The site is limiting how often we may ask. Please try again in a few minutes.")
        raise PhotoError("The site refused our request (error %d). Please try again later." % e.code)
    except (OSError, ValueError):
        raise PhotoError("The site took too long or couldn't be reached safely. Please try again.")
    if len(body) > PHOTO_JSON_MAX:
        raise PhotoError("The site sent far more data than a post should have, so we stopped.")
    try:
        return json.loads(body.decode("utf-8"))
    except ValueError:
        raise PhotoError("The site sent something we couldn't read. Please try again later.")


def x_token(tweet_id):
    """The small check value X's public embed data asks for: ((id / 1e15) * pi) written in base 36, without its
    zeros and point. Same result as JavaScript's Number.prototype.toString(36)."""
    import math
    value = (int(tweet_id) / 1e15) * math.pi
    chars = "0123456789abcdefghijklmnopqrstuvwxyz"
    integer = math.floor(value)
    fraction = value - integer
    delta = max(0.5 * (math.nextafter(value, math.inf) - value), math.nextafter(0.0, 1.0))
    digits = []
    if fraction >= delta:
        while True:
            fraction *= 36
            delta *= 36
            d = int(fraction)
            digits.append(d)
            fraction -= d
            if fraction > 0.5 or (fraction == 0.5 and d & 1):
                if fraction + delta > 1:
                    while True:      # round up, carrying into earlier digits
                        if not digits:
                            integer += 1
                            break
                        last = digits.pop() + 1
                        if last < 36:
                            digits.append(last)
                            break
                    break
            if fraction < delta:
                break
    ints = ""
    integer = int(integer)
    while True:
        integer, r = divmod(integer, 36)
        ints = chars[r] + ints
        if not integer:
            break
    text = ints + ("." + "".join(chars[d] for d in digits) if digits else "")
    return re.sub(r"0+|\.", "", text)


def photo_urls(site, t, opener):
    """(title, [full-size picture links]) of one post, from the site's public data."""
    api = PHOTO_SITES[site][0]
    q = urllib.parse.quote
    if site == "Bluesky":
        did = t["who"]
        if not did.startswith("did:"):
            data = photo_json(opener, "https://public.api.bsky.app/xrpc/com.atproto.identity.resolveHandle?handle="
                              + q(did, safe=""), api)
            did = str((data or {}).get("did") or "")
            if not BSKY_DID_RE.match(did):
                raise PhotoError("We couldn't find this Bluesky account.")
        data = photo_json(opener, "https://public.api.bsky.app/xrpc/app.bsky.feed.getPostThread?depth=0&parentHeight=0&uri="
                          + q("at://%s/app.bsky.feed.post/%s" % (did, t["rkey"]), safe=""), api)
        post = ((data or {}).get("thread") or {}).get("post") or {}
        embed = post.get("embed") or {}
        images = embed.get("images") or (embed.get("media") or {}).get("images") or []
        title = str((post.get("record") or {}).get("text") or "")
        out = []
        for i in images:
            u = i.get("fullsize") if isinstance(i, dict) else None
            if isinstance(u, str):
                # the picture as JPEG (plays everywhere); without the suffix the server picks WebP
                out.append(u if re.search(r"@(jpeg|png)$", u) else re.sub(r"@\w+$", "", u) + "@jpeg")
        return title, out
    if site == "X":
        data = photo_json(opener, "https://cdn.syndication.twimg.com/tweet-result?lang=en&id=%s&token=%s"
                          % (t["id"], x_token(t["id"])), api)
        if not isinstance(data, dict) or not data:
            raise PhotoError("X didn't share this post. It may be private, deleted or for signed-in visitors only.")
        out = []
        for m in data.get("mediaDetails") or []:
            u = isinstance(m, dict) and m.get("type") == "photo" and m.get("media_url_https")
            if isinstance(u, str) and re.fullmatch(r"https://pbs\.twimg\.com/media/[\w-]+\.(jpg|jpeg|png|webp)", u):
                out.append(u + "?name=orig")    # the original size
        return str(data.get("text") or ""), out
    if site == "Flickr":
        page = "https://www.flickr.com/photos/%s/%s/" % (q(t["user"], safe="@"), t["id"])
        data = photo_json(opener, "https://www.flickr.com/services/oembed?format=json&maxwidth=4096&maxheight=4096&url="
                          + q(page, safe=""), api)
        if not isinstance(data, dict) or data.get("type") != "photo":
            return "", []
        return str(data.get("title") or ""), [data.get("url")]
    if site == "Reddit":
        data = photo_json(opener, "https://www.reddit.com/r/%s/comments/%s/.json?raw_json=1&limit=1" % (t["sub"], t["id"]), api)
        try:
            post = data[0]["data"]["children"][0]["data"]
        except (TypeError, KeyError, IndexError):
            raise PhotoError("We couldn't read this Reddit post.")
        out = []
        meta = post.get("media_metadata") or {}
        for it in ((post.get("gallery_data") or {}).get("items") or []) if post.get("is_gallery") else []:
            mm = meta.get(str(it.get("media_id"))) if isinstance(it, dict) else None
            if isinstance(mm, dict) and mm.get("e") == "Image":
                ext = {"image/jpg": "jpg", "image/jpeg": "jpg", "image/png": "png", "image/gif": "gif",
                       "image/webp": "webp"}.get(mm.get("m"))
                mid = str(it.get("media_id"))
                if ext and re.fullmatch(r"\w{5,20}", mid):
                    out.append("https://i.redd.it/%s.%s" % (mid, ext))
                elif isinstance((mm.get("s") or {}).get("u"), str):
                    out.append(mm["s"]["u"])
        if not out:
            u = post.get("url_overridden_by_dest") or post.get("url") or ""
            if isinstance(u, str) and re.match(r"https://i\.redd\.it/[\w-]+\.(jpg|jpeg|png|gif|webp)$", u):
                out.append(u)
        return str(post.get("title") or ""), out
    return "", []


def save_photos(site, urls, d, opener, job=None):
    """Download up to PHOTO_MAX pictures into folder d. Returns the saved paths, in post order."""
    hosts = PHOTO_SITES[site][1]
    saved, total, n = [], 0, 0
    for u in urls:
        if len(saved) >= PHOTO_MAX or (job is not None and job.killed):
            break
        if not isinstance(u, str) or not _host_ok(u, hosts):
            log("photos: skipped a picture on another host")
            continue
        try:
            with _open(opener, u, hosts) as r:
                ctype = (r.headers.get_content_type() if hasattr(r.headers, "get_content_type")
                         else str(r.headers.get("Content-Type", "")).split(";")[0].strip()).lower()
                ext = PHOTO_EXT.get(ctype)
                try:
                    size = int(r.headers.get("Content-Length") or 0)
                except ValueError:
                    size = 0
                if not ext or size > PHOTO_MAX_BYTES:
                    log("photos: skipped", ctype or "no type", size)
                    continue
                data = r.read(PHOTO_MAX_BYTES + 1)
        except PhotoError:
            continue
        except (OSError, ValueError) as e:
            log("photos: one picture failed:", str(e)[:200])
            continue
        if len(data) > PHOTO_MAX_BYTES or not data:
            continue
        if total + len(data) > PHOTO_TOTAL_BYTES:
            break
        total += len(data)
        n += 1
        path = os.path.join(d, "%s photo %d%s" % (site, n, ext))
        with open(path, "wb") as f:
            f.write(data)
        saved.append(path)
    return saved


def start_photos(url, ip=""):
    t = photo_target(url)
    if not t:
        return 400, {"error": "Photos can be saved from Bluesky, X, Flickr and Reddit posts. Paste the post's own link."}
    if not rate_ok(ip, "lookup"):
        return 429, {"error": "You're checking links very fast. Please wait a few minutes and try again."}
    if active_for(jobs, ip) >= PER_IP_ACTIVE or active_for(info_jobs, ip) >= PER_IP_ACTIVE:
        return 429, {"error": "Please wait for your other links to finish loading first."}
    if waiting["lookup"] >= MAX_WAITING:
        return 503, {"error": BUSY}
    if disk_free() < MIN_FREE_DISK:
        return 503, {"error": "The server's storage is nearly full right now. Please try again in a few minutes."}
    site, details = t
    jid = uuid.uuid4().hex
    d = os.path.join(WORK, jid)
    os.makedirs(d)
    err = os.path.join(WORK, jid + ".err")
    job = {"dir": d, "out": os.path.join(WORK, jid + ".out"), "err": err, "finished": None, "ip": ip, "source": None,
           "file": None, "lock": threading.Lock(), "srt": None, "ai": None, "conv": None,
           "photos": True, "files": [], "site": site, "title": "", "perror": None}

    def work(tj):
        try:
            opener = photo_opener(PHOTO_SITES[site][0] + PHOTO_SITES[site][1])
            title, urls = photo_urls(site, details, opener)
            job["title"] = re.sub(r"\s+", " ", title).strip()[:200]
            urls = [u for u in urls if isinstance(u, str)][:PHOTO_MAX]
            if not urls:
                raise PhotoError("This post has no photos we can save (and no video).")
            job["files"] = save_photos(site, urls, d, opener, tj)
            if not job["files"]:
                raise PhotoError("The site didn't send any of this post's photos. Please try again later.")
        except PhotoError as e:
            job["perror"] = str(e)
            raise
    job["proc"] = Queued("lookup", lookup_gate, lambda: ThreadJob(work), err, 240)
    with lock:
        jobs[jid] = job
    return 200, {"id": jid}


def photos_status(jid):
    with lock:
        job = jobs.get(jid)
    if not job or not job.get("photos"):
        return 404, {"error": "These photos have expired. Please try again."}
    if job.get("cancelled"):
        return 410, {"error": STOP_MSG, "kind": "stopped"}
    if job["proc"].poll() is None:
        return 200, {"pending": True, "queued": bool(getattr(job["proc"], "queued", False))}
    if job["proc"].returncode != 0 or not job["files"]:
        return 422, {"error": job.get("perror") or last_error(read_text(job["err"])) or "Couldn't save the photos.",
                     "kind": "photos"}
    photos = [{"n": k, "name": os.path.basename(p), "size": os.path.getsize(p)}
              for k, p in enumerate(job["files"]) if os.path.isfile(p)]
    return 200, {"photos": photos, "site": job["site"], "title": job["title"], "count": len(photos)}


# ---------- web server ----------
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "errordownloads"
    # Slow or stuck visitors: any read or write that makes no progress for this long drops the connection
    # (big files are sent in small pieces, so a slow but working phone is fine).
    timeout = 60
    SEND_PIECE = 64 * 1024

    def from_our_worker(self):
        """True only for requests carrying our Worker's shared secret (WORKER_KEY)."""
        if not WORKER_KEY:
            return False
        got = self.headers.get("X-ED-Key", "")
        return hmac.compare_digest(got.encode("utf-8", "surrogateescape"), WORKER_KEY.encode("utf-8", "surrogateescape"))

    def write_slowly(self, data):
        # small pieces, so the 60 s limit applies to "stopped reading", not to "slow connection"
        for i in range(0, len(data), self.SEND_PIECE):
            self.wfile.write(data[i:i + self.SEND_PIECE])

    def log_message(self, fmt, *args):
        pass

    def client_ip(self):
        # Cloudflare sets CF-Connecting-IP and blocks forged ones. Otherwise use the entry the
        # last proxy added (the rightmost), since visitors can put anything at the start.
        # Requests through our Cloudflare Worker front door carry the shared secret; the Worker passes the
        # real visitor in X-ED-Client (it always overwrites what the visitor sent). Anyone else's is ignored.
        if self.from_our_worker():
            try:
                return str(ipaddress.ip_address(self.headers.get("X-ED-Client", "").strip()))
            except ValueError:
                pass
        v = self.headers.get("CF-Connecting-IP")
        if v:
            return v.strip()
        v = self.headers.get("X-Forwarded-For")
        if v:
            return v.split(",")[-1].strip()
        return self.client_address[0]

    def send_body(self, body, ctype, status=200, extra=None, cache="no-store"):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
        self.send_header("Strict-Transport-Security", "max-age=31536000")
        self.send_header("Permissions-Policy", "camera=(), geolocation=(), microphone=(self)")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_json(self, status, obj):
        self.send_body(json.dumps(obj, separators=(",", ":")).encode("utf-8"), "application/json; charset=utf-8", status)

    def send_file(self, jid, srt=False, ai_id=None, sub=None, n=None):
        """A finished file. sub=N: caption file N of a download; n=N: photo N of a photo post, or caption
        file N of a separate caption job (ai_id)."""
        with lock:
            job = ai_jobs.get(ai_id) if ai_id else jobs.get(jid)
        ctype = "application/octet-stream"
        path = None
        if job and sub is not None:
            subs = sub_list(job) if re.fullmatch(r"\d{1,2}", sub) else []
            k = int(sub) if subs else -1
            path = os.path.join(job["dir"], subs[k]["name"]) if 0 <= k < len(subs) else None
        elif job and n is not None:
            files = job.get("files") or []
            k = int(n) if re.fullmatch(r"\d{1,3}", n) else -1
            path = files[k] if 0 <= k < len(files) else None
            if path and job.get("photos"):   # our own saved photo: its real picture type, so <img> shows it
                ctype = PHOTO_TYPES.get(os.path.splitext(path)[1].lower(), ctype)
        elif job:
            path = job.get("srt") if srt else job.get("file")
        if not path or not os.path.isfile(path):
            return self.send_json(404, {"error": "File not ready or expired."})
        name = job["name"] if (ai_id and n is None) else os.path.basename(path)
        ascii_name = re.sub(r"[^\x20-\x7E]", "_", name).replace('"', "")
        size = os.path.getsize(path)
        # Big files: if the connection drops, the browser can resume from where it stopped (HTTP Range).
        start, end = 0, size - 1
        m = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", "").strip())
        partial = bool(m and (m.group(1) or m.group(2)) and size > 0)
        if partial:
            if m.group(1):
                start = int(m.group(1))
                end = min(int(m.group(2)), size - 1) if m.group(2) else size - 1
            else:
                start = max(0, size - int(m.group(2)))
            if start > end or start >= size:
                self.send_response(416)
                self.send_header("Content-Range", "bytes */%d" % size)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
        self.send_response(206 if partial else 200)
        self.send_header("Content-Type", ctype)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Accept-Ranges", "bytes")
        if partial:
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
        self.send_header("Content-Disposition",
                         "attachment; filename=\"%s\"; filename*=UTF-8''%s" % (ascii_name, urllib.parse.quote(name)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command == "HEAD":
            return
        with SENDING, open(path, "rb") as f:
            f.seek(start)
            left = end - start + 1
            while left > 0:
                chunk = f.read(min(1024 * 1024, left))
                if not chunk:
                    break
                self.write_slowly(chunk)
                left -= len(chunk)

    def send_zip(self, ids, picks=None):
        """All finished files of a batch in one ZIP, built on the fly (nothing extra is stored on the server).
        Caption files saved next to a video go in too. picks: only these photo numbers of a photo post."""
        files, seen = [], set()
        for jid in ids[:BATCH_MAX]:
            with lock:
                job = jobs.get(jid)
            if not job:
                continue
            paths = [job["file"]] if job.get("file") else []
            if job.get("photos"):
                paths = [p for k, p in enumerate(job.get("files") or []) if picks is None or k in picks]
            paths += [os.path.join(job["dir"], x["name"]) for x in sub_list(job)]
            for path in paths:
                if not (path and os.path.isfile(path)):
                    continue
                name = os.path.basename(path)
                base, ext = os.path.splitext(name)
                n = 2
                while name.lower() in seen:
                    name = "%s (%d)%s" % (base, n, ext)
                    n += 1
                seen.add(name.lower())
                files.append((path, name))
        if not files:
            return self.send_json(404, {"error": "These files have expired. Please download them again."})
        self.send_response(200)
        self.send_header("Content-Type", "application/zip")
        self.send_header("Content-Disposition", 'attachment; filename="errordownloads-%s.zip"' % time.strftime("%Y%m%d-%H%M"))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        if self.command == "HEAD":
            return
        # videos are already compressed, so they are stored as they are (fast, little CPU)
        with SENDING, zipfile.ZipFile(self.wfile, "w", zipfile.ZIP_STORED, allowZip64=True) as zf:
            for path, name in files:
                zf.write(path, name)

    def send_stream(self, sid):
        with lock:
            job = stream_jobs.get(sid)
        if not job:
            return self.send_json(404, {"error": "This download has expired. Please start again."})
        if job.get("cancelled"):
            return self.send_json(410, {"error": STOP_MSG})
        name = job["name"]
        ascii_name = re.sub(r"[^\x20-\x7E]", "_", name).replace('"', "")
        headers = [("Content-Type", "application/octet-stream"),
                   ("Content-Disposition", "attachment; filename=\"%s\"; filename*=UTF-8''%s" % (ascii_name, urllib.parse.quote(name))),
                   ("Cache-Control", "no-store"), ("Connection", "close")]
        if self.command == "HEAD":
            self.send_response(200)
            for k, v in headers:
                self.send_header(k, v)
            self.end_headers()
            return
        # One GET at a time per stream, and a few streams at most per visitor.
        ip = self.client_ip()
        with lock:
            dup = job["active"] > 0
            mine = sum(1 for j in stream_jobs.values() if j["active"] and j.get("get_ip") == ip)
            if not dup and mine < PER_IP_ACTIVE:
                job["active"] += 1
                job["get_ip"] = ip
        if dup:
            self.close_connection = True
            return self.send_json(409, {"error": "This download is already running."})
        if mine >= PER_IP_ACTIVE:
            self.close_connection = True
            return self.send_json(429, {"error": "You already have %d downloads running. Please wait for one to finish." % PER_IP_ACTIVE})
        gate = False
        try:
            # Streams share the download slots, so long videos can't overload the server either.
            job.update(state="queued", sent=0, error=None)
            end = time.time() + 300
            while not gate and not job.get("cancelled") and time.time() < end:
                gate = download_gate.acquire(timeout=1)
            if job.get("cancelled"):
                job.update(state="error", error=STOP_MSG)
                return self.send_json(410, {"error": STOP_MSG})
            if not gate:
                job.update(state="error", error=BUSY)
                return self.send_json(503, {"error": BUSY})
            self._stream_body(job, sid, headers)
        finally:
            if gate:
                download_gate.release()
            with lock:
                job["active"] -= 1

    def _stream_body(self, job, sid, headers):
        try:
            top, procs, errs, cookies = stream_procs(job, sid)
        except Exception:
            log("stream could not start:", traceback.format_exc()[-600:])
            job.update(state="error", error="Could not start the download. Please try again.")
            return self.send_json(500, {"error": job["error"]})
        with lock:
            job["procs"] = procs      # so the Stop button (cancel_job) can end them
            stopped = job.get("cancelled")
        if stopped:
            for p in procs:
                kill_tree(p)
        else:
            job.update(state="starting", sent=0, error=None)
        # Safety net: if nothing at all arrives within 2 minutes, stop.
        watchdog = threading.Timer(FIRST_BYTE_WAIT, lambda: job["sent"] == 0 and [kill_tree(p) for p in procs])
        watchdog.daemon = True
        watchdog.start()
        fd = top.stdout.fileno()
        sent_headers = False
        try:
            first = os.read(fd, 1 << 20)
            if not first:
                for p in procs:
                    try:
                        p.wait(timeout=10)
                    except Exception:
                        pass
                text = "\n".join(read_text(e) for e in errs)
                if not job.get("cancelled"):
                    note_ytdlp_error(text, job.get("url"))
                job.update(state="error", error=last_error(text) if text.strip() else "Could not download this video.")
                log("stream failed:", text[-600:])
                return self.send_json(502, {"error": job["error"]})
            self.send_response(200)
            for k, v in headers:
                self.send_header(k, v)
            self.end_headers()
            sent_headers = True
            job["state"] = "sending"
            chunk = first
            t0, wait, cap, why = time.time(), 0.0, size_bytes(MAX_FILESIZE), None
            while chunk:
                w0 = time.time()
                self.write_slowly(chunk)
                wait += time.time() - w0          # time spent waiting on the visitor, not on the video site
                job["sent"] += len(chunk)
                # stop streams that run too long, grow past the size limit, or are read very slowly
                if time.time() - t0 > MAX_JOB_SECONDS:
                    why = SLOW_MSG
                elif cap and job["sent"] > cap:
                    why = TOO_BIG_MSG
                elif wait > 120 and job["sent"] / wait < 32 * 1024:
                    why = "The download was too slow on your side and was stopped. Please try again."
                if why:
                    break
                chunk = os.read(fd, 1 << 20)
            if why:
                job.update(state="error", error=why)
                log("stream stopped:", why)
                self.close_connection = True
                return
            top.wait()
            if top.returncode == 0:
                job["state"] = "done"
            else:
                job.update(state="error", error="The video stopped part-way. Please try again.")
                log("stream ended early:", "\n".join(read_text(e) for e in errs)[-600:])
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, socket.timeout):
            job["state"] = "cancelled"
        finally:
            watchdog.cancel()
            for p in procs:
                kill_tree(p)
            job["procs"] = []
            if job.get("cancelled"):
                job.update(state="error", error=STOP_MSG)
                if sent_headers:
                    self.abort_connection()   # so the browser marks its download as failed, not complete
            try:
                top.stdout.close()
            except Exception:
                pass
            for p in cookies + errs:
                drop_cache_file(p)
            if sent_headers:
                self.close_connection = True

    def abort_connection(self):
        """Close with a reset instead of a normal end: a stream has no length, so a normal close would make the
        browser think the cut-off file is complete."""
        self.close_connection = True
        try:
            self.wfile.flush()
            # struct linger is two ints on Linux/Android and two unsigned shorts on Windows
            self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("HH" if IS_WIN else "ii", 1, 0))
            self.connection.close()
        except OSError:
            pass

    def do_HEAD(self):
        self.do_GET()

    def visit_relay(self):
        """ntfy refuses Cloudflare Workers' shared addresses, so the ErrorOS front-door Worker hands visitor alerts
        to this server, which posts them from the phone's own connection. Only our Worker may use it."""
        topic = self.headers.get("X-ED-Topic", "")
        if not self.from_our_worker() or not re.fullmatch(r"ev-[0-9a-f]{24}", topic) or not rate_ok("worker", "visit"):
            self.close_connection = True
            return self.send_json(403, {"error": "no"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if n <= 0 or n > 4000:
            self.close_connection = True
            return self.send_json(413, {"error": "too big"})
        body = self.rfile.read(n)
        title = re.sub(r"[^\x20-\x7E]", "", self.headers.get("X-ED-Title", "New ErrorOS visitor"))[:120]
        def send():
            import urllib.request
            try:
                req = urllib.request.Request("https://ntfy.sh/" + topic, data=body, method="POST",
                                             headers={"Title": title, "Tags": "eyes"})
                urllib.request.urlopen(req, timeout=20).read()
            except Exception as e:
                log("visit relay failed:", str(e)[:200])
        threading.Thread(target=send, daemon=True).start()
        return self.send_json(200, {"ok": True})

    def body_unread(self):
        """True when the request carries a body this server will not read (chunked, or any Content-Length).
        Such a connection must be closed after the answer: the leftover body would be read as a new request."""
        return bool(self.headers.get("Transfer-Encoding")) or (self.headers.get("Content-Length") or "").strip() not in ("", "0")

    def do_POST(self):
        path = urllib.parse.urlsplit(self.path).path
        if self.headers.get("Transfer-Encoding"):
            self.close_connection = True   # chunked bodies are never read here
        try:
            if path == "/api/suggest":
                return self.suggest()
            if path == "/api/visit":
                return self.visit_relay()
            if path == "/api/convert":
                return self.handle_convert()
            if path != "/api/chat":
                self.close_connection = True
                return self.send_json(404, {"error": "Not found"})
            # Spam protection: only the site's own page may use the chat (blocks other websites and most bots).
            origin = self.headers.get("Origin", "")
            if origin not in ALLOWED_ORIGINS and not re.fullmatch(r"https?://(localhost|127\.0\.0\.1)(:\d+)?", origin):
                self.close_connection = True
                return self.send_json(403, {"error": "Please use the chat on the errordownloads page."})
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = 0
            if n <= 0 or n > CHAT_MAX_BODY:
                self.close_connection = True
                return self.send_json(413, {"error": "That's too big. Files can be up to about 15 MB in total."})
            ip = self.client_ip()
            if not chat_allowed(ip):
                self.close_connection = True
                return self.send_json(429, {"error": "You're sending messages very fast. Please wait a few minutes."})
            if not chat_gate.acquire(timeout=60):
                self.close_connection = True
                return self.send_json(503, {"error": "The AI is busy right now. Please try again in a moment."})
            try:
                try:
                    req = json.loads(self.rfile.read(n).decode("utf-8"))
                except ValueError:
                    return self.send_json(400, {"error": "Bad request."})
                msgs = req.get("messages") if isinstance(req, dict) else None
                if not isinstance(msgs, list):
                    return self.send_json(400, {"error": "Bad request."})
                lastm = next((m for m in reversed(msgs) if isinstance(m, dict)), {})
                names = [str(f.get("name", ""))[:40] for f in (lastm.get("files") or []) if isinstance(f, dict)]
                track(ip, "chat", (str(lastm.get("text", ""))[:120] + (" [files: %s]" % ", ".join(names) if names else "")))
                code, reply = chat_reply(msgs, search=bool(req.get("search")))
                del req, msgs
                return self.send_json(code, reply)
            finally:
                chat_gate.release()
        except (BrokenPipeError, ConnectionResetError, socket.timeout):
            self.close_connection = True
        except Exception:
            self.close_connection = True   # the body may not have been read
            log("chat handler error:", traceback.format_exc())
            try:
                self.send_json(500, {"error": "Something went wrong. Please try again."})
            except Exception:
                pass

    def suggest(self):
        """Suggestion box: the server mails it to the owner through FormSubmit (free), so the
        owner's address never reaches visitors' browsers."""
        import urllib.request
        import urllib.error
        origin = self.headers.get("Origin", "")
        if origin not in ALLOWED_ORIGINS and not re.fullmatch(r"https?://(localhost|127\.0\.0\.1)(:\d+)?", origin):
            self.close_connection = True
            return self.send_json(403, {"error": "Please use the suggestion box on the errordownloads page."})
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if n <= 0 or n > 8000:
            self.close_connection = True
            return self.send_json(413, {"error": "That's too long. Please keep it under about 2000 letters."})
        ip = self.client_ip()
        now = time.time()
        with SUGGEST_LOCK:
            times = [t for t in SUGGEST_LOG.get(ip_key(ip), []) if now - t < 3600]
            if len(times) >= 5:
                self.close_connection = True   # the message itself was never read
                return self.send_json(429, {"error": "Thanks! You've sent a lot already. Please try again in an hour."})
            times.append(now)
            SUGGEST_LOG[ip_key(ip)] = times
        try:
            req = json.loads(self.rfile.read(n).decode("utf-8"))
        except ValueError:
            return self.send_json(400, {"error": "Bad request."})
        if not isinstance(req, dict) or req.get("website"):   # "website" is a hidden trap field only bots fill in
            return self.send_json(200, {"ok": True})
        text = str(req.get("message", "")).strip()[:2000]
        name = str(req.get("name", "")).strip()[:80] or "Anonymous"
        contact = str(req.get("contact", "")).strip()[:120]
        if len(text) < 3:
            return self.send_json(400, {"error": "Please write your suggestion first."})
        track(ip, "suggest", text[:120])
        body = json.dumps({"_subject": "errordownloads suggestion from " + name, "_template": "box", "_captcha": "false",
                           "name": name, "contact": contact or "(none)", "suggestion": text}).encode("utf-8")
        r = urllib.request.Request("https://formsubmit.co/ajax/" + SUGGEST_EMAIL, data=body, method="POST", headers={
            "Content-Type": "application/json", "Accept": "application/json",
            "Origin": SITE_URL, "Referer": SITE_URL + "/", "User-Agent": "Mozilla/5.0 (errordownloads)"})
        try:
            with urllib.request.urlopen(r, timeout=30) as resp:
                out = json.loads(resp.read().decode("utf-8") or "{}")
            log("suggestion sent:", str(out)[:200])
            if str(out.get("success")).lower() == "false":
                return self.send_json(502, {"error": "Couldn't send it right now. Please try again later."})
        except (urllib.error.URLError, OSError, ValueError) as e:
            log("suggestion mail failed:", e)
            return self.send_json(502, {"error": "Couldn't send it right now. Please try again later."})
        return self.send_json(200, {"ok": True})

    def shortcut(self, path, query, ip):
        """Address-bar shortcut: errordownloads.../https://site/video opens the page with that link filled in
        (/?url=...), where the page checks it as usual. Nothing is fetched here, and the answer is always a
        same-site path, so it can't be used to send visitors anywhere else."""
        # browsers and proxies often squeeze "https://" in a path down to "https:/"
        target = re.sub(r"^(https?):/+", r"\1://", path[1:]) + ("?" + query if query else "")
        try:
            p = urllib.parse.urlsplit(target)
            ok = len(target) <= 2048 and p.scheme in ("http", "https") and bool(p.netloc) and bool(p.hostname)
            p.port   # a bad port number raises ValueError
        except ValueError:
            ok = False
        if not ok:
            return self.send_json(400, {"error": "That doesn't look like a video link."})
        track(ip, "shortcut", target[:200])
        self.send_body(b"", "text/plain; charset=utf-8", status=302,
                       extra={"Location": "/?url=" + urllib.parse.quote(target, safe="")})

    def handle_convert(self):
        """POST {"url": ..., "format": "mp3"|"opus"|"mp4"|"webm"}.
        A thin wrapper over the normal download job (start_download), so it gets the same
        work line, egress filter, ffmpeg whitelist, per-IP limits and watchdogs. Answers like
        /api/start: {"id": ...}; follow it with /api/status?id=... and /api/file?id=..."""
        if self.headers.get("Transfer-Encoding"):
            self.close_connection = True
            return self.send_json(400, {"error": "Chunked body not allowed"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if n <= 0 or n > 10000:
            self.close_connection = True
            return self.send_json(413, {"error": "Request too large"})
        try:
            req = json.loads(self.rfile.read(n).decode("utf-8"))
        except ValueError:
            return self.send_json(400, {"error": "Bad JSON"})
        if not isinstance(req, dict):
            return self.send_json(400, {"error": "Bad request"})
        url = str(req.get("url") or "").strip()
        fmt = str(req.get("format") or "").lower().strip()
        if fmt not in ("mp3", "mp4", "opus", "webm"):
            return self.send_json(400, {"error": "Format must be one of: mp3, mp4, opus, webm"})
        qs = {"url": url, "fmt": fmt, "q": "audio" if fmt in ("mp3", "opus") else "best",
              "conv": "1", "easy": True}   # video: re-encoded only when the site has no file in that format (audio ignores it)
        ip = self.client_ip()
        track(ip, "download", "convert %s fmt=%s" % (url[:200], fmt))
        return self.send_json(*start_download(qs, ip))

    def do_GET(self):
        if self.body_unread():
            self.close_connection = True   # GET and HEAD never read a body
        u = urllib.parse.urlsplit(self.path)
        qs = {k: v[0] for k, v in urllib.parse.parse_qs(u.query, keep_blank_values=True).items()}
        path, ip = u.path, self.client_ip()
        try:
            if path == "/":
                if self.command == "GET":
                    # country (from Cloudflare), language, the site they came from, then the browser/device
                    ref = urllib.parse.urlsplit(self.headers.get("Referer", "")).netloc
                    extra = [self.headers.get("CF-IPCountry", ""), self.headers.get("Accept-Language", "").split(",")[0],
                             ("from " + ref) if ref and ref not in SITE_URL else ""]
                    track(ip, "visit", " | ".join([x[:40] for x in extra if x] + [self.headers.get("User-Agent", "")[:160]]))
                # Cloudflare marks the tag as "weak" (W/...) when it compresses the page, so ignore that prefix
                if INDEX_ETAG in [t.strip().replace("W/", "", 1) for t in self.headers.get("If-None-Match", "").split(",")]:
                    # the browser already has this exact page: nothing to send
                    self.send_response(304)
                    self.send_header("ETag", INDEX_ETAG)
                    self.send_header("Cache-Control", "no-cache")
                    self.end_headers()
                    return
                tag = {"ETag": INDEX_ETAG, "Vary": "Accept-Encoding"}
                if "gzip" in self.headers.get("Accept-Encoding", ""):
                    return self.send_body(INDEX_GZ, "text/html; charset=utf-8",
                                          extra=dict(tag, **{"Content-Encoding": "gzip"}), cache="no-cache")
                return self.send_body(INDEX, "text/html; charset=utf-8", extra=tag, cache="no-cache")
            if path in ("/privacy", "/terms"):
                return self.send_body(PRIVACY if path == "/privacy" else TERMS, "text/html; charset=utf-8",
                                      cache="public, max-age=3600")
            if path == "/manifest.webmanifest":
                return self.send_body(MANIFEST, "application/manifest+json", cache="public, max-age=86400")
            if path == "/sw.js":
                return self.send_body(SW_JS, "text/javascript; charset=utf-8", cache="no-cache")
            if path in ("/icon-192.png", "/icon-512.png", "/apple-touch-icon.png", "/favicon.ico"):
                size = 512 if path == "/icon-512.png" else 192 if path != "/apple-touch-icon.png" else 180
                if path == "/favicon.ico":
                    size = 192   # a PNG works as a favicon in every current browser
                return self.send_body(icon(size), "image/png", cache="public, max-age=604800")
            if path == "/api/playlist":
                if qs.get("id"):
                    return self.send_json(*info_result(qs["id"]))
                track(ip, "playlist", qs.get("url", "")[:200])
                return self.send_json(*start_info(qs.get("url", ""), ip, playlist=True, post=qs.get("post") == "1"))
            if path == "/api/photos":   # pictures of a photo post (Bluesky, X, Flickr, Reddit)
                if qs.get("id"):
                    return self.send_json(*photos_status(qs["id"]))
                track(ip, "photos", qs.get("url", "")[:200])
                return self.send_json(*start_photos(qs.get("url", ""), ip))
            if path == "/api/zip":
                ids = [i for i in qs.get("ids", "").split(",") if re.fullmatch(r"[0-9a-f]{32}", i)]
                picks = {int(k) for k in qs.get("n", "").split(",")[:PHOTO_MAX] if re.fullmatch(r"\d{1,3}", k)} \
                    if qs.get("n") else None
                return self.send_zip(ids, picks)
            if path == "/robots.txt":
                return self.send_body(ROBOTS, "text/plain; charset=utf-8")
            if path == "/sitemap.xml":
                return self.send_body(SITEMAP, "application/xml; charset=utf-8")
            if path == "/api/info":
                if qs.get("id"):
                    return self.send_json(*info_result(qs["id"]))
                track(ip, "lookup", qs.get("url", "")[:200])
                return self.send_json(*start_info(qs.get("url", ""), ip))
            if path == "/api/start":
                track(ip, "download", "%s  q=%s fmt=%s" % (qs.get("url", "")[:200], qs.get("q"), qs.get("fmt")))
                return self.send_json(*start_download(qs, ip))
            if path == "/api/speedlog":
                if not rate_ok(ip, "speedlog"):
                    return self.send_json(429, {"error": "Too many requests."})
                def num(k):
                    try:
                        return "%.1f" % max(0.0, min(100000.0, float(qs.get(k, ""))))
                    except ValueError:
                        return "?"
                track(ip, "speedtest", "down %s Mbps, up %s Mbps, ping %s ms" % (num("down"), num("up"), num("ping")))
                return self.send_json(200, {"ok": True})
            if path == "/admin":
                if not ADMIN_KEY:
                    return self.send_json(404, {"error": "Not found"})
                key = qs.get("key", "")
                # at most RATE_LIMITS["admin"] wrong keys per visitor; after that even the right key waits
                fails = [t for t in rate_hits.get((ip_key(ip), "admin"), []) if time.time() - t < RATE_LIMITS["admin"][1]]
                if len(fails) >= RATE_LIMITS["admin"][0] or \
                        not hmac.compare_digest(key.encode("utf-8"), ADMIN_KEY.encode("utf-8")):
                    if key:
                        rate_ok(ip, "admin")   # counts the wrong guess
                    return self.send_json(404, {"error": "Not found"})
                return self.send_body(admin_page(), "text/html; charset=utf-8", extra={"X-Robots-Tag": "noindex"})
            if path == "/api/status":
                return self.send_json(*get_status(qs.get("id", "")))
            if path == "/api/file":
                return self.send_file(qs.get("id", ""), srt=qs.get("srt") == "1", sub=qs.get("sub"), n=qs.get("n"))
            if path == "/api/aisubs":   # AI captions as a separate .srt file (long, streamed videos)
                if qs.get("id") and qs.get("file") == "1":
                    return self.send_file("", srt=True, ai_id=qs["id"])
                if qs.get("id"):
                    return self.send_json(*ai_srt_status(qs["id"]))
                track(ip, "ai captions", qs.get("url", "")[:200])
                return self.send_json(*start_ai_srt(qs, ip))
            if path == "/api/subfiles":   # caption files for a long (streamed) video
                if qs.get("id") and qs.get("n") is not None:
                    return self.send_file("", ai_id=qs["id"], n=qs["n"])
                if qs.get("id"):
                    return self.send_json(*sub_files_status(qs["id"]))
                track(ip, "caption files", qs.get("url", "")[:200])
                return self.send_json(*start_sub_files(qs, ip))
            if path == "/api/stream":
                return self.send_stream(qs.get("id", ""))
            if path == "/api/cancel":   # the Stop button: downloads, lookups and long-video streams
                return self.send_json(*cancel_job(qs.get("id", ""), ip))
            if path == "/api/sstatus":
                return self.send_json(*stream_status(qs.get("id", "")))
            if path == "/health":
                return self.send_body(b"ok warp=" + (b"on" if warp_up() else b"off") + b" cookies=" + (b"on" if cookies_on() else b"off") + b" chat=" + (b"claude" if ANTHROPIC_KEY else b"gemini" if GEMINI_KEY else b"off") + b" phone=" + (b"on" if NTFY_TOPIC else b"off") + b" ai_captions=" + (b"on" if GROQ_KEY else b"off") + (" disk_free_mb=%d busy=%d/%d" % (disk_free() // (1024 * 1024), waiting["lookup"], waiting["download"])).encode() + b" ytdlp=" + (ytdlp_info["version"] or "unknown").encode() + b" active=%d" % active_count(), "text/plain")
            if path.startswith(("/http:/", "/https:/")):
                return self.shortcut(path, u.query, ip)
            return self.send_json(404, {"error": "Not found"})
        except (BrokenPipeError, ConnectionResetError, socket.timeout):
            self.close_connection = True   # visitor went away or stopped reading
        except Exception:
            traceback.print_exc()
            try:
                self.send_json(500, {"error": "Internal server error"})
            except Exception:
                pass


if __name__ == "__main__":
    threading.Thread(target=housekeeping, daemon=True).start()
    threading.Thread(target=stay_awake, daemon=True).start()
    threading.Thread(target=mail_digest, daemon=True).start()
    threading.Thread(target=phone_alerts, daemon=True).start()
    threading.Thread(target=record_ytdlp_version, daemon=True).start()   # shown in /health
    egress_proxy()   # start the egress filter before any yt-dlp run
    if not WORKER_KEY:
        log("WORKER_KEY is not set: Worker-only features (/api/visit, X-ED-Client) are off")
    if IS_WIN:   # on Windows "reuse address" would let a second copy share the port instead of failing
        ThreadingHTTPServer.allow_reuse_address = False
    srv = ThreadingHTTPServer((BIND_HOST, PORT), Handler)
    srv.daemon_threads = True
    log("errordownloads running on port", PORT)
    try:
        srv.serve_forever()
    finally:
        with lock:
            for j in jobs.values():
                kill_tree(j["proc"])
                if j["conv"]:
                    kill_tree(j["conv"]["proc"])
            for j in info_jobs.values():
                kill_tree(j["proc"])

