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

    Quarter = 80-100 day duration. Many items are reported only cumulatively from the start of the
    fiscal year (cash flow: 3, 6, 9, 12 months; Q4 is almost never reported alone), so with
    ``allow_derive`` a missing quarter is the difference of two consecutive cumulative facts that
    share a start date, flagged ``derived``. When the same period is reported several times
    (restatements, comparatives) the latest filing wins."""
    best: dict[tuple[str, str], dict] = {}
    for f in facts:
        s, e = f.get("start"), f.get("end")
        if not s or not e or f.get("val") is None:
            continue
        k = (s, e)
        if k not in best or f.get("filed", "") >= best[k].get("filed", ""):
            best[k] = f
    out: dict[str, dict] = {}
    for (s, e), f in best.items():
        if 80 <= _days(s, e) <= 100:
            out[e] = {"start": s, "end": e, "value": float(f["val"]), "filed": f.get("filed", ""),
                      "form": f.get("form", ""), "derived": False}
    if allow_derive:
        by_start: dict[str, list[dict]] = defaultdict(list)
        for (s, e), f in best.items():
            if 80 <= _days(s, e) <= 380:
                by_start[s].append(f)
        for s, fs in by_start.items():
            fs.sort(key=lambda f: f["end"])
            for prev, cur in zip(fs, fs[1:]):
                gap = _days(prev["end"], cur["end"])
                if 80 <= gap <= 100 and cur["end"] not in out:
                    out[cur["end"]] = {"start": prev["end"], "end": cur["end"],
                                       "value": float(cur["val"]) - float(prev["val"]),
                                       "filed": cur.get("filed", ""), "form": cur.get("form", ""), "derived": True}
    return dict(sorted(out.items()))


def instant_series(facts: list[dict]) -> dict[str, dict]:
    """Point-in-time facts (balance sheet, shares outstanding) -> {date: row}, latest filing wins."""
    out: dict[str, dict] = {}
    for f in facts:
        if f.get("start") or not f.get("end") or f.get("val") is None:
            continue
        e = f["end"]
        if e not in out or f.get("filed", "") >= out[e]["filed"]:
            out[e] = {"start": None, "end": e, "value": float(f["val"]), "filed": f.get("filed", ""),
                      "form": f.get("form", ""), "derived": False}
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
    for u in ("USD", "USD/shares", "shares"):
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


def name_key(name: str) -> str:
    """Order-free company name: "D R HORTON INC" = "HORTON D R INC /DE/", "CHARLES SCHWAB" = "SCHWAB CHARLES"."""
    toks = norm_name(re.sub(r"/[A-Z ]{2,10}/?", " ", (name or "").upper())).split()
    out, run = [], ""
    for t in toks + [""]:
        if len(t) == 1:
            run += t
            continue
        out += [x for x in (run, t) if x]
        run = ""
    return " ".join(sorted(t for t in out if t not in ("COS", "COMPANIES")))


NAME_ALIASES = {"XOM": ["EXXON MOBIL CORP"], "JBHT": ["HUNT J B TRANS SVCS INC"], "MAR": ["MARRIOTT INTL INC"],
                "WAB": ["WABTEC CORP", "WESTINGHOUSE AIR BRAKE TECHNOLOGIES CORP", "WESTINGHOUSE AIR BRAKE TECH"], "CRH": ["CRH PLC"]}        # names 13F filers use that differ from SEC's title


def strict_cusips(names: dict[str, dict[str, int]], companies: dict[str, str]) -> dict[str, str]:
    """{cusip: {spelling: times}} -> {cusip: symbol}. A CUSIP is matched only by a full company name (never "INVESCO QQQ" to
    Invesco); a spelling cut short in the filings counts when it can only be one company. Option CUSIPs are left out."""
    by_key: dict[str, set] = defaultdict(set)
    for sym, title in companies.items():
        for t in [title, *NAME_ALIASES.get(sym, [])]:
            by_key[name_key(t)].add(sym)
    by_norm = {norm_name(t): s for s, t in companies.items()}
    out = {}
    for cusip, sp in names.items():
        if len(cusip) != 9 or cusip[6:8] in ("90", "95"):          # 13F convention for calls and puts
            continue
        total = sum(sp.values())
        for name, k in sorted(sp.items(), key=lambda x: -x[1]):
            if k < 0.02 * total:
                break
            hit = by_key.get(name_key(name)) or set()
            n = norm_name(name)
            if not hit and len(n) >= 10 and " " in n:
                hit = {s for t, s in by_norm.items() if t.startswith(n)}
            if len(hit) == 1:
                out[cusip] = next(iter(hit))
                break
    return out


_SPLITS = [a / b for a, b in ((3, 2), (2, 1), (3, 1), (4, 1), (5, 1), (6, 1), (7, 1), (8, 1), (10, 1), (15, 1), (20, 1), (25, 1), (30, 1), (50, 1))]
_SPLITS += [1 / x for x in _SPLITS]


def share_factors(rows: list[dict], cusip_map: dict[str, str], close_on) -> dict[tuple[str, str], float | None]:
    """{(cusip, period): factor that brings the reported shares to today's share basis}, or None when the CUSIP is not the
    company's stock. The price the funds report (value / shares, median) is compared with the split-adjusted close:
    equal -> 1, a multiple like 2 or 4 -> the stock was split since, anything else -> another security (an ETF, a preferred)."""
    px = defaultdict(list)
    for r in rows:
        if r["cusip"] in cusip_map and r["shares"] and r["value"]:
            px[(r["cusip"], r["period"])].append(r["value"] / r["shares"])
    main: dict[str, tuple] = {}                          # a split is only considered for the CUSIP most funds hold
    for cusip in {c for c, _p in px}:
        sym, n = cusip_map[cusip], max(len(v) for (c, _p), v in px.items() if c == cusip)
        if n > main.get(sym, ("", 0))[1]:
            main[sym] = (cusip, n)
    out = {}
    for (cusip, period), v in px.items():
        c = close_on(cusip_map[cusip], period)
        if not c:
            out[(cusip, period)] = 1.0
            continue
        k = sorted(v)[len(v) // 2] / c
        same, held = abs(k - 1) < 0.06, main[cusip_map[cusip]][0] == cusip
        out[(cusip, period)] = 1.0 if same else next((s for s in _SPLITS if held and abs(k / s - 1) < 0.03),
                                                      1.0 if held and 0.6 < k < 1.7 else None)     # a spin-off lowers past closes, not the shares
    return out


def drop_id_changes(changes: list[dict]) -> list[dict]:
    """A CUSIP that changed (merger, new holding company) looks as if every fund sold, or every fund bought. When 40% of a
    company's holders "opened" or "left" in one quarter, those rows are not reported as moves. The same when 30 or more
    funds moved and 95% of them went one way: real quarters are mixed, so it is a data fault until someone looked."""
    n = defaultdict(lambda: defaultdict(int))
    for c in changes:
        n[c["symbol"]][c["kind"]] += 1
    bad = {(s, k) for s, d in n.items() for k in ("new", "exit") if sum(d.values()) >= 10 and d[k] >= 0.4 * sum(d.values())}
    for s, d in n.items():
        up, down = d["new"] + d["add"], d["trim"] + d["exit"]
        if up + down >= 30 and max(up, down) >= 0.95 * (up + down):
            bad |= {(s, k) for k in ("new", "add", "trim", "exit")}
    return [{**c, "kind": "first_report", "change_pct": None, "hidden": True} if (c["symbol"], c["kind"]) in bad else c for c in changes]


def fund_changes(rows: list[dict], cusip_map: dict[str, str], close_on=None) -> list[dict]:
    """inst_holding rows -> per (fund, symbol) change between each fund's two latest periods."""
    by: dict[str, dict[str, dict[str, dict]]] = defaultdict(lambda: defaultdict(lambda: defaultdict(lambda: {"shares": 0.0, "value": 0.0})))
    names, fdates = {}, {}
    factor = share_factors(rows, cusip_map, close_on) if close_on else {}
    for r in rows:
        sym, k = cusip_map.get(r["cusip"]), factor.get((r["cusip"], r["period"]), 1.0)
        if not sym or k is None:
            continue
        cell = by[r["filer_cik"]][r["period"]][sym]
        cell["shares"] += (r["shares"] or 0.0) * k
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
                if abs(chg) < 0.001:
                    chg = 0.0
                kind = "add" if chg > 0 else ("trim" if chg < 0 else "hold")
            out.append({"fund_cik": cik, "fund": names.get(cik, cik), "symbol": sym, "period": new_p,
                        "prev_period": old_p, "filing_date": fdates.get((cik, new_p), ""),
                        "shares": sn, "prev_shares": so, "value": new.get(sym, {}).get("value", 0.0),
                        "prev_value": old.get(sym, {}).get("value", 0.0) if old_p else None,
                        "change_pct": chg, "kind": kind})
    return drop_id_changes(out) if close_on else out
