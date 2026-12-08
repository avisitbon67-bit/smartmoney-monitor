"""Pure parsers (no network): XBRL company-concept facts -> quarterly series, Schedule 13D/13G
cover data, filing-list classification, 13F issuer-name matching, 13F quarter-over-quarter changes."""
from __future__ import annotations

import re
from collections import defaultdict
from datetime import date

from ..edgar import _safe_parse

# ----------------------------------------------------------------------------------
# reports
# ----------------------------------------------------------------------------------
REPORT_FORMS = ("10-K", "10-Q", "10-K/A", "10-Q/A", "8-K")
HOLDER_FORMS = ("SC 13D", "SC 13D/A", "SC 13G", "SC 13G/A",
                "SCHEDULE 13D", "SCHEDULE 13D/A", "SCHEDULE 13G", "SCHEDULE 13G/A")

# first concept present wins (companies and industries tag revenue differently)
CONCEPTS: dict[str, list[str]] = {
    "revenue": ["RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues",
                "RevenuesNetOfInterestExpense", "SalesRevenueNet",
                "RevenueFromContractWithCustomerIncludingAssessedTax"],
    "net_income": ["NetIncomeLoss", "NetIncomeLossAvailableToCommonStockholdersBasic", "ProfitLoss"],
    "eps": ["EarningsPerShareDiluted", "EarningsPerShareBasicAndDiluted", "EarningsPerShareBasic"],
}


def classify_report(form: str, items: str) -> str | None:
    """'annual' | 'quarterly' | 'earnings' (8-K item 2.02) | None (other 8-Ks are ignored)."""
    if form.startswith("10-K"):
        return "annual"
    if form.startswith("10-Q"):
        return "quarterly"
    if form == "8-K" and "2.02" in (items or "").split(","):
        return "earnings"
    return None


def _days(a: str, b: str) -> int:
    return (date.fromisoformat(b) - date.fromisoformat(a)).days


def quarterly_series(facts: list[dict], allow_derive: bool = True) -> dict[str, dict]:
    """XBRL duration facts (``units.<unit>`` of a company-concept response) -> {period_end: row}.

    Quarter = 80-100 day duration. Q4 is rarely reported on its own, so it is derived as
    FY (350-380 days) minus the 9-month YTD fact with the same start date and flagged ``derived``.
    When the same period is reported several times (restatements, comparatives) the latest filing wins."""
    q: dict[str, dict] = {}
    fy: dict[str, dict] = {}
    nine: dict[tuple[str, str], dict] = {}

    def keep(store: dict, key, f: dict):
        if key not in store or f.get("filed", "") >= store[key].get("filed", ""):
            store[key] = f

    for f in facts:
        s, e = f.get("start"), f.get("end")
        if not s or not e or f.get("val") is None:
            continue
        n = _days(s, e)
        if 80 <= n <= 100:
            keep(q, e, f)
        elif 350 <= n <= 380:
            keep(fy, e, f)
        elif 260 <= n <= 285:
            keep(nine, (s, e), f)
    out = {e: {"start": f["start"], "end": e, "value": float(f["val"]), "filed": f.get("filed", ""),
               "form": f.get("form", ""), "derived": False} for e, f in q.items()}
    if allow_derive:
        for e, f in fy.items():
            if e in out:
                continue
            ytd = [v for (s, e9), v in nine.items() if s == f["start"] and 80 <= _days(e9, e) <= 100]
            if ytd:
                y = max(ytd, key=lambda v: v.get("filed", ""))
                out[e] = {"start": y["end"], "end": e, "value": float(f["val"]) - float(y["val"]),
                          "filed": f.get("filed", ""), "form": f.get("form", ""), "derived": True}
    return dict(sorted(out.items()))


def yoy(series: dict[str, dict], end: str) -> float | None:
    """Change vs the quarter ending ~1 year earlier (+-20 days)."""
    cur = series.get(end)
    if not cur:
        return None
    for e, row in series.items():
        if 345 <= _days(e, end) <= 385 and row["value"]:
            return (cur["value"] - row["value"]) / abs(row["value"])
    return None


def concept_units(js: dict) -> list[dict]:
    units = js.get("units") or {}
    for u in ("USD", "USD/shares"):
        if u in units:
            return units[u]
    return next(iter(units.values()), [])


# ----------------------------------------------------------------------------------
# Schedule 13D / 13G (holders crossing 5%)
# ----------------------------------------------------------------------------------
def _find_text(root, *needles: str) -> str | None:
    for el in root.iter():
        tag = el.tag.lower() if isinstance(el.tag, str) else ""
        if any(n in tag for n in needles) and el.text and el.text.strip():
            return el.text.strip()
    return None


def parse_schedule13(xml_text: str) -> dict:
    """Best effort on the structured (XML, since Dec-2024) Schedule 13D/G: reporting person, percent
    of class and shares. Missing fields come back as None; the filing link is always kept."""
    root = _safe_parse(xml_text)
    pct = _find_text(root, "percentofclass", "classpercent", "percentclass")
    shares = _find_text(root, "aggregateamount", "aggregatenumberofshares", "amountbeneficiallyowned")
    try:
        pct_v = float(re.sub(r"[^0-9.]", "", pct)) if pct else None
    except ValueError:
        pct_v = None
    try:
        sh_v = float(re.sub(r"[^0-9.]", "", shares)) if shares else None
    except ValueError:
        sh_v = None
    return {"holder": _find_text(root, "reportingpersonname", "nameofreportingperson", "filername"),
            "pct": pct_v, "shares": sh_v}


# ----------------------------------------------------------------------------------
# 13F: issuer name -> ticker, quarter-over-quarter changes
# ----------------------------------------------------------------------------------
_SUFFIX = {"INC", "CORP", "CORPORATION", "CO", "COMPANY", "LTD", "PLC", "LLC", "LP", "NV", "SA", "AG",
           "HLDGS", "HOLDINGS", "HLDG", "GROUP", "GRP", "THE", "NEW", "DEL", "COM", "CL", "CLASS",
           "A", "B", "C", "SHS", "ORD", "CAP", "STK", "COMMON", "INCORPORATED", "TR", "TRUST", "REIT"}


def norm_name(name: str) -> str:
    toks = re.sub(r"[^A-Z0-9 ]", " ", (name or "").upper().replace("&", " AND ")).split()
    toks = [t for t in toks if t not in _SUFFIX]
    return " ".join(toks)


def match_cusips(issuers: dict[str, str], companies: dict[str, str]) -> dict[str, str]:
    """{cusip: issuer name in 13F} x {symbol: SEC company title} -> {cusip: symbol}.
    Exact match on the normalised name first, then a unique prefix match (13F names are truncated)."""
    by_norm: dict[str, list[str]] = defaultdict(list)
    for sym, title in companies.items():
        by_norm[norm_name(title)].append(sym)
    out: dict[str, str] = {}
    for cusip, issuer in issuers.items():
        n = norm_name(issuer)
        if not n:
            continue
        hit = by_norm.get(n)
        if not hit and len(n) >= 6:
            cands = {s for k, v in by_norm.items() if k and (k.startswith(n) or n.startswith(k)) and
                     min(len(k), len(n)) >= 6 for s in v}
            hit = sorted(cands) if len(cands) == 1 else None
        if hit:
            out[cusip] = sorted(hit)[0]
    return out


def fund_changes(rows: list[dict], cusip_map: dict[str, str]) -> list[dict]:
    """inst_holding rows -> per (fund, symbol) change between each fund's two latest periods."""
    by: dict[str, dict[str, dict[str, dict]]] = defaultdict(lambda: defaultdict(lambda: defaultdict(lambda: {"shares": 0.0, "value": 0.0})))
    names, fdates = {}, {}
    for r in rows:
        sym = cusip_map.get(r["cusip"])
        if not sym:
            continue
        cell = by[r["filer_cik"]][r["period"]][sym]
        cell["shares"] += r["shares"] or 0.0
        cell["value"] += r["value"] or 0.0
        names[r["filer_cik"]] = r["filer_name"]
        fdates[(r["filer_cik"], r["period"])] = r["filing_date"]
    out = []
    for cik, periods in by.items():
        ps = sorted(periods)
        new_p = ps[-1]
        old_p = ps[-2] if len(ps) > 1 else None
        new, old = periods[new_p], (periods[old_p] if old_p else {})
        for sym in set(new) | set(old):
            sn = new.get(sym, {}).get("shares", 0.0)
            so = old.get(sym, {}).get("shares", 0.0) if old_p else None
            if so is None:
                kind, chg = "first_report", None
            elif so == 0 and sn > 0:
                kind, chg = "new", 1.0
            elif sn == 0 and so > 0:
                kind, chg = "exit", -1.0
            else:
                chg = (sn - so) / so if so else 0.0
                kind = "add" if chg > 0 else ("trim" if chg < 0 else "hold")
            out.append({"fund_cik": cik, "fund": names.get(cik, cik), "symbol": sym, "period": new_p,
                        "prev_period": old_p, "filing_date": fdates.get((cik, new_p), ""),
                        "shares": sn, "prev_shares": so, "value": new.get(sym, {}).get("value", 0.0),
                        "prev_value": old.get(sym, {}).get("value", 0.0) if old_p else None,
                        "change_pct": chg, "kind": kind})
    return out
