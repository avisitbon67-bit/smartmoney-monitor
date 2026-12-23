"""העובדות של אבי: facts the owner types in the app (what happened, in his own words, and who reported it).

  sync(cfg, store)            before the jobs: the table owner_facts (Supabase) -> my_facts here. A deleted fact takes its article with it
  waiting(store) / source()   what the desks write next, and everything an article may say: the fact and our own figures on the company
  as_items(store, since)      the same facts for the closing report and for the morning brief
  report(cfg, store)          after the jobs: "written" or "failed" back to the owner's screen
The link is a credit only: the bot never opens it.
"""
from __future__ import annotations

import json
import re
import urllib.error
from datetime import datetime, time, timedelta, timezone

from . import community as CM
from .db import MonitorStore

FACT_DAY = 25                                             # articles from the owner's facts per Israel day
KEEP_DAYS = 14
SCHEMA = """CREATE TABLE IF NOT EXISTS my_facts (id INTEGER PRIMARY KEY, created TEXT, at TEXT, body TEXT, src TEXT, url TEXT, syms TEXT,
  state TEXT DEFAULT 'new', head TEXT DEFAULT '', sent TEXT DEFAULT 'new');"""


def ensure_schema(store: MonitorStore) -> None:
    store.db.executescript(SCHEMA)


def _t(s: str) -> datetime:
    d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def happened(created: datetime, during: bool) -> datetime:
    """When the event was: 'during the last trading session' is before that session's close, whenever it was typed."""
    if not during:
        return created
    d = created.astimezone(CM.NY).date()
    while not CM.trading_day(d) or created < datetime.combine(d, time(9, 30), CM.NY):
        d -= timedelta(days=1)
    close = datetime.combine(d, time(13 if d.isoformat() in CM.NYSE_HALF else 16), CM.NY)
    return min(created, (close - timedelta(minutes=1)).astimezone(timezone.utc))


def sync(cfg, store: MonitorStore, rest=None, now: datetime | None = None) -> int:
    """New facts in, deleted ones out. Returns how many are new."""
    if rest is None:
        from .push import _rest as rest
    ensure_schema(store)
    since = ((now or datetime.now(timezone.utc)) - timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        rows = rest(cfg.url, cfg.service_key, f"owner_facts?select=id,created_at,body,src,url,syms,during,state&created_at=gte.{since}&order=id&limit=1000") or []
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            print("facts: waiting for the database migration (20261225000000_owner_facts.sql)", flush=True)
            return 0
        raise
    have = {r["id"] for r in store.rows("SELECT id FROM my_facts")}
    fresh = [r for r in rows if r["id"] not in have]
    for r in fresh:
        created = _t(r["created_at"])
        syms = [s for s in re.split(r"[\s,]+", str(r.get("syms") or "").upper()) if re.fullmatch(r"[A-Z]{1,5}(?:[.-][A-Z])?", s)]
        store.db.execute("INSERT INTO my_facts (id, created, at, body, src, url, syms, state, sent) VALUES (?,?,?,?,?,?,?,?,?)",
                         (r["id"], created.isoformat(), happened(created, bool(r.get("during"))).isoformat(), " ".join(str(r["body"]).split())[:500], str(r["src"]).strip()[:60],
                          str(r.get("url") or "")[:500], json.dumps([s.replace(".", "-") for s in syms][:3]), r.get("state") or "new", r.get("state") or "new"))
    from .writers import ensure_schema as articles
    articles(store)
    for i in have - {r["id"] for r in rows}:
        store.db.execute("DELETE FROM my_facts WHERE id=?", (i,))
        if i > min((r["id"] for r in rows), default=0) or not rows:
            store.db.execute("DELETE FROM articles WHERE key=?", (f"fact/{i}",))
    store.db.commit()
    return len(fresh)


def company_lines(store: MonitorStore, sym: str) -> list[str]:
    """What the app itself knows about the company: price, last quarter, last filings."""
    c = next((c for c in store.companies() if c["symbol"] == sym), None)
    if not c:
        return []
    out = [f"החברה: {c['title']} ({sym})"]
    px = store.rows("SELECT date, close FROM px_daily WHERE symbol=? AND close IS NOT NULL ORDER BY date DESC LIMIT 22", (sym,))
    if len(px) > 1:
        out.append(f"המניה נסגרה ב-{px[0]['date'][8:10]}.{px[0]['date'][5:7]} במחיר {px[0]['close']:.2f} דולר, שינוי של {(px[0]['close'] / px[1]['close'] - 1) * 100:+.1f}% באותו יום מסחר")
    if len(px) > 21:
        out.append(f"שינוי בחודש האחרון: {(px[0]['close'] / px[21]['close'] - 1) * 100:+.1f}%")
    q = store.rows("SELECT period_end, value FROM fundamentals WHERE symbol=? AND metric='revenue' ORDER BY period_end DESC LIMIT 5", (sym,))
    if q:
        yoy = f", {(q[0]['value'] / q[4]['value'] - 1) * 100:+.1f}% לעומת הרבעון המקביל" if len(q) > 4 and q[4]["value"] else ""
        out.append(f"הכנסות ברבעון שהסתיים ב-{q[0]['period_end']}, מהדיווח ל-SEC: {q[0]['value'] / 1e9:.1f} מיליארד דולר{yoy}")
    from .events import ensure_schema as ev
    ev(store)
    for e in store.rows("SELECT filed, t, x FROM co_events WHERE symbol=? AND status='show' ORDER BY filed DESC LIMIT 2", (sym,)):
        out.append(f"דיווח של החברה ל-SEC מ-{e['filed']}: {e['t']}. {e['x']}")
    return out


def source(store: MonitorStore, f: dict) -> str:
    lines = [x for s in json.loads(f["syms"]) for x in company_lines(store, s)]
    return f"העובדה (דווחה על ידי {f['src']}): {f['body']}" + ("\n\nנתונים מהאפליקציה:\n" + "\n".join(lines) if lines else "")


def waiting(store: MonitorStore, now: datetime, limit: int) -> list[dict]:
    """Facts of the last two days without an article, oldest first, in the shape the desks take."""
    ensure_schema(store)
    from .writers import TRIES
    since = (now - timedelta(hours=48)).isoformat()
    rows = store.rows("SELECT f.* FROM my_facts f LEFT JOIN articles a ON a.key='fact/' || f.id WHERE f.created > ? AND f.state='new' "
                      "AND (a.key IS NULL OR (a.tries > 0 AND a.tries < ?)) ORDER BY f.id LIMIT ?", (since, TRIES, max(0, limit)))
    return [{"key": f"fact/{r['id']}", "title": r["body"][:160], "text": source(store, r), "url": r["url"], "link": "", "web": 2, "src": r["src"],
             "country": "", "fact": True} for r in rows]


def as_items(store: MonitorStore, since: datetime) -> list[dict]:
    """The facts since then, in the shape of the official releases."""
    ensure_schema(store)
    return [{"key": f"fact/{r['id']}", "title": r["body"], "text": "", "url": r["url"], "src": r["src"], "ts": _t(r["at"]), "syms": json.loads(r["syms"]), "own": True}
            for r in store.rows("SELECT * FROM my_facts ORDER BY id DESC LIMIT 60") if _t(r["at"]) >= since]


def report(cfg, store: MonitorStore, rest=None) -> int:
    """What became of each fact, for the owner's screen."""
    if rest is None:
        from .push import _rest as rest
    from .writers import TRIES
    ensure_schema(store)
    n = 0
    for r in store.rows("SELECT f.id, f.sent, a.tries, a.headline FROM my_facts f JOIN articles a ON a.key='fact/' || f.id"):
        state = "done" if not r["tries"] else "fail" if r["tries"] >= TRIES else "new"
        if state == r["sent"]:
            continue
        rest(cfg.url, cfg.service_key, f"owner_facts?id=eq.{r['id']}", "PATCH", {"state": state, "head": r["headline"] or ""})
        store.db.execute("UPDATE my_facts SET state=?, head=?, sent=? WHERE id=?", (state, r["headline"] or "", state, r["id"]))
        n += 1
    store.db.commit()
    return n
