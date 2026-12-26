"""Alert track record: every alert is logged once, then measured against what the stock did next.

Entry = the first close AFTER the alert date (the filing may come after the close, so using the same
day's close would flatter the result). Returns are measured 5, 20 and 60 trading days later, as
excess return over the company's sector ETF. Small samples are noisy: the panel shows the count next
to every average, and nothing here is a backtest of a trading strategy (no costs, overlapping alerts).
"""
from __future__ import annotations

from collections import defaultdict
from statistics import mean, median

import pandas as pd

from .db import MonitorStore, now_utc
from .prices import SECTOR_ETF

HORIZONS = (5, 20, 60)


def alert_key(a: dict) -> str:
    if a["type"] == "funds_flow" and a.get("period"):      # once a quarter (its date moves as more funds file), and once more if it turns strong
        return f"funds_flow|{a['symbol']}|{a['period']}" + ("|high" if a["severity"] == "high" else "")
    return f"{a['type']}|{a['symbol']}|{a['date']}|{a.get('url') or ''}"


def log_alerts(store: MonitorStore, alerts: list[dict]) -> int:
    rows = [{"key": alert_key(a), "date": a["date"], "symbol": a["symbol"], "sector": a.get("sector", ""),
             "type": a["type"], "severity": a["severity"], "text": a["text"], "url": a.get("url", ""),
             "logged_at": now_utc()} for a in alerts]
    before = store.db.execute("SELECT COUNT(*) FROM alert_log").fetchone()[0]
    store.db.executemany("INSERT OR IGNORE INTO alert_log (key,date,symbol,sector,type,severity,text,url,logged_at) "
                         "VALUES (:key,:date,:symbol,:sector,:type,:severity,:text,:url,:logged_at)", rows)
    store.db.commit()
    return store.db.execute("SELECT COUNT(*) FROM alert_log").fetchone()[0] - before


def forward(c: pd.Series, day: str, h: int) -> tuple[float, float] | None:
    """(entry, exit) closes: entry = first close after ``day``, exit = h sessions later."""
    after = c[c.index > pd.Timestamp(day)]
    if len(after) <= h:
        return None
    return float(after.iloc[0]), float(after.iloc[h])


def evaluate(store: MonitorStore, closes: dict[str, pd.DataFrame]) -> dict:
    logged = store.rows("SELECT * FROM alert_log ORDER BY date")
    stats: dict[str, dict[int, list[float]]] = defaultdict(lambda: defaultdict(list))
    recent = []
    for a in logged:
        c = closes.get(a["symbol"])
        b = closes.get(SECTOR_ETF.get(a["sector"], "SPY"))
        if b is None:
            b = closes.get("SPY")
        if c is None or b is None:
            continue
        row = {"date": a["date"], "symbol": a["symbol"], "type": a["type"], "severity": a["severity"], "text": a["text"]}
        for h in HORIZONS:
            f, g = forward(c["close"], a["date"], h), forward(b["close"], a["date"], h)
            if f and g:
                ex = (f[1] / f[0] - 1.0) - (g[1] / g[0] - 1.0)
                stats[a["type"]][h].append(ex)
                stats["_" + a["severity"]][h].append(ex)
                row[f"x{h}"] = ex
        if any(f"x{h}" in row for h in HORIZONS):
            recent.append(row)

    def summ(v: list[float]) -> dict | None:
        if not v:
            return None
        return {"n": len(v), "mean": mean(v), "median": median(v), "hit": sum(x > 0 for x in v) / len(v)}

    by_type = {t: {str(h): summ(v.get(h, [])) for h in HORIZONS} for t, v in stats.items() if not t.startswith("_")}
    by_sev = {t[1:]: {str(h): summ(v.get(h, [])) for h in HORIZONS} for t, v in stats.items() if t.startswith("_")}
    return {"by_type": by_type, "by_severity": by_sev, "logged": len(logged),
            "first_date": logged[0]["date"] if logged else None, "recent": recent[-60:][::-1]}
