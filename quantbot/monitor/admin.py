"""The owner's control panel ("ניהול"), the bot's side: his switches, his message to the phones, hidden articles, and what the AI costs.

  load(cfg, store)          before the jobs: settings and hidden articles from Supabase, kept in the database for a run without an answer
  setting(store, key)       a switch as the jobs read it
  spent(model, usage)       every AI call reports its tokens here; save_cost() keeps the sum per day
  broadcast(cfg, ...)       a message waiting to be sent, once
  panel(store, core, news)  owner/admin.json: state for the panel
"""
from __future__ import annotations

import logging
import threading
import urllib.error
from datetime import datetime, timedelta, timezone

from . import community as CM

log = logging.getLogger(__name__)
DEFAULTS = {"briefs_live": False, "telegram": True, "articles_day": 20, "events_day": 20}
LIMITS = {"articles_day": (0, 60), "events_day": (0, 60)}
PRICE = {"sonnet": (2.0, 10.0), "haiku": (1.0, 5.0)}      # dollars per million tokens, in and out. An estimate: the bill is in the Console
_LOCK, _USED = threading.Lock(), [0.0, 0]


def clean(raw: dict) -> dict:
    """Only known switches with sane values; anything else keeps its default."""
    out = dict(DEFAULTS)
    for k, d in DEFAULTS.items():
        v = raw.get(k)
        if isinstance(d, bool):
            out[k] = v if isinstance(v, bool) else d
        elif isinstance(v, (int, float)) and not isinstance(v, bool):
            out[k] = max(LIMITS[k][0], min(LIMITS[k][1], int(v)))
    return out


def load(cfg, store, rest=None) -> dict:
    if rest is None:
        from .push import _rest as rest
    try:
        rows = rest(cfg.url, cfg.service_key, "admin_settings?select=key,value") or []
        store.kv_set("settings", clean({r["key"]: r["value"] for r in rows}))
        store.kv_set("hidden_articles", [r["key"] for r in rest(cfg.url, cfg.service_key, "hidden_articles?select=key&limit=2000") or []])
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise
        print("admin: waiting for the database migration (20261226000000_admin.sql)", flush=True)
    return store.kv_get("settings", {}) or dict(DEFAULTS)


def setting(store, key: str):
    return (store.kv_get("settings", {}) or {}).get(key, DEFAULTS[key])


def hidden(store) -> set[str]:
    return set(store.kv_get("hidden_articles", []) or [])


# ---------------------------------------------------------------- what the AI costs
def spent(model: str, usage: dict | None) -> None:
    p = next((v for k, v in PRICE.items() if k in model), PRICE["sonnet"])
    u = usage or {}
    with _LOCK:
        _USED[0] += (int(u.get("input_tokens") or 0) * p[0] + int(u.get("output_tokens") or 0) * p[1]) / 1e6
        _USED[1] += 1


def save_cost(store, now: datetime | None = None) -> float:
    """Adds what this run used to today's sum (Israel day); keeps 62 days."""
    day = (now or datetime.now(timezone.utc)).astimezone(CM.IL).date().isoformat()
    with _LOCK:
        usd, calls = _USED
        _USED[:] = [0.0, 0]
    if calls:
        all_ = store.kv_get("ai_cost", {}) or {}
        all_[day] = round(all_.get(day, 0) + usd, 5)
        store.kv_set("ai_cost", dict(sorted(all_.items())[-62:]))
    return usd


# ---------------------------------------------------------------- a message to the phones
def broadcast(cfg, rest=None, send=None, owners_fn=None) -> int:
    """Messages the owner wrote. Each is taken once (new -> sending) before the first phone, so a failed run never sends it twice."""
    from . import push as P
    rest, send = rest or P._rest, send or P._send
    try:
        rows = rest(cfg.url, cfg.service_key, "admin_push?select=id,title,body,level&state=eq.new&order=id&limit=3") or []
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return 0
        raise
    if not rows:
        return 0
    subs = rest(cfg.url, cfg.service_key, "push_subs?select=endpoint,user_id,sub") or []
    lv = P.levels(rest(cfg.url, cfg.service_key, "subscriptions?select=user_id,plan,status,current_period_end") or [], datetime.now(timezone.utc).date().isoformat())
    for uid in (owners_fn or P.owners)(cfg.url, cfg.service_key):
        lv[uid] = 3
    priv, total = P.vapid_keys(cfg.service_key)[0], 0
    for m in rows:
        rest(cfg.url, cfg.service_key, f"admin_push?id=eq.{m['id']}", "PATCH", {"state": "sending"})
        n = 0
        for s in subs:
            if lv.get(s["user_id"], 0) < m["level"]:
                continue
            try:
                n += 200 <= send(s["sub"], {"title": m["title"], "body": m["body"], "url": P.APP, "tag": f"admin-{m['id']}"}, priv) < 300
            except Exception as exc:  # noqa: BLE001  (one phone never stops the others)
                log.info("broadcast: %s", type(exc).__name__)
        rest(cfg.url, cfg.service_key, f"admin_push?id=eq.{m['id']}", "PATCH", {"state": "sent", "sent": n})
        total += n
    return total


# ---------------------------------------------------------------- the panel's file
def panel(store, now: datetime | None = None) -> dict:
    from . import writers as WR
    now = now or datetime.now(timezone.utc)
    il = now.astimezone(CM.IL).date()
    WR.ensure_schema(store)
    hid = hidden(store)
    kind = {0: "telegram", 1: "site", 2: "fact", 3: "opinion"}
    arts = [{"k": r["key"], "h": r["headline"], "t": r["created"], "by": (WR.WRITERS.get(r["writer"]) or ("",))[0], "from": kind.get(r["web"], ""), "hid": r["key"] in hid}
            for r in store.rows("SELECT key, headline, created, writer, web FROM articles WHERE tries=0 ORDER BY created DESC LIMIT 60")]
    n = {k: 0 for k in kind.values()}
    for r in store.rows("SELECT web, COUNT(*) c FROM articles WHERE tries=0 AND day=? GROUP BY web", (il.isoformat(),)):
        n[kind.get(r["web"], "site")] += r["c"]
    try:
        ev = store.db.execute("SELECT COUNT(*) FROM co_events WHERE status='wait'").fetchone()[0]
    except Exception:  # noqa: BLE001  (no events yet)
        ev = 0
    cost = store.kv_get("ai_cost", {}) or {}
    names = {"morning": "סיכום הבוקר", "closing": "סיום המסחר"}
    return {"at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "settings": {**DEFAULTS, **(store.kv_get("settings", {}) or {})}, "arts": arts, "today": n, "events_wait": ev,
            "cost": [[d, round(cost.get(d, 0), 2)] for d in ((il - timedelta(days=i)).isoformat() for i in range(13, -1, -1))],
            "cost_since": min(cost, default=""), "month": round(sum(v for d, v in cost.items() if d[:7] == il.isoformat()[:7]), 2),
            "briefs": [{"n": names[e], "at": (store.kv_get(e, {}) or {}).get("at", ""), "h": (store.kv_get(e, {}) or {}).get("h", "")} for e in names]}
