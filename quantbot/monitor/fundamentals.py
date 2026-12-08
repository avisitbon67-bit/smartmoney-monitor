"""Fundamental metrics from SEC XBRL (pure): margins and their trend, free cash flow and cash
conversion, leverage, buybacks / dilution, and valuation against the company's own history.

Figures are as-reported GAAP; tags differ between companies (the first tag with recent data wins),
banks and insurers do not report gross profit or EBITDA in a comparable way, and Q4 values are
derived (FY minus 9 months). Treat everything as a screen, then read the filing.
"""
from __future__ import annotations

import math
from datetime import date
from statistics import median

# metric -> (kind, namespace, [tags in order of preference])
#   duration: additive flow (quarters derived from cumulative YTD facts when needed)
#   ratio:    per-share / average values (no derivation; 3-month facts only)
#   instant:  balance-sheet / point-in-time
METRICS: dict[str, tuple[str, str, list[str]]] = {
    "revenue": ("duration", "us-gaap", ["RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues",
                                        "RevenuesNetOfInterestExpense", "SalesRevenueNet",
                                        "RevenueFromContractWithCustomerIncludingAssessedTax"]),
    "gross_profit": ("duration", "us-gaap", ["GrossProfit"]),
    "operating_income": ("duration", "us-gaap", ["OperatingIncomeLoss"]),
    "net_income": ("duration", "us-gaap", ["NetIncomeLoss", "NetIncomeLossAvailableToCommonStockholdersBasic", "ProfitLoss"]),
    "eps": ("ratio", "us-gaap", ["EarningsPerShareDiluted", "EarningsPerShareBasicAndDiluted", "EarningsPerShareBasic"]),
    "ocf": ("duration", "us-gaap", ["NetCashProvidedByUsedInOperatingActivities",
                                    "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"]),
    "capex": ("duration", "us-gaap", ["PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets"]),
    "da": ("duration", "us-gaap", ["DepreciationDepletionAndAmortization", "DepreciationAndAmortization",
                                   "DepreciationAmortizationAndAccretionNet", "Depreciation"]),
    "buybacks": ("duration", "us-gaap", ["PaymentsForRepurchaseOfCommonStock"]),
    "diluted_shares": ("ratio", "us-gaap", ["WeightedAverageNumberOfDilutedSharesOutstanding"]),
    "cash": ("instant", "us-gaap", ["CashAndCashEquivalentsAtCarryingValue",
                                    "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"]),
    "debt_lt": ("instant", "us-gaap", ["LongTermDebtNoncurrent", "LongTermDebt"]),
    "debt_st": ("instant", "us-gaap", ["LongTermDebtCurrent", "DebtCurrent", "ShortTermBorrowings"]),
    "shares_out": ("instant", "dei", ["EntityCommonStockSharesOutstanding"]),
}
NO_EBITDA_SECTORS = {"financials"}       # EBITDA / net debt are not meaningful for banks and insurers


def _d(s: str) -> date:
    return date.fromisoformat(s)


def _vals(series: dict[str, dict]) -> list[tuple[str, float]]:
    return [(e, r["value"]) for e, r in sorted(series.items())]


def ttm(series: dict[str, dict], end: str | None = None) -> float | None:
    """Sum of the 4 consecutive quarters ending at ``end`` (default: latest)."""
    v = _vals(series)
    if end:
        v = [x for x in v if x[0] <= end]
    if len(v) < 4:
        return None
    last4 = v[-4:]
    span = (_d(last4[-1][0]) - _d(last4[0][0])).days
    if not 250 <= span <= 300:           # quarters missing in between
        return None
    return sum(x[1] for x in last4)


def latest(series: dict[str, dict], before: str | None = None) -> tuple[str, float] | None:
    v = [x for x in _vals(series) if before is None or x[0] <= before]
    return v[-1] if v else None


def _ago(series: dict[str, dict], end: str, days: int = 365, tol: int = 25):
    target = _d(end).toordinal() - days
    best = None
    for e, val in _vals(series):
        if abs(_d(e).toordinal() - target) <= tol:
            best = (e, val)
    return best


def _div(a, b):
    return a / b if a is not None and b not in (None, 0) else None


def metrics(m: dict[str, dict[str, dict]], sector: str = "") -> dict:
    """m: metric -> {period_end: {value,...}}. Returns flat TTM metrics and their 1-year change."""
    rev, gp, oi, ni = (m.get(k, {}) for k in ("revenue", "gross_profit", "operating_income", "net_income"))
    out: dict = {}
    end = latest(rev)[0] if rev else (latest(ni)[0] if ni else None)
    if not end:
        return out
    out["period_end"] = end
    r_t, r_p = ttm(rev, end), None
    prev = _ago(rev, end)
    if prev:
        r_p = ttm(rev, prev[0])
    out["revenue_ttm"] = r_t
    out["gross_margin"] = _div(ttm(gp, end), r_t)
    out["op_margin"] = _div(ttm(oi, end), r_t)
    out["net_margin"] = _div(ttm(ni, end), r_t)
    if prev:
        om_prev = _div(ttm(oi, prev[0]), r_p)
        out["op_margin_chg"] = (out["op_margin"] - om_prev) if out["op_margin"] is not None and om_prev is not None else None
        gm_prev = _div(ttm(gp, prev[0]), r_p)
        out["gross_margin_chg"] = (out["gross_margin"] - gm_prev) if out["gross_margin"] is not None and gm_prev is not None else None
    out["revenue_growth_ttm"] = (r_t / r_p - 1.0) if r_t and r_p else None
    ni_t = ttm(ni, end)
    out["net_income_ttm"] = ni_t
    ocf_t, capex_t = ttm(m.get("ocf", {}), end), ttm(m.get("capex", {}), end)
    fcf = (ocf_t - (capex_t or 0.0)) if ocf_t is not None else None
    # bank and insurer operating cash flow swings with deposits, loans and trading books: not comparable
    out["fcf_ttm"] = fcf if sector not in NO_EBITDA_SECTORS else None
    out["cash_conversion"] = _div(out["fcf_ttm"], ni_t) if ni_t and ni_t > 0 else None
    da_t = ttm(m.get("da", {}), end)
    oi_t = ttm(oi, end)
    ebitda = (oi_t + da_t) if oi_t is not None and da_t is not None else None
    cash = latest(m.get("cash", {}), end)
    debt = sum(x[1] for x in (latest(m.get("debt_lt", {}), end), latest(m.get("debt_st", {}), end)) if x)
    net_debt = debt - cash[1] if cash else None
    if sector not in NO_EBITDA_SECTORS:
        out["ebitda_ttm"] = ebitda
        out["net_debt"] = net_debt
        out["nd_ebitda"] = _div(net_debt, ebitda) if ebitda and ebitda > 0 else None
    out["buybacks_ttm"] = ttm(m.get("buybacks", {}), end)
    sh = m.get("diluted_shares", {})
    cur_sh = latest(sh, end)
    old_sh = _ago(sh, cur_sh[0]) if cur_sh else None
    out["shares_chg_yoy"] = (cur_sh[1] / old_sh[1] - 1.0) if cur_sh and old_sh and old_sh[1] else None
    so = latest(m.get("shares_out", {}))
    out["shares"] = so[1] if so else (cur_sh[1] if cur_sh else None)
    return out


def valuation(m: dict[str, dict[str, dict]], met: dict, price_at, price_now: float | None, sector: str = "") -> dict:
    """P/E, FCF yield and EV/EBITDA now, and where today's P/E sits in the company's own last ~3 years.
    ``price_at(date_str) -> float | None`` returns the close on/just before a date."""
    out: dict = {}
    sh = met.get("shares")
    if not price_now or not sh:
        return out
    mcap = price_now * sh
    out["mcap"] = mcap
    ni_t = met.get("net_income_ttm")
    out["pe"] = mcap / ni_t if ni_t and ni_t > 0 else None
    out["fcf_yield"] = _div(met.get("fcf_ttm"), mcap)
    if sector not in NO_EBITDA_SECTORS and met.get("ebitda_ttm") and met["ebitda_ttm"] > 0 and met.get("net_debt") is not None:
        out["ev_ebitda"] = (mcap + met["net_debt"]) / met["ebitda_ttm"]
    # own history: P/E at each quarter end of the last 3 years
    ni = m.get("net_income", {})
    dsh = m.get("diluted_shares", {})
    hist = []
    for e, _v in _vals(ni)[-13:-1]:
        t, px, s = ttm(ni, e), price_at(e), latest(dsh, e)
        if t and t > 0 and px and s:
            hist.append(px * s[1] / t)
    if out.get("pe") and len(hist) >= 4:
        out["pe_hist_median"] = median(hist)
        out["pe_pctile"] = sum(h <= out["pe"] for h in hist) / len(hist)      # 0 = cheapest of its own history
    return out


def fund_score(met: dict, val: dict) -> float:
    """[-1, 1] quality + value screen. A display aid; untested as a trading rule (see the track record)."""
    parts = []
    if met.get("op_margin_chg") is not None:
        parts.append(math.tanh(met["op_margin_chg"] / 0.03))
    if met.get("cash_conversion") is not None:
        parts.append(max(-1.0, min(1.0, (met["cash_conversion"] - 0.7) / 0.5)))
    if met.get("nd_ebitda") is not None:
        parts.append(1.0 if met["nd_ebitda"] < 1.5 else -1.0 if met["nd_ebitda"] > 4 else 0.0)
    if met.get("shares_chg_yoy") is not None:
        parts.append(math.tanh(-met["shares_chg_yoy"] / 0.02))
    if met.get("revenue_growth_ttm") is not None:
        parts.append(math.tanh(met["revenue_growth_ttm"] / 0.10))
    if val.get("pe_pctile") is not None:
        parts.append(1.0 - 2.0 * val["pe_pctile"])                     # cheap vs own history -> +
    return max(-1.0, min(1.0, sum(parts) / len(parts))) if parts else 0.0


def sector_medians(rows: dict[str, dict], keys: list[str]) -> dict[str, float]:
    out = {}
    for k in keys:
        v = [r[k] for r in rows.values() if r.get(k) is not None and math.isfinite(r[k])]
        if v:
            out[k] = median(v)
    return out
