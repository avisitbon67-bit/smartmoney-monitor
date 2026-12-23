"""Earnings ("דוחות"): who reports this week and next, and a Hebrew summary of each results release.

The dates come from the earnings calendar the prices job keeps for the tracked companies (Yahoo). Every date
seen is kept in earn_events, so a company stays in its week after Yahoo moves on to the next quarter.
Every run, the companies due today (or in the last few days) without a summary are checked on SEC EDGAR for
a results announcement (8-K, item 2.02). Its press release (exhibit 99.1) is summarised by AI in Hebrew:
revenue, EPS, guidance and the main points, only numbers from the release, no recommendations.
"""
from __future__ import annotations

import html
import json
import logging
import os
import re
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .db import MonitorStore

log = logging.getLogger(__name__)
MODEL = "claude-haiku-5-5"
ET = ZoneInfo("America/New_York")
SCHEMA = """CREATE TABLE IF NOT EXISTS earn_events (symbol TEXT, date TEXT, accession TEXT, url TEXT, filed TEXT,
  summary TEXT, done_at TEXT, est TEXT, est_day TEXT, PRIMARY KEY (symbol, date));"""


def ensure_schema(store: MonitorStore) -> None:
    store.db.executescript(SCHEMA)
    cols = {r[1] for r in store.db.execute("PRAGMA table_info(earn_events)")}
    for c in ("est", "est_day"):
        if c not in cols:
            store.db.execute(f"ALTER TABLE earn_events ADD COLUMN {c} TEXT")


def today_et(now: datetime | None = None) -> date:
    return (now or datetime.now(timezone.utc)).astimezone(ET).date()


def strip_html(s: str) -> str:
    s = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", s)
    s = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>|</li>", "\n", s)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(s).replace("\xa0", " ")
    s = re.sub(r"[ \t]+", " ", s)
    return re.sub(r"\n\s*\n+", "\n", s).strip()


def pick_exhibit(names: list[tuple[str, int]], primary: str) -> str:
    """The press release of an 8-K: exhibit 99.1 by name, else the largest other .htm, else the 8-K itself."""
    htm = [(n, sz) for n, sz in names if n.lower().endswith((".htm", ".html")) and "index" not in n.lower()]
    for pat in (r"ex-?99[-_.]?0?1\b|ex99[-_.]?1|ex991|exhibit99[-_.]?1", r"ex-?99|exhibit99|press|earnings|pr\b"):
        hit = [(n, sz) for n, sz in htm if re.search(pat, n.lower())]
        if hit:
            return max(hit, key=lambda x: x[1])[0]
    other = [(n, sz) for n, sz in htm if n != primary]
    return max(other, key=lambda x: x[1])[0] if other else primary


def release_text(client, cik: int, accession: str, primary: str) -> tuple[str, str]:
    base = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}/"
    try:
        idx = json.loads(client._get(base + "index.json"))
        names = [(it.get("name", ""), int(it.get("size") or 0)) for it in (idx.get("directory") or {}).get("item", [])]
    except Exception:  # noqa: BLE001
        names = []
    doc = pick_exhibit(names, primary) if names else primary
    return strip_html(client._get(base + doc))[:14000], base + doc


NUMS = {"rev_usd": "ההכנסות ברבעון בדולרים, מספר מלא (למשל 12300000000)",
        "eps_adj": "רווח מותאם למניה מדולל (non-GAAP) אם מופיע", "eps_gaap": "רווח GAAP למניה מדולל",
        "g_rev_lo": "תחזית ההכנסות של החברה: הקצה הנמוך בדולרים, מספר מלא", "g_rev_hi": "תחזית ההכנסות: הקצה הגבוה בדולרים",
        "g_eps_lo": "תחזית הרווח למניה (מותאם אם יש): הקצה הנמוך", "g_eps_hi": "תחזית הרווח למניה: הקצה הגבוה"}
FIELDS = {"g_period": "q אם התחזית היא לרבעון הבא, y אם לשנת הכספים הנוכחית, ריק אם אין תחזית מספרית", "h": "כותרת קצרה, עד 80 תווים", "rev": "ההכנסות ברבעון, למשל $12.3B", "rev_yoy": "שינוי ההכנסות לעומת הרבעון המקביל אשתקד באחוזים, למשל +15% (חשב מהמספרים שבהודעה אם צריך)",
          "eps": "מספר אחד בלבד: הרווח למניה המותאם אם יש, אחרת GAAP, למשל $1.23", "eps_note": "מילה אחת: מותאם או GAAP", "guide": "תחזית החברה לתקופה הבאה, עד 120 תווים, או ריק",
          "tone": "pos אם התוצאות השתפרו לעומת אשתקד, neg אם הורעו, אחרת ריק"}


def summarise(symbol: str, name: str, text: str, key: str) -> dict | None:
    """One forced tool call, so the answer is always valid JSON (Hebrew quotes like מנכ"ל can't break it)."""
    props = {k: {"type": "string", "description": d} for k, d in FIELDS.items()}
    props.update({k: {"type": "number", "description": d} for k, d in NUMS.items()})
    props["pts"] = {"type": "array", "items": {"type": "string"}, "description": "עד 3 נקודות עיקריות קצרות"}
    tool = {"name": "earnings_summary", "description": "סיכום הודעת התוצאות",
            "input_schema": {"type": "object", "properties": props, "required": ["h", "rev", "eps", "pts"]}}
    prompt = ("לפניך הודעת תוצאות רבעוניות של חברה אמריקאית. סכם אותה בעברית, במילים שלך (אל תעתיק משפטים). "
              "אל תשווה לציפיות האנליסטים (אין לך אותן) ואל תכתוב 'מעל/מתחת לצפי'. השתמש רק במספרים שמופיעים בהודעה או שמחושבים ישירות מהם. תרגם לעברית גם ביטויים באנגלית (למשל high-single digit = ירידה של כמה אחוזים בודדים גבוהים). בלי המלצות, בלי תחזיות משלך ובלי מילים כמו 'כדאי'. "
              "שדה שאין לו מידע – השאר ריק.\n\n"
              f"החברה: {name} ({symbol})\n\nההודעה:\n{text}")
    body = json.dumps({"model": MODEL, "max_tokens": 1500, "tools": [tool], "tool_choice": {"type": "tool", "name": "earnings_summary"},
                       "messages": [{"role": "user", "content": prompt}]}).encode()
    for attempt in range(2):
        req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=body, method="POST", headers={
            "x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=90) as r:  # noqa: S310
                js = json.loads(r.read())
                from .admin import spent
                spent(MODEL, js.get("usage"))
            out = next((b.get("input") for b in js.get("content", []) if b.get("type") == "tool_use"), None)
            if isinstance(out, dict) and out.get("h"):
                keep = {k: str(out.get(k) or "")[:160] for k in FIELDS}
                for k in NUMS:
                    try:
                        if out.get(k) not in (None, ""):
                            keep[k] = float(out[k])
                    except (TypeError, ValueError):
                        pass
                keep["pts"] = [str(p)[:160] for p in (out.get("pts") or [])][:3]
                return keep
            print(f"earnings summary {symbol}: empty answer ({js.get('stop_reason')})", flush=True)
        except urllib.error.HTTPError as exc:
            print(f"earnings summary {symbol} failed: HTTP {exc.code}", flush=True)
        except Exception as exc:  # noqa: BLE001  (never echo the request: it carries the key)
            print(f"earnings summary {symbol} failed: {type(exc).__name__}", flush=True)
    return None


def find_release(sub: dict, day: str) -> dict | None:
    """The results 8-K (item 2.02) filed from the day before the scheduled date on."""
    rec = (sub.get("filings") or {}).get("recent") or {}
    lo = (date.fromisoformat(day) - timedelta(days=1)).isoformat()
    for i, acc in enumerate(rec.get("accessionNumber", [])):
        if rec["form"][i] not in ("8-K", "8-K/A") or rec["filingDate"][i] < lo:
            continue
        if "2.02" in (rec.get("items") or [""] * (i + 1))[i]:
            return {"accession": acc, "filed": rec["filingDate"][i], "primary": (rec.get("primaryDocument") or [""] * (i + 1))[i]}
    return None


def snapshot_estimates(store: MonitorStore, est, today: date, limit: int = 30) -> int:
    """Once a day, the consensus of every company due in the next few days (Yahoo moves on right after a report)."""
    if est is None or not hasattr(est, "estimates"):
        return 0
    rows = store.rows("SELECT symbol, date FROM earn_events WHERE accession IS NULL AND date BETWEEN ? AND ? "
                      "AND (est_day IS NULL OR est_day < ?) ORDER BY date", (today.isoformat(), (today + timedelta(days=4)).isoformat(), today.isoformat()))
    n = 0
    for r in rows[:limit]:
        try:
            e = est.estimates(r["symbol"])
        except Exception as exc:  # noqa: BLE001
            log.info("estimates %s: %s", r["symbol"], exc)
            e = {}
        store.db.execute("UPDATE earn_events SET est=COALESCE(?, est), est_day=? WHERE symbol=? AND date=?",
                         (json.dumps(e) if e else None, today.isoformat(), r["symbol"], r["date"]))
        n += 1
    store.db.commit()
    return n


def job_earn(store: MonitorStore, client, cfg=None, summ=summarise, now: datetime | None = None, max_checks: int = 40, est=None) -> int:
    """Keep the schedule, look for the releases that are due, summarise them. Returns new summaries."""
    ensure_schema(store)
    today = today_et(now)
    lo, hi = (today - timedelta(days=10)).isoformat(), (today + timedelta(days=21)).isoformat()
    for r in store.rows("SELECT symbol, next_date FROM earnings_cal WHERE next_date BETWEEN ? AND ?", (lo, hi)):
        store.db.execute("INSERT OR IGNORE INTO earn_events (symbol, date) VALUES (?, ?)", (r["symbol"], r["next_date"]))
    store.db.commit()
    snapshot_estimates(store, est, today)
    comp = {c["symbol"]: c for c in store.companies()}
    due = store.rows("SELECT symbol, date FROM earn_events WHERE accession IS NULL AND date BETWEEN ? AND ? ORDER BY date DESC",
                     ((today - timedelta(days=4)).isoformat(), today.isoformat()))
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    n = 0
    if len(due) > max_checks:          # a busy day: take turns, so every company is checked every few runs
        k = int(store.kv_get("earn_rot", 0) or 0) % len(due)
        due = (due[k:] + due[:k])[:max_checks]
        store.kv_set("earn_rot", k + max_checks)
    for e in due:
        c = comp.get(e["symbol"])
        if not c or not c.get("cik"):
            continue
        try:
            rel = find_release(client.submissions(c["cik"]), e["date"])
        except Exception as exc:  # noqa: BLE001
            log.info("earn %s: %s", e["symbol"], exc)
            continue
        if not rel:
            continue
        s, url = None, client.doc_url(c["cik"], rel["accession"], rel["primary"])
        if key:
            try:
                text, url = release_text(client, c["cik"], rel["accession"], rel["primary"])
                s = summ(e["symbol"], c.get("title") or e["symbol"], text, key) if len(text) > 400 else None
            except Exception as exc:  # noqa: BLE001
                log.info("earn text %s: %s", e["symbol"], exc)
        old = store.db.execute("SELECT est FROM earn_events WHERE symbol=? AND date=?", (e["symbol"], e["date"])).fetchone()
        if est is not None and not (old and old[0] and "eps" in json.loads(old[0])) and hasattr(est, "eps_estimate_reported"):
            try:                       # no snapshot before the report: Yahoo still has its EPS consensus
                v = est.eps_estimate_reported(e["symbol"], e["date"])
                if v is not None:
                    store.db.execute("UPDATE earn_events SET est=? WHERE symbol=? AND date=?",
                                     (json.dumps({**(json.loads(old[0]) if old and old[0] else {}), "eps": v}), e["symbol"], e["date"]))
            except Exception:  # noqa: BLE001
                pass
        store.db.execute("UPDATE earn_events SET accession=?, url=?, filed=?, summary=?, done_at=? WHERE symbol=? AND date=?",
                         (rel["accession"], url, rel["filed"], json.dumps(s, ensure_ascii=False) if s else None,
                          datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), e["symbol"], e["date"]))
        store.db.commit()
        n += 1
    print(f"earnings: {len(due)} checked, {n} releases found", flush=True)
    return n


def _vs(a, e, tol):
    if a is None or e in (None, 0):
        return None
    pct = (a - e) / abs(e) * 100
    v = "inline" if abs(pct) <= tol or abs(a - e) < 0.005 else ("beat" if a > e else "miss")
    return {"a": a, "e": e, "pct": round(pct, 1), "v": v}


def compare(s: dict | None, est: dict | None) -> dict:
    """Revenue, EPS and guidance against the analysts' consensus: {"rev"|"eps"|"guide": {a, e, pct, v, ...}}."""
    s, est = s or {}, est or {}
    out = {}
    r = _vs(s.get("rev_usd"), est.get("rev"), 0.5)
    if r:
        out["rev"] = r
    eps = s.get("eps_adj") if s.get("eps_adj") is not None else s.get("eps_gaap")
    r = _vs(eps, est.get("eps"), 1.0)
    if r:
        out["eps"] = {**r, "k": "adj" if s.get("eps_adj") is not None else "gaap"}
    per = s.get("g_period")
    suf = "_next" if per == "q" else "_year" if per == "y" else None
    if suf:
        for kind, lo, hi in (("rev", "g_rev_lo", "g_rev_hi"), ("eps", "g_eps_lo", "g_eps_hi")):
            a = [x for x in (s.get(lo), s.get(hi)) if x is not None]
            r = _vs(sum(a) / len(a), est.get(kind + suf), 1.0) if a else None
            if r:
                out["guide"] = {**r, "kind": kind, "per": per, "lo": s.get(lo), "hi": s.get(hi)}
                break
    return out


def earn_block(store: MonitorStore, now: datetime | None = None) -> dict:
    """{"today": ET date, "ev": [{s, n, sec, d, url, f, sum}]} for the last 10 days and the next 3 weeks."""
    try:
        ensure_schema(store)
    except Exception:  # noqa: BLE001
        return {}
    today = today_et(now)
    comp = {c["symbol"]: c for c in store.companies()}
    rows = store.rows("SELECT * FROM earn_events WHERE date BETWEEN ? AND ? ORDER BY date, symbol",
                      ((today - timedelta(days=10)).isoformat(), (today + timedelta(days=21)).isoformat()))
    ev = []
    for r in rows:
        c = comp.get(r["symbol"], {})
        ev.append({"s": r["symbol"], "n": c.get("title") or "", "sec": c.get("sector") or "", "d": r["date"],
                   "url": r["url"] or "", "f": r["filed"] or "", "sum": json.loads(r["summary"]) if r["summary"] else None})
        if ev[-1]["sum"]:
            cmp = compare(ev[-1]["sum"], json.loads(r["est"]) if r["est"] else None)
            if cmp:
                ev[-1]["cmp"] = cmp
                score = sum({"beat": 1, "miss": -1}.get(c["v"], 0) for c in cmp.values())
                ev[-1]["sum"] = {**ev[-1]["sum"], "tone": "pos" if score > 0 else "neg" if score < 0 else ""}
    return {"today": today.isoformat(), "ev": ev}


VERDICT = {"beat": "מעל הצפי", "miss": "מתחת לצפי", "inline": "בהתאם לצפי"}


def verdict_line(cmp: dict) -> str:
    """"הכנסות מעל הצפי · רווח בהתאם לצפי · תחזית מתחת לצפי" """
    names = (("rev", "הכנסות"), ("eps", "רווח"), ("guide", "תחזית"))
    return " · ".join(f"{n} {VERDICT[cmp[k]['v']]}" for k, n in names if k in cmp)


def new_summaries(store: MonitorStore, since: str) -> list[tuple]:
    """For the push: [(symbol, text, symbol)] of the summaries made since the last run; the verdict first."""
    try:
        rows = store.rows("SELECT symbol, summary, est FROM earn_events WHERE done_at > ? AND summary IS NOT NULL", (since[:19] + "Z",))
    except Exception:  # noqa: BLE001
        return []
    out = []
    for r in rows:
        s = json.loads(r["summary"]) or {}
        v = verdict_line(compare(s, json.loads(r["est"]) if r["est"] else None))
        out.append((r["symbol"], v or s.get("h", ""), r["symbol"]))
    return out
