"""The bot: a scheduler thread that runs the collectors on their intervals, plus a small local web
server for the panel (http://127.0.0.1:8050). Standard library only."""
from __future__ import annotations

import hmac
import json
import logging
import socket
import threading
import time
import traceback
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import collectors as C
from . import wide as W
from .community import trading_day
from . import videos as V
from . import course as CO
from . import graphics as GR
from . import news as NW
from . import events as CE
from . import writers as WR
from . import econ as EC
from . import earnings as ER
from . import ideas as AI
from .config import MonitorConfig, is_local
from .db import MonitorStore
from .payload import build_parts
from .universe import all_symbols

log = logging.getLogger(__name__)
HTML = Path(__file__).with_name("dashboard.html")
# The next design, published side by side as preview.html until it is approved (production stays index.html).
HTML_NEXT = Path(__file__).with_name("dashboard_next.html")
JOBS = ("quotes", "prices", "insiders", "holders", "funds_13f", "options", "reports", "wide", "videos", "course", "news", "writers", "indices", "econ", "earn", "events", "ai")


def ui_version() -> str:
    import hashlib
    return hashlib.sha1(HTML.read_bytes()).hexdigest()[:10]


def render_html(payload: dict | None, mode: str = "server", auth: dict | None = None, template: Path | None = None) -> str:
    """Panel HTML. With a payload the data is embedded (single-file export); otherwise the page loads
    api/data (bot on a computer, mode "server") or data.json next to it (cloud site, mode "static").
    ``template`` renders another design (the preview); it never triggers the auto-reload to production."""
    html = (template or HTML).read_text(encoding="utf-8")
    data = "null" if payload is None else json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    return (html.replace("/*__DATA__*/null", data).replace('/*__MODE__*/"server"', json.dumps(mode))
            .replace('/*__UI__*/""', json.dumps("" if template else ui_version()))
            .replace("/*__AUTH__*/null", json.dumps(auth) if auth else "null"))


def post_run(store: MonitorStore, cfg: MonitorConfig) -> dict:
    """After collecting: remember every alert (track record) and push the important new ones to Telegram."""
    import os

    from .notify import notify_new
    from .trackrecord import log_alerts

    out = {"logged": 0, "sent": 0}
    try:
        core = build_parts(store, cfg, with_track=False)["core"]
        out["logged"] = log_alerts(store, core["alerts"])
        out["sent"] = notify_new(cfg, store, panel_url=os.environ.get("PANEL_URL", ""))
    except Exception as exc:  # noqa: BLE001 - reporting must never break collection
        log.error("post-run failed: %s", exc)
    return out


class Scheduler:
    def __init__(self, cfg: MonitorConfig, client=None, options_provider=None, price_provider=None):
        self.cfg, self.client, self.options_provider = cfg, client, options_provider
        self.price_provider = price_provider
        self.stop = threading.Event()
        self.wake = threading.Event()
        self.forced: set[str] = set()
        self.next_run: dict[str, datetime] = {j: datetime.now(timezone.utc) for j in JOBS}
        self.lock = threading.Lock()

    def interval(self, job: str) -> int:
        return int(getattr(self.cfg.intervals, job))

    def run_job(self, store: MonitorStore, job: str, force: bool = False) -> None:
        if job == "options":
            C.drop_holiday_options(store)
        if job == "options" and not force and not C.market_open():
            # outside market hours: one end-of-day snapshot, then sleep until the next session
            done = store.db.execute("SELECT 1 FROM opt_daily WHERE asof=? LIMIT 1",
                                    (datetime.now(C.NY).date().isoformat(),)).fetchone()
            if done or not trading_day(datetime.now(C.NY).date()) or datetime.now(C.NY).hour < 16:
                return
        from . import admin
        if job in admin.WRITING and admin.paused(store):      # the owner pressed stop: nothing new is written
            return
        store.job_start(job)
        try:
            client = self.client or C.make_client(self.cfg)
            self.client = client
            synced = store.kv_get("companies_synced", "")
            stale = not synced or datetime.fromisoformat(synced) < datetime.now(timezone.utc) - timedelta(days=7)
            # resync when the universe list changes (a ticker without an SEC CIK is dropped, so compare the list itself)
            changed = store.kv_get("companies_universe") != sorted(all_symbols(self.cfg.universe))
            if changed or stale:
                C.sync_companies(client, store, self.cfg)      # ticker -> CIK, weekly
                store.kv_set("companies_synced", datetime.now(timezone.utc).isoformat())
                store.kv_set("companies_universe", sorted(all_symbols(self.cfg.universe)))
            n = {"quotes": lambda: C.job_quotes(store, self.cfg, self.price_provider, force=force),
                 "prices": lambda: C.job_prices(store, self.cfg, self.price_provider),
                 "insiders": lambda: C.job_insiders(client, store, self.cfg),
                 "holders": lambda: C.job_holders(client, store, self.cfg),
                 "funds_13f": lambda: C.job_funds(client, store, self.cfg),
                 "options": lambda: C.job_options(store, self.cfg, self.options_provider),
                 "wide": lambda: W.job_wide(client, store, self.cfg, self.price_provider),
                 "videos": lambda: V.job_videos(store, self.cfg),
                 "course": lambda: CO.job_course(store, self.cfg),
                 "news": lambda: NW.job_news(store),
                 "writers": lambda: (WR.job_writers(store, self.cfg, client=client), GR.job_graphics(store))[0],
                 "indices": lambda: C.job_indices(store, self.cfg, self.price_provider),
                 "econ": lambda: EC.job_econ(store, self.cfg),
                 "earn": lambda: ER.job_earn(store, client, self.cfg),
                 "events": lambda: CE.job_events(store, client, self.cfg),
                 "ai": lambda: AI.job_ai(store, self.cfg),
                 "reports": lambda: C.job_reports(client, store, self.cfg)}[job]()
            store.job_end(job, True, n, f"{n} new rows")
        except Exception as exc:  # noqa: BLE001 - a failing job must not kill the bot
            log.error("job %s failed: %s", job, exc)
            log.debug(traceback.format_exc())
            store.job_end(job, False, 0, str(exc))

    def loop(self) -> None:
        store = MonitorStore(self.cfg.db_path)     # own connection: sqlite objects stay in their thread
        try:
            while not self.stop.is_set():
                now = datetime.now(timezone.utc)
                with self.lock:
                    forced, self.forced = self.forced, set()
                ran = False
                for job in JOBS:
                    if job in forced or now >= self.next_run[job]:
                        self.run_job(store, job, force=job in forced)
                        ran = True
                        self.next_run[job] = datetime.now(timezone.utc) + timedelta(minutes=self.interval(job))
                        if self.stop.is_set():
                            break
                if ran:
                    post_run(store, self.cfg)
                self.wake.wait(20)
                self.wake.clear()
        finally:
            store.close()

    def trigger(self, job: str) -> bool:
        if job not in JOBS and job != "all":
            return False
        with self.lock:
            self.forced |= set(JOBS) if job == "all" else {job}
        self.wake.set()
        return True


STATIC = Path(__file__).with_name("static")
STATIC_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".woff2": "font/woff2", ".webmanifest": "application/manifest+json", ".js": "text/javascript"}
COOKIE = "smm_token"


def make_handler(cfg: MonitorConfig, scheduler: Scheduler | None):
    token = cfg.access_token
    cache = {"t": 0.0, "parts": None}
    lock = threading.Lock()

    def parts() -> dict:
        with lock:
            if cache["parts"] is None or time.monotonic() - cache["t"] > 60:
                store = MonitorStore(cfg.db_path)
                try:
                    cache["parts"] = build_parts(store, cfg)
                finally:
                    store.close()
                cache["t"] = time.monotonic()
            return cache["parts"]

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):  # quiet
            log.debug("http " + fmt, *args)

        def _send(self, code: int, body, ctype: str, headers: dict | None = None) -> None:
            raw = body if isinstance(body, bytes) else body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype + ("" if ctype.startswith("image/") else "; charset=utf-8"))
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(raw)

        # ---- access code (phone mode). Icons, manifest and service worker hold no data and stay open,
        # because browsers fetch the manifest without cookies.
        def _authorized(self) -> bool:
            if not token:
                return True
            cookies = SimpleCookie(self.headers.get("Cookie", ""))
            got = cookies[COOKIE].value if COOKIE in cookies else ""
            return hmac.compare_digest(got.encode(), token.encode())

        def _login_from_query(self) -> bool:
            q = parse_qs(urlsplit(self.path).query)
            got = (q.get("token") or [""])[0]
            if token and got and hmac.compare_digest(got.encode(), token.encode()):
                secure = "; Secure" if self.headers.get("X-Forwarded-Proto") == "https" else ""
                self._send(302, "", "text/plain", {
                    "Location": "/",
                    "Set-Cookie": f"{COOKIE}={token}; Path=/; Max-Age=31536000; HttpOnly; SameSite=Strict{secure}"})
                return True
            return False

        def do_GET(self):
            path = urlsplit(self.path).path
            if path == "/sw.js":
                return self._send(200, (STATIC / "sw.js").read_bytes(), "text/javascript", {"Service-Worker-Allowed": "/"})
            if path.startswith("/static/"):
                f = (STATIC / path[len("/static/"):]).resolve()
                if f.parent != STATIC.resolve() or not f.is_file() or f.suffix not in STATIC_TYPES:
                    return self._send(404, "not found", "text/plain")
                return self._send(200, f.read_bytes(), STATIC_TYPES[f.suffix])
            if self._login_from_query():
                return None
            if not self._authorized():
                if path in ("/", "/index.html"):
                    return self._send(401, LOGIN_HTML, "text/html")
                return self._send(401, json.dumps({"error": "unauthorized"}), "application/json")
            if path in ("/", "/index.html"):
                return self._send(200, render_html(None), "text/html")
            if path == "/api/data":
                p = dict(parts()["core"])
                if scheduler:
                    p["next_run"] = {k: v.isoformat() for k, v in scheduler.next_run.items()}
                return self._send(200, json.dumps(p, ensure_ascii=False), "application/json")
            if path.startswith("/api/part/"):
                name = path[len("/api/part/"):].removesuffix(".json")
                got = parts().get(name)
                if got is None or name == "core":
                    return self._send(404, json.dumps({"error": "no such part"}), "application/json")
                return self._send(200, json.dumps(got, ensure_ascii=False), "application/json")
            return self._send(404, "not found", "text/plain")

        def do_POST(self):
            if not self._authorized():
                return self._send(401, json.dumps({"error": "unauthorized"}), "application/json")
            # same-origin only: block other sites from poking the bot through the user's browser
            origin = self.headers.get("Origin", "")
            host = self.headers.get("Host", "")
            if origin and not origin.endswith("//" + host):
                return self._send(403, "forbidden", "text/plain")
            if self.path.startswith("/api/run/") and scheduler:
                ok = scheduler.trigger(self.path.rsplit("/", 1)[-1])
                cache["parts"] = None
                return self._send(200 if ok else 400, json.dumps({"ok": ok}), "application/json")
            return self._send(404, "not found", "text/plain")

    return Handler


LOGIN_HTML = """<!DOCTYPE html><html lang="he" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Lord's Alerts · כניסה</title>
<meta name="theme-color" content="#0c1115"><link rel="manifest" href="static/manifest.webmanifest">
<link rel="apple-touch-icon" href="static/apple-touch-icon.png">
<style>body{margin:0;min-height:100vh;display:grid;place-items:center;background:#1f262c;color:#dbe6f0;font:16px system-ui,Arial}
form{display:grid;gap:12px;width:min(340px,88vw);text-align:center}img{width:72px;margin:auto}
input,button{font:inherit;padding:12px;border-radius:8px;border:1px solid #223041;background:#111821;color:#dbe6f0;text-align:center}
button{background:#e8b04a;color:#1a1300;font-weight:700;border:0}p{color:#7f93a8;font-size:13px;line-height:1.5}</style></head>
<body><form method="get" action="/"><img src="static/icon-192.png" alt=""><b>Lord's Alerts</b>
<input name="token" placeholder="קוד גישה" autocomplete="current-password" required><button>כניסה</button>
<p>הקוד מופיע במחשב שמריץ את הבוט, אחרי הפקודה <bdi dir="ltr">serve --phone</bdi>. סריקת הברקוד שם מכניסה אוטומטית.</p></form></body></html>"""


def lan_ip() -> str:
    """This machine's address on the local network (no packet is sent)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def print_phone_link(url: str) -> None:
    print("\n  open on the phone (same Wi-Fi):\n  " + url + "\n")
    try:
        import qrcode  # optional: pip install qrcode

        qr = qrcode.QRCode(border=1)
        qr.add_data(url)
        qr.print_ascii(invert=True)
    except ImportError:
        print("  (pip install qrcode to show a QR code here)")
    print("  then: Android Chrome > menu > Install app / Add to Home screen;"
          " iPhone Safari > Share > Add to Home Screen\n")


def serve(cfg: MonitorConfig, run_bot: bool = True) -> None:
    if not is_local(cfg.host) and len(cfg.access_token) < 16:
        raise SystemExit("refusing to listen beyond this machine without an access code: use `serve --phone` "
                         "or set access_token (16+ characters) in monitor.toml")
    sched = Scheduler(cfg) if run_bot else None
    if sched:
        threading.Thread(target=sched.loop, name="monitor-bot", daemon=True).start()
    httpd = ThreadingHTTPServer((cfg.host, cfg.port), make_handler(cfg, sched))
    print(f"panel: http://127.0.0.1:{cfg.port}   (Ctrl+C to stop)")
    if not is_local(cfg.host):
        print_phone_link(f"http://{lan_ip()}:{cfg.port}/?token={cfg.access_token}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if sched:
            sched.stop.set()
            sched.wake.set()
        httpd.server_close()
        time.sleep(0.2)
