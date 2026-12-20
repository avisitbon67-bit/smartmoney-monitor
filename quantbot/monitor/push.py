"""Push notifications to members' phones (Web Push), sent by the bot after each run.

Who gets what: each device that turned notifications on is a row in Supabase `push_subs` (endpoint, the
member, the subscription, prefs). A category is sent only when the member's plan includes it and the
member did not switch it off; videos and analyses cannot be switched off. "watch" = alerts on the
symbols in the member's own portfolio.

Volume: one notification per category per run at most (several items are summed up in it), only the
strong alerts, and nothing on the first run (no flood of the past).

Keys: the VAPID key pair is derived from the Supabase service-role key, so there is no extra secret to
keep; the public half goes into the page with the members config. Rotating the service key means
members turn notifications on again.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import logging
import urllib.error
import urllib.parse
import urllib.request

from .db import MonitorStore, now_utc

log = logging.getLogger(__name__)

SUBJECT = "mailto:avisitbon67@gmail.com"
# category: (plan level needed, can the member switch it off, title)
CATS = {
    "econ":     (0, True, "יומן כלכלי"),
    "videos":   (1, False, "סרטון חדש"),
    "analyses": (1, False, "ניתוח חדש"),
    "news":     (1, True, "חדשות"),
    "insiders": (2, True, "בעלי עניין"),
    "watch":    (2, True, "התיק שלי"),
    "inst":     (3, True, "מוסדיים"),
    "options":  (3, True, "אופציות חריגות"),
    "reports":  (3, True, "דוחות"),
    "price":    (0, True, "התראת מחיר"),     # the member's own price alerts (run_price_alerts), any plan
}
TAB = {"econ": "econ", "videos": "videos", "analyses": "analyses", "news": "news", "insiders": "insiders", "watch": "watch",
       "inst": "inst", "options": "options", "reports": "earn", "price": "watch"}
APP = "https://avisitbon67-bit.github.io/smartmoney-monitor/"
PLAN_LEVEL = {"news": 1, "insiders": 2, "pro": 3}


def alert_cat(typ: str) -> str | None:
    if typ.startswith("insider_"):
        return "insiders"
    if typ in ("holder_13d", "funds_flow"):
        return "inst"
    if typ.startswith("options"):
        return "options"
    if typ.startswith("report_"):
        return "reports"
    return None


# ---------- keys ----------
def vapid_keys(service_key: str):
    """(private key object, public key as base64url) derived from the service-role key."""
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives import serialization
    n = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
    seed = hmac.new(service_key.encode(), b"lords-alerts-vapid-v1", hashlib.sha256).digest()
    d = int.from_bytes(seed, "big") % (n - 1) + 1
    priv = ec.derive_private_key(d, ec.SECP256R1())
    pub = priv.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return priv, base64.urlsafe_b64encode(pub).decode().rstrip("=")


def vapid_public(service_key: str) -> str:
    return vapid_keys(service_key)[1] if service_key else ""


# ---------- what is new since the last run ----------
def collect(store: MonitorStore, since: str, analyses: list[dict]) -> dict:
    """New items per category: {"cat": [(title, body, symbol), ...]} plus alerts by symbol for "watch"."""
    out: dict[str, list] = {k: [] for k in CATS}
    by_sym: dict[str, list] = {}
    for a in store.rows("SELECT symbol, type, severity, text FROM alert_log WHERE logged_at > ? ORDER BY logged_at", (since,)):
        by_sym.setdefault(a["symbol"], []).append(a)
        c = alert_cat(a["type"])
        if c and (a["severity"] == "high" or a["type"] == "holder_13d"):
            out[c].append((a["symbol"], a["text"], a["symbol"]))
    try:
        for v in store.rows("SELECT caption, ts FROM videos WHERE ts > ? ORDER BY ts", (since[:19],)):
            out["videos"].append(("", (v["caption"] or "").split("\n")[0][:120], ""))
    except Exception:  # noqa: BLE001  (no videos table yet)
        pass
    try:
        for n in store.rows("SELECT headline, ts FROM tg_posts WHERE keep=1 AND ts > ? ORDER BY ts", (since[:19],)):
            out["news"].append(("", n["headline"], ""))
    except Exception:  # noqa: BLE001
        pass
    try:
        from .earnings import new_summaries
        out["reports"] = new_summaries(store, since)     # the earnings summary replaces the bare "report filed" alert
    except Exception:  # noqa: BLE001
        pass
    try:
        from .econ import due_alerts
        out["econ"] = due_alerts(store)
    except Exception:  # noqa: BLE001
        pass
    for a in analyses:
        if (a.get("ts") or "") > since:
            out["analyses"].append((a.get("sym", ""), a.get("title") or a.get("text", "")[:100], a.get("sym", "")))
    out["_by_sym"] = by_sym
    return out


def message(cat: str, items: list) -> dict:
    title = CATS[cat][2]
    if len(items) == 1:
        sym, body, _ = items[0]
        head = f"{title}: {sym}" if sym else title
        text = body
    else:
        syms = [s for s, _, _ in items if s]
        head = f"{title}: {len(items)} חדשים"
        text = " · ".join(dict.fromkeys(syms))[:120] if syms else items[0][1]
        if cat == "econ":
            head, text = f"{title}: {len(items)} אירועים בקרוב", " · ".join(b for _, b, _ in items)
    return {"title": head, "body": (text or "")[:180], "url": APP + "#" + TAB[cat], "tag": cat}


# ---------- Supabase ----------
def _rest(url: str, key: str, path: str, method: str = "GET", data: dict | None = None):
    h = {"apikey": key, "Authorization": f"Bearer {key}"}
    if data is not None:
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(f"{url}/rest/v1/{path}", method=method, headers=h,
                                 data=None if data is None else json.dumps(data).encode())
    with urllib.request.urlopen(req, timeout=30) as r:  # noqa: S310
        raw = r.read()
        return json.loads(raw) if raw else None


def owners(url: str, key: str, get=None) -> set:
    """User ids whose role is owner (set by the Grant owner workflow): they get every category, like Pro."""
    out, page = set(), 1
    while page < 50:
        if get is None:
            req = urllib.request.Request(f"{url}/auth/v1/admin/users?page={page}&per_page=200",
                                         headers={"apikey": key, "Authorization": f"Bearer {key}"})
            with urllib.request.urlopen(req, timeout=30) as r:  # noqa: S310
                users = (json.loads(r.read() or b"{}") or {}).get("users") or []
        else:
            users = get(page)
        out |= {u["id"] for u in users if (u.get("app_metadata") or {}).get("role") == "owner"}
        if len(users) < 200:
            return out
        page += 1
    return out


def levels(subs: list[dict], today: str) -> dict:
    out = {}
    for s in subs:
        if s.get("status") == "active" and (s.get("current_period_end") or "")[:10] >= today:
            out[s["user_id"]] = PLAN_LEVEL.get(s.get("plan"), 0)
    return out


# ---------- the store apps: Firebase Cloud Messaging (Android and iPhone) ----------
_FCM: dict = {}


def load_sa(raw: str) -> dict:
    """The service-account key, repaired if it was pasted from a phone: stray line breaks inside the values
    (an editor that wraps long lines) are removed and the private key is rebuilt as clean PEM."""
    sa = json.loads(raw, strict=False)
    for k, v in list(sa.items()):
        if isinstance(v, str) and k != "private_key":
            sa[k] = re.sub(r"\s+", "", v)
    pk = sa.get("private_key", "")
    m = re.search(r"-----BEGIN\s*([A-Z\s]+?)\s*-----(.*?)-----END", pk, re.S)
    if m:
        label = " ".join(m.group(1).split())
        body = re.sub(r"\s+|\\n", "", m.group(2))
        sa["private_key"] = f"-----BEGIN {label}-----\n" + "\n".join(body[i:i + 64] for i in range(0, len(body), 64)) + f"\n-----END {label}-----\n"
    return sa


def _fcm_token(sa: dict, now: int | None = None, post=None) -> str:
    """OAuth access token for FCM from the service-account key (FIREBASE_SERVICE_ACCOUNT secret), cached ~50 min."""
    import time
    now = now or int(time.time())
    if _FCM.get("tok") and _FCM.get("exp", 0) > now + 60:
        return _FCM["tok"]
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding
    b64 = lambda b: base64.urlsafe_b64encode(b).decode().rstrip("=")  # noqa: E731
    head = b64(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
    claim = b64(json.dumps({"iss": sa["client_email"], "scope": "https://www.googleapis.com/auth/firebase.messaging",
                            "aud": sa.get("token_uri", "https://oauth2.googleapis.com/token"), "iat": now, "exp": now + 3600}).encode())
    key = serialization.load_pem_private_key(sa["private_key"].encode(), password=None)
    sig = b64(key.sign(f"{head}.{claim}".encode(), padding.PKCS1v15(), hashes.SHA256()))
    body = urllib.parse.urlencode({"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": f"{head}.{claim}.{sig}"}).encode()
    if post is None:
        req = urllib.request.Request(sa.get("token_uri", "https://oauth2.googleapis.com/token"), data=body, method="POST",
                                     headers={"Content-Type": "application/x-www-form-urlencoded"})
        with urllib.request.urlopen(req, timeout=30) as r:  # noqa: S310
            js = json.loads(r.read())
    else:
        js = post(body)
    _FCM.update(tok=js["access_token"], exp=now + int(js.get("expires_in", 3600)) - 600)
    return _FCM["tok"]


def fcm_message(token: str, payload: dict) -> dict:
    return {"message": {"token": token,
                        "notification": {"title": payload["title"], "body": payload["body"]},
                        "data": {"url": payload["url"], "tag": payload["tag"]},
                        "android": {"notification": {"tag": payload["tag"], "icon": "ic_stat_notify"}},
                        "apns": {"payload": {"aps": {"thread-id": payload["tag"], "sound": "default"}}}}}


def _send_fcm(token: str, payload: dict) -> int:
    import os
    raw = os.environ.get("FIREBASE_SERVICE_ACCOUNT", "").strip()
    if not raw:
        return 0                                  # store apps not set up yet: skip quietly
    sa = load_sa(raw)                           # a key pasted from a phone may carry stray line breaks
    req = urllib.request.Request(f"https://fcm.googleapis.com/v1/projects/{sa['project_id']}/messages:send", method="POST",
                                 data=json.dumps(fcm_message(token, payload), ensure_ascii=False).encode(),
                                 headers={"Authorization": "Bearer " + _fcm_token(sa), "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:  # noqa: S310
            return r.status
    except urllib.error.HTTPError as e:
        return 404 if e.code == 404 else e.code   # 404 UNREGISTERED: the app was removed from that phone


def _send(sub: dict, payload: dict, priv) -> int:
    """One push; returns the HTTP status (404/410 = the device is gone). Store apps go through FCM, browsers Web Push."""
    if isinstance(sub, dict) and sub.get("fcm"):
        return _send_fcm(sub["fcm"], payload)
    from pywebpush import webpush, WebPushException
    from py_vapid import Vapid
    v = Vapid(private_key=priv)
    try:
        r = webpush(subscription_info=sub, data=json.dumps(payload, ensure_ascii=False), vapid_private_key=v,
                    vapid_claims={"sub": SUBJECT}, ttl=6 * 3600,
                    headers={"Urgency": "high"})   # deliver at once, even when the phone is idle
        return getattr(r, "status_code", 201)
    except WebPushException as e:
        return getattr(e.response, "status_code", 0) or 0


def run_push(store: MonitorStore, cfg, analyses: list[dict], rest=_rest, send=_send, owners_fn=None) -> int:
    """Send this run's notifications. Returns how many went out."""
    if not cfg.enabled:
        return 0
    since = store.kv_get("push_since")
    now = now_utc()
    store.kv_set("push_since", now)
    if not since:
        return 0                                  # first run: start from now
    new = collect(store, since, analyses)
    by_sym = new.pop("_by_sym")
    if not any(new.values()) and not by_sym:
        return 0
    subs = rest(cfg.url, cfg.service_key, "push_subs?select=endpoint,user_id,sub,prefs") or []
    if not subs:
        return 0
    lv = levels(rest(cfg.url, cfg.service_key, "subscriptions?select=user_id,plan,status,current_period_end") or [], now[:10])
    if owners_fn is None and rest is _rest:
        owners_fn = owners
    try:
        for uid in (owners_fn(cfg.url, cfg.service_key) if owners_fn else ()):
            lv[uid] = 3                           # the owner sees everything, so is told about everything
    except Exception:  # noqa: BLE001  (without the list, the owner is treated by plan)
        pass
    wls = {w["user_id"]: set(w.get("symbols") or []) for w in (rest(cfg.url, cfg.service_key, "watchlists?select=user_id,symbols") or [])}
    priv = vapid_keys(cfg.service_key)[0]
    sent = 0
    for s in subs:
        level, prefs = lv.get(s["user_id"], 0), s.get("prefs") or {}
        msgs = []
        for cat, (need, optional, _) in CATS.items():
            if cat in ("watch", "price") or level < need or (optional and prefs.get(cat) is False):
                continue
            if new[cat]:
                msgs.append(message(cat, new[cat]))
        if level >= CATS["watch"][0] and prefs.get("watch") is not False:
            mine = [(sym, a["text"], sym) for sym in wls.get(s["user_id"], ()) for a in by_sym.get(sym, [])]
            if mine:
                msgs.append(message("watch", mine))
        for m in msgs:
            code = send(s["sub"], m, priv)
            if code in (404, 410):                # the device unsubscribed: forget it
                rest(cfg.url, cfg.service_key, "push_subs?endpoint=eq." + urllib.parse.quote(s["endpoint"], safe=""), "DELETE")
                break
            sent += 200 <= code < 300
    return sent


# ---------- price alerts: "tell me when AAPL reaches $200" ----------
def price_hit(a: dict, price: float) -> bool:
    t = float(a["target"])
    return price >= t if a["dir"] == "up" else price <= t


def price_message(sym: str, a: dict, price: float) -> dict:
    up = a["dir"] == "up"
    return {"title": f"התראת מחיר: {sym}",
            "body": f"{sym} {'עלתה' if up else 'ירדה'} ל-${price:,.2f}. היעד שלך: ${float(a['target']):,.2f}.",
            "url": APP + "#s=" + urllib.parse.quote(sym), "tag": "price-" + sym}


def _yahoo_quotes(symbols: list[str]) -> dict[str, float]:
    from .prices import YFinancePrices
    return {s: p for s, (p, _) in YFinancePrices().quotes(symbols).items()}


def run_price_alerts(cfg, rest=_rest, send=_send, quotes=_yahoo_quotes) -> int:
    """Check every open price alert against the latest price (Yahoo, ~15 min delayed); a reached alert is pushed
    to the member's devices once and stamped fired. Returns how many alerts fired."""
    if not cfg.enabled:
        return 0
    open_ = rest(cfg.url, cfg.service_key, "price_alerts?select=id,user_id,symbol,target,dir&fired_at=is.null&limit=5000") or []
    if not open_:
        return 0
    px = quotes(sorted({a["symbol"] for a in open_}))
    hits = [(a, px[a["symbol"]]) for a in open_ if px.get(a["symbol"]) and price_hit(a, px[a["symbol"]])]
    if not hits:
        return 0
    users = sorted({a["user_id"] for a, _ in hits})
    subs = rest(cfg.url, cfg.service_key, "push_subs?select=endpoint,user_id,sub,prefs&user_id=in.(" + ",".join(users) + ")") or []
    priv = vapid_keys(cfg.service_key)[0]
    now, gone = now_utc(), set()
    for a, p in hits:
        rest(cfg.url, cfg.service_key, f"price_alerts?id=eq.{int(a['id'])}", "PATCH", {"fired_at": now, "fired_price": round(p, 4)})
        msg = price_message(a["symbol"], a, p)
        for s in subs:
            if s["user_id"] != a["user_id"] or s["endpoint"] in gone or (s.get("prefs") or {}).get("price") is False:
                continue
            if send(s["sub"], msg, priv) in (404, 410):     # the device unsubscribed: forget it
                gone.add(s["endpoint"])
                rest(cfg.url, cfg.service_key, "push_subs?endpoint=eq." + urllib.parse.quote(s["endpoint"], safe=""), "DELETE")
    return len(hits)
