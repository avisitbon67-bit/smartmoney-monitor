"""The daily check of the data itself (not only that the collection ran): after every US close, on what the members see.

It looks for the kinds of mistakes that once reached the app: a stock split or a changed CUSIP counted as trades, a fund
that stopped filing, a company with no funds, prices that stopped or jumped. What it finds becomes an alarm in the owner's
panel and one notification to his phone (admin.alarms), and closes by itself when a later check is clean.
A one-sided quarter is also hidden from the members by parsing.drop_id_changes, without waiting for this check.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta

from .db import MonitorStore
from .collectors import NY
from .prices import last_complete_session

log = logging.getLogger(__name__)
NO_FUNDS_OK = {"CTVA"}               # known gap: the 2026 spin-off, the reported price does not fit the adjusted close


def _some(names, n: int = 5) -> str:
    names = list(names)
    return ", ".join(names[:n]) + (f" ועוד {len(names) - n}" if len(names) > n else "")


def quarter_due(today: date) -> str:
    """The newest quarter that every fund should have filed by now (45 days, and a week for late filers)."""
    d = today - timedelta(days=52)
    y, q = (d.year, (d.month - 1) // 3) if d.month > 3 else (d.year - 1, 4)
    return f"{y}-{('03-31', '06-30', '09-30', '12-31')[q - 1]}"


def check(core: dict, inst: dict, insiders: list[dict], followed: dict[str, str], closes: dict, today: date, session: date) -> dict[str, str]:
    """{key: what is wrong, in Hebrew}. Pure: everything it looks at is passed in."""
    out: dict[str, str] = {}
    comps, br = core["companies"], inst.get("breadth") or {}
    # ---- funds
    if hid := inst.get("hidden"):
        out["funds_hidden"] = f"מוסדיים: שינוי חד-צדדי חריג, הוסתר מהמנויים עד בדיקה: {_some(hid)}"
    if len(followed) >= 100:
        live = inst.get("n_funds") or 0
        if live < 0.95 * len(followed):
            out["funds_few"] = f"מוסדיים: יש נתונים רק ל-{live} מתוך {len(followed)} קרנות"
        none = sorted(s for s in comps if s not in br and s not in NO_FUNDS_OK and s not in (hid or []))
        if none:
            out["funds_none"] = f"מוסדיים: חברות בלי נתוני קרנות: {_some(none)}"
        due, per = quarter_due(today), inst.get("periods") or {}
        late = sum(n for p, n in per.items() if p < due)
        if per and late > 0.1 * sum(per.values()):
            out["funds_late"] = f"מוסדיים: ל-{late} קרנות אין עדיין את הרבעון שנגמר ב-{due[8:]}.{due[5:7]}"
    # ---- prices
    old, jump = [], []
    for s in comps:
        c = closes.get(s)
        if c is None or not len(c):
            old.append(s)
            continue
        if (session - c.index[-1].date()).days > 4:           # a long weekend is not a fault
            old.append(s)
        r = c["close"].iloc[-10:].pct_change().abs()
        if (r > 0.45).any():
            jump.append(s)
    if old:
        out["px_old"] = f"מחירים: לא מתעדכנים ב-{len(old)} חברות: {_some(old)}"
    if jump:
        out["px_jump"] = f"מחירים: קפיצה של מעל 45% ביום, אולי פיצול: {_some(jump)}"
    # ---- insiders
    last = max((r["filing_date"] for r in insiders), default="")
    if last < (today - timedelta(days=6)).isoformat():
        out["ins_old"] = "בעלי עניין: לא נכנס דיווח חדש כבר 6 ימים"
    bad = []
    for r in insiders:
        if r["code"] not in ("P", "S") or (r["value"] or 0) < 500_000 or r["filing_date"] < (today - timedelta(days=30)).isoformat():
            continue
        c = closes.get(r["symbol"])
        c = c["close"][c.index <= r["txn_date"]] if c is not None and r["txn_date"] else []
        if len(c) and r["price"] and not 0.6 < r["price"] / float(c.iloc[-1]) < 1.6:
            bad.append(r["symbol"])
    if bad:
        out["ins_price"] = f"בעלי עניין: מחיר העסקה רחוק ממחיר המניה: {_some(dict.fromkeys(bad))}"
    return out


def run(store: MonitorStore, cfg, parts: dict, now: datetime | None = None, force: bool = False) -> str:
    """Once for each US session, on the first bot run after it closed."""
    from .funds import tracked
    now = now or datetime.now(NY)
    session = last_complete_session(now)
    if not force and (store.kv_get("datacheck") or {}).get("session") == session.isoformat():
        return "done today"
    store.job_start("datacheck")
    try:
        found = check(parts["core"], parts["inst"], parts["insiders"]["insiders"], tracked(store, cfg), store.closes(since=(session - timedelta(days=60)).isoformat()), now.date(), session)
    except Exception as exc:
        store.job_end("datacheck", False, 0, str(exc))
        raise
    store.kv_set("datacheck", {"session": session.isoformat(), "found": found})
    store.job_end("datacheck", True, len(found), "הבדיקה הושלמה")          # members can see this line; what was found goes to the owner only
    return "; ".join(f"{k}: {v}" for k, v in found.items()) or "clean"
