"""Signal refinement and the composite score per company (pure).

Insiders: a purchase matters more when it is large relative to what the insider already owns, when
it is the insider's first open-market purchase in a year, and when it comes after the stock fell
(contrarian buying by people who know the business best). The base score reuses the evidence-based
scorer of the trading bot (role weights, clustering, routine-trader discount, decay).

The composite is a DISPLAY ranking. Its weights are judgment, not fitted, and it has not been shown to
predict returns; the "track record" tab measures how each alert type actually did.
"""
from __future__ import annotations

import math
from collections import defaultdict
from datetime import date, timedelta

import pandas as pd

from ..config import InsiderCfg
from ..smartmoney import classify_routine, insider_score

WEIGHTS = {"insider": 0.30, "technical": 0.25, "fundamental": 0.25, "options": 0.10, "institutional": 0.10}


def _close_on(closes: pd.DataFrame | None, day: str) -> float | None:
    if closes is None or not len(closes):
        return None
    s = closes["close"].loc[:pd.Timestamp(day)]
    return float(s.iloc[-1]) if len(s) else None


def enrich_insiders(rows: list[dict], closes: dict[str, pd.DataFrame]) -> list[dict]:
    """Adds stake_pct, first_in_12m and ret_3m_before to open-market purchases (code P)."""
    by_owner: dict[tuple[str, str], list[str]] = defaultdict(list)
    for r in rows:
        if r["code"] == "P" and r.get("txn_date"):
            by_owner[(r["symbol"], r["owner_cik"] or r["owner_name"])].append(r["txn_date"])
    out = []
    for r in rows:
        r = dict(r)
        if r["code"] == "P":
            before = (r.get("owned_after") or 0) - (r.get("shares") or 0)
            r["stake_pct"] = (r["shares"] / before) if before > 0 else None          # None = new holder
            td = r.get("txn_date") or r["filing_date"]
            lo = (date.fromisoformat(td) - timedelta(days=365)).isoformat()
            prior = [d for d in by_owner[(r["symbol"], r["owner_cik"] or r["owner_name"])] if lo <= d < td]
            r["first_in_12m"] = not prior
            c = closes.get(r["symbol"])
            p0 = _close_on(c, (date.fromisoformat(td) - timedelta(days=91)).isoformat())
            p1 = _close_on(c, td)
            r["ret_3m_before"] = (p1 / p0 - 1.0) if p0 and p1 else None
        out.append(r)
    return out


def insider_scores(rows: list[dict], today: date) -> dict[str, float]:
    cfg = InsiderCfg()
    by = defaultdict(list)
    for r in rows:
        by[r["symbol"]].append(r)
    out = {}
    for sym, rs in by.items():
        out[sym] = insider_score(rs, today, cfg, classify_routine(rs, cfg.routine_years))
    return out


def institutional_score(fund_rows: list[dict], sym: str) -> float | None:
    f = [x for x in fund_rows if x["symbol"] == sym and x["kind"] in ("new", "add", "trim", "exit")]
    if not f:
        return None
    up = sum(1 for x in f if x["kind"] in ("new", "add"))
    return (2 * up - len(f)) / len(f) * 0.6            # 13F is slow and long-only: capped influence


def options_component(o: dict | None, conf: dict | None) -> float | None:
    if not o or not o.get("n_flagged"):
        return None
    s = o.get("score") or 0.0
    if conf and conf.get("n"):
        share = conf["n_confirmed"] / conf["n"]
        s *= 0.5 + share              # confirmed opening positions count more, unconfirmed less
    return max(-1.0, min(1.0, s))


def composite(parts: dict[str, float | None]) -> float | None:
    got = {k: v for k, v in parts.items() if v is not None and math.isfinite(v)}
    if not got:
        return None
    w = sum(WEIGHTS[k] for k in got)
    return sum(WEIGHTS[k] * v for k, v in got.items()) / w
