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
import logging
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
}
TAB = {"econ": "econ", "videos": "videos", "analyses": "analyses", "news": "news", "insiders": "insiders", "watch": "watch",
       "inst": "inst", "options": "options", "reports": "fund"}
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
def _rest(url: str, key: str, path: str, method: str = "GET"):
    req = urllib.request.Request(f"{url}/rest/v1/{path}", method=method,
                                 headers={"apikey": key, "Authorization": f"Bearer {key}"})
    with urllib.request.urlopen(req, timeout=30) as r:  # noqa: S310
        raw = r.read()
        return json.loads(raw) if raw else None


def levels(subs: list[dict], today: str) -> dict:
    out = {}
    for s in subs:
        if s.get("status") == "active" and (s.get("current_period_end") or "")[:10] >= today:
            out[s["user_id"]] = PLAN_LEVEL.get(s.get("plan"), 0)
    return out


def _send(sub: dict, payload: dict, priv) -> int:
    """One Web Push; returns the HTTP status (404/410 = the device is gone)."""
    from pywebpush import webpush, WebPushException
    from py_vapid import Vapid
    v = Vapid(private_key=priv)
    try:
        r = webpush(subscription_info=sub, data=json.dumps(payload, ensure_ascii=False), vapid_private_key=v,
                    vapid_claims={"sub": SUBJECT}, ttl=6 * 3600)
        return getattr(r, "status_code", 201)
    except WebPushException as e:
        return getattr(e.response, "status_code", 0) or 0


def run_push(store: MonitorStore, cfg, analyses: list[dict], rest=_rest, send=_send) -> int:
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
    wls = {w["user_id"]: set(w.get("symbols") or []) for w in (rest(cfg.url, cfg.service_key, "watchlists?select=user_id,symbols") or [])}
    priv = vapid_keys(cfg.service_key)[0]
    sent = 0
    for s in subs:
        level, prefs = lv.get(s["user_id"], 0), s.get("prefs") or {}
        msgs = []
        for cat, (need, optional, _) in CATS.items():
            if cat == "watch" or level < need or (optional and prefs.get(cat) is False):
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
