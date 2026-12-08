"""Option-chain context (pure): at-the-money implied volatility, the move the market prices in for the
nearest expiry, IV rank from stored history, and next-day open-interest confirmation of yesterday's
flagged contracts (OI up by a good part of the volume = new positions were OPENED; flat OI = the
volume was closing / day-trading, which carries little information)."""
from __future__ import annotations

import math
from datetime import date

from ..smartmoney import OptionQuote


def _mid(q: OptionQuote) -> float:
    if q.bid > 0 and q.ask > 0:
        return (q.bid + q.ask) / 2.0
    return q.last


def atm_iv(chain: list[OptionQuote], asof: date, min_dte: int = 20, max_dte: int = 60, band: float = 0.05) -> float | None:
    ivs = [q.iv for q in chain if q.iv and 0.01 < q.iv < 5 and q.underlying_price > 0
           and min_dte <= (q.expiry - asof).days <= max_dte and abs(q.strike / q.underlying_price - 1) <= band]
    return sum(ivs) / len(ivs) if ivs else None


def implied_move(chain: list[OptionQuote], asof: date, min_dte: int = 5) -> tuple[float, str] | None:
    """(ATM straddle / price, expiry) for the nearest expiry at least ``min_dte`` days away."""
    exps = sorted({q.expiry for q in chain if (q.expiry - asof).days >= min_dte})
    for e in exps:
        qs = [q for q in chain if q.expiry == e and q.underlying_price > 0]
        if not qs:
            continue
        px = qs[0].underlying_price
        k = min({q.strike for q in qs}, key=lambda s: abs(s - px))
        c = next((q for q in qs if q.strike == k and q.right == "C"), None)
        p = next((q for q in qs if q.strike == k and q.right == "P"), None)
        if c and p and _mid(c) > 0 and _mid(p) > 0:
            return (_mid(c) + _mid(p)) / px, e.isoformat()
    return None


def iv_rank(history: list[float], current: float | None, min_points: int = 20) -> float | None:
    h = [x for x in history if x and math.isfinite(x)]
    if current is None or len(h) < min_points:
        return None
    lo, hi = min(h + [current]), max(h + [current])
    return (current - lo) / (hi - lo) if hi > lo else None


def confirm_flagged(prev_flagged: list[dict], chain: list[OptionQuote], share: float = 0.5) -> dict:
    """Compare yesterday's flagged contracts with today's open interest."""
    oi = {(q.expiry.isoformat(), float(q.strike), q.right): q.open_interest for q in chain}
    n = n_ok = 0
    prem = prem_ok = 0.0
    for c in prev_flagged:
        key = (str(c["expiry"]), float(c["strike"]), c["right"])
        if key not in oi or c.get("oi") is None:
            continue
        n += 1
        prem += c["premium"]
        if oi[key] - c["oi"] >= share * c["volume"]:
            n_ok += 1
            prem_ok += c["premium"]
    return {"n": n, "n_confirmed": n_ok, "premium": prem, "premium_confirmed": prem_ok}
