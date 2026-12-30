"""The full stock page for every NYSE / Nasdaq stock that is not one of the tracked companies (about 6,500).

The tracked companies (S&P 500 + Nasdaq 100) are refreshed all day by the bot. This scan gives the rest of the market the
same figures (score, insiders, funds, options, technicals, fundamentals, reports, alerts), refreshed once a day after the
close, and new SEC filings every run. It runs in a workflow of its own with a database of its own (state/deep.sqlite), so
the bot's five-minute rounds are never held up:   python -m quantbot.monitor.deep --config monitor.toml --budget 2400

  companies   SEC: the list of stocks, each company's filing list and industry code (submissions), its XBRL figures
              (companyfacts), Form 4 of the last 90 days, 13D/G of the last year, and the followed funds' 13F
  prices      Yahoo: five years of daily bars (technicals are computed, only weekly closes are kept), market value,
              next earnings date, and the option chains after the close

Every step works in turns within a time budget and goes on in the next run. The app loads one small file per two first
letters, ``deep/<AB>.json`` (pro plan). A figure the company does not report stays empty; nothing is estimated.
No AI is used here: the company events are named by the official item codes of the 8-K form.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from xml.etree import ElementTree as ET
from zoneinfo import ZoneInfo

import pandas as pd

from ..edgar import EdgarError, collect_13f, parse_form4
from ..smartmoney import OptionQuote, _f, role_of
from . import funds as F
from . import wide as W
from .collectors import _recent, market_open, store_chain
from .config import MonitorConfig
from .db import MonitorStore
from .fundamentals import METRICS, NO_EBITDA_SECTORS, fund_score, metrics, valuation
from .parsing import (HOLDER_FORMS, _days, classify_report, concept_units, fund_changes, instant_series, parse_schedule13,
                      quarterly_series, strict_cusips, yoy)
from .payload import CODE_HE, ROLE_HE, _clean, build_alerts, option_rows
from .prices import MARKET, SECTOR_ETF, last_complete_session, tech_score, technicals
from .scoring import composite, enrich_insiders, insider_scores, options_component
from .universe import all_symbols

log = logging.getLogger(__name__)
NY = ZoneInfo("America/New_York")
INS_DAYS, HOLD_DAYS, HOLD_MAX, SUB_DAYS, FACT_DAYS = 90, 365, 15, 7, 45
VERSION = 2                       # bump when the figures kept from companyfacts change: every company is read again

SCHEMA = """
CREATE TABLE IF NOT EXISTS deep_co (cik INT PRIMARY KEY, ticker TEXT, sic INT, sub_day TEXT, facts_day TEXT, facts_v INT, facts TEXT,
  last_rep TEXT, rep_kind TEXT, last_per TEXT, ev TEXT);
CREATE TABLE IF NOT EXISTS deep_doc (accession TEXT PRIMARY KEY, kind TEXT, cik INT, ticker TEXT, form TEXT, date TEXT, doc TEXT, state INT DEFAULT 0);
CREATE INDEX IF NOT EXISTS ix_deep_doc ON deep_doc(kind, state, date);
CREATE TABLE IF NOT EXISTS deep_px (ticker TEXT PRIMARY KEY, day TEXT, tech TEXT, wk TEXT);
CREATE TABLE IF NOT EXISTS deep_q (ticker TEXT PRIMARY KEY, day TEXT, type TEXT, price REAL, mcap REAL, pe REAL, next TEXT, est INT, turnover REAL);
CREATE TABLE IF NOT EXISTS deep_opt (ticker TEXT PRIMARY KEY, day TEXT, has INT);
CREATE TABLE IF NOT EXISTS deep_flow (ticker TEXT PRIMARY KEY, up INT, dn INT, period TEXT, alert TEXT);
CREATE INDEX IF NOT EXISTS ix_od_sym ON opt_daily(symbol, asof);
CREATE INDEX IF NOT EXISTS ix_of_sym ON opt_flagged(symbol, asof);
"""


class Clock:
    """Seconds left of this run."""

    def __init__(self, budget_s: float):
        self.end = time.monotonic() + budget_s

    def left(self) -> float:
        return self.end - time.monotonic()


# ------------------------------------------------------------------ which stocks
def stocks(store: MonitorStore, tracked: set[str]) -> dict[str, dict]:
    """{ticker: {cik, name, main}} of every listed stock outside the tracked list. A company's second share class
    shares the filings of its main ticker (the shortest one)."""
    rows = store.rows("SELECT ticker, cik, name FROM wide_index ORDER BY LENGTH(ticker), ticker")
    main: dict[int, str] = {}
    for r in rows:
        if r["ticker"] in tracked:
            main[r["cik"]] = r["ticker"]
    for r in rows:
        main.setdefault(r["cik"], r["ticker"])
    return {r["ticker"]: {"cik": r["cik"], "name": r["name"], "main": main[r["cik"]]} for r in rows if r["ticker"] not in tracked}


_SIC = [  # (from, to, sector), the first range that holds the code. SEC's industry code, not S&P's own classification
    (2833, 2836, "health_care"), (3841, 3851, "health_care"), (5047, 5047, "health_care"), (5122, 5122, "health_care"), (5912, 5912, "health_care"),
    (6324, 6324, "health_care"), (8000, 8099, "health_care"), (8731, 8731, "health_care"), (3826, 3826, "health_care"), (3821, 3821, "health_care"),
    (3570, 3579, "technology"), (3661, 3679, "technology"), (3812, 3812, "industrials"), (3820, 3829, "technology"), (3559, 3559, "technology"),
    (7370, 7374, "technology"), (5045, 5045, "technology"), (5065, 5065, "technology"), (3690, 3699, "industrials"),
    (2710, 2741, "communication"), (4800, 4899, "communication"), (7310, 7319, "communication"), (7810, 7841, "communication"),
    (1311, 1389, "energy"), (1220, 1221, "energy"), (2911, 2990, "energy"), (4610, 4619, "energy"), (4922, 4922, "energy"), (5171, 5172, "energy"), (3533, 3533, "energy"),
    (4900, 4991, "utilities"), (4950, 4959, "industrials"),
    (6500, 6552, "real_estate"), (6798, 6798, "real_estate"), (7000, 7011, "consumer_discretionary"), (6000, 6799, "financials"),
    (1000, 1099, "materials"), (1400, 1499, "materials"), (2400, 2421, "materials"), (2600, 2673, "materials"), (2800, 2829, "materials"), (2850, 2899, "materials"),
    (3200, 3299, "materials"), (3310, 3390, "materials"), (2000, 2199, "consumer_staples"), (2840, 2844, "consumer_staples"), (100, 299, "consumer_staples"),
    (5140, 5149, "consumer_staples"), (5180, 5182, "consumer_staples"), (5331, 5331, "consumer_staples"), (5400, 5499, "consumer_staples"),
    (1520, 1531, "consumer_discretionary"), (2200, 2399, "consumer_discretionary"), (2430, 2599, "consumer_discretionary"), (3000, 3199, "consumer_discretionary"),
    (3630, 3652, "consumer_discretionary"), (3711, 3716, "consumer_discretionary"), (3751, 3751, "consumer_discretionary"), (3900, 3999, "consumer_discretionary"),
    (5200, 5999, "consumer_discretionary"), (7200, 7299, "consumer_discretionary"), (7500, 7549, "consumer_discretionary"), (7900, 7999, "consumer_discretionary"),
    (8200, 8299, "consumer_discretionary"), (700, 999, "industrials"), (1540, 1799, "industrials"), (2750, 2799, "industrials"), (3400, 3999, "industrials"),
    (4000, 4799, "industrials"), (5000, 5199, "industrials"), (7320, 7399, "industrials"), (8700, 8999, "industrials")]


def sector_of_sic(sic: int | None) -> str:
    return next((s for a, b, s in _SIC if sic and a <= sic <= b), "")


# ------------------------------------------------------------------ SEC: filing lists
ITEMS = {  # 8-K item -> (kind on the stock page, plain Hebrew name). Order = what is told first when a filing holds several
    "1.03": ("money", "פשיטת רגל או כינוס נכסים"), "2.01": ("deal", "השלמת רכישה או מכירה של נכסים"), "5.01": ("mgmt", "שינוי בשליטה בחברה"),
    "2.02": ("results", "פרסום תוצאות כספיות"), "4.02": ("results", "דוחות קודמים שכבר אין להסתמך עליהם"), "3.01": ("other", "הודעה על אי-עמידה בכללי הבורסה או מחיקה מהמסחר"),
    "1.05": ("other", "אירוע סייבר מהותי"), "2.06": ("money", "מחיקת ערך מהותית"), "2.05": ("money", "התייעלות או סגירת פעילות"), "2.04": ("money", "אירוע שמקדים פירעון של חוב"),
    "1.01": ("deal", "הסכם מהותי חדש"), "1.02": ("deal", "סיום של הסכם מהותי"), "2.03": ("money", "התחייבות או חוב חדש"), "3.02": ("money", "הנפקת מניות שלא לציבור"),
    "3.03": ("other", "שינוי בזכויות של בעלי המניות"), "4.01": ("other", "החלפת רואה חשבון"), "5.02": ("mgmt", "מינוי, עזיבה או שכר של מנהלים ודירקטורים"),
    "5.03": ("other", "שינוי בתקנון או בשנת הכספים"), "5.07": ("vote", "תוצאות הצבעה של בעלי המניות"), "5.08": ("vote", "מועד להגשת מועמדים לדירקטוריון"),
    "7.01": ("other", "מידע שהחברה מסרה למשקיעים"), "8.01": ("other", "עדכון אחר מהחברה")}


def event_of(items: str) -> tuple[str, str] | None:
    """(kind, Hebrew name) of an 8-K by its item codes; None when it holds exhibits only."""
    got = {x.strip() for x in (items or "").split(",")}
    hit = [v for k, v in ITEMS.items() if k in got]
    return (hit[0][0], " · ".join(v[1] for v in hit[:2])) if hit else None


def read_list(store: MonitorStore, cik: int, ticker: str, sub: dict, today: date) -> None:
    """One company's filing list: its industry, last report, events, and the Form 4 / 13D/G documents still to open."""
    ins, hold = ((today - timedelta(days=n)).isoformat() for n in (INS_DAYS + 5, HOLD_DAYS))
    rep = per = None
    ev, docs, n_hold = [], [], 0
    for f in _recent(sub):
        form, day = f["form"], f["filingDate"]
        url = W.index_url(cik, f["accessionNumber"])
        if form in ("4", "4/A") and day >= ins:
            docs.append((f, "ins"))
        elif form in HOLDER_FORMS and day >= hold and n_hold < HOLD_MAX:
            n_hold += 1
            docs.append((f, "hold"))
        elif form == "8-K" and day >= (today - timedelta(days=90)).isoformat() and len(ev) < 4 and (e := event_of(f.get("items", ""))):
            ev.append({"d": day, "k": e[0], "t": e[1], "url": url})
        kind = classify_report(form, f.get("items", "")) or ("annual" if form in ("20-F", "40-F") else None)
        if kind and (rep is None or day > rep["filing_date"]):
            rep = {"filing_date": day, "kind": kind, "url": url}
        if kind in ("annual", "quarterly") and (per is None or day > per):
            per = day
    if ticker:
        store.db.executemany("INSERT OR IGNORE INTO deep_doc (accession, kind, cik, ticker, form, date, doc) VALUES (?,?,?,?,?,?,?)",
                             [(f["accessionNumber"], k, cik, ticker, f["form"], f["filingDate"], re.sub(r"^xsl[^/]*/", "", f.get("primaryDocument") or "")) for f, k in docs])
    store.db.execute("INSERT INTO deep_co (cik, ticker, sic, sub_day, last_rep, rep_kind, last_per, ev) VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(cik) DO UPDATE SET "
                     "ticker=excluded.ticker, sic=excluded.sic, sub_day=excluded.sub_day, last_rep=excluded.last_rep, rep_kind=excluded.rep_kind, last_per=excluded.last_per, ev=excluded.ev",
                     (cik, ticker, int(sub.get("sic") or 0), today.isoformat(), json.dumps(rep) if rep else None, rep["kind"] if rep else None, per, json.dumps(ev, ensure_ascii=False)))
    store.db.commit()


def step_lists(client, store: MonitorStore, cos: dict[int, str], today: date, clock: Clock) -> int:
    """New companies first, then the ones SEC's own lists show with a new filing, then every list again once a week."""
    W.find_filings(client, store, dict(cos), today)
    dirty = {r["cik"] for r in store.rows("SELECT DISTINCT cik FROM wide_queue WHERE tries=0")} | \
            {c for c, t in cos.items() if t in {r["ticker"] for r in store.rows("SELECT DISTINCT ticker FROM wide_rep WHERE form<>'~'")}}
    have = {r["cik"]: r["sub_day"] for r in store.rows("SELECT cik, sub_day FROM deep_co WHERE sub_day IS NOT NULL")}
    old = (today - timedelta(days=SUB_DAYS)).isoformat()
    todo = [c for c in cos if c not in have] + [c for c in cos if c in have and c in dirty] + \
        sorted((c for c in cos if c in have and c not in dirty and have[c] <= old), key=have.get)
    n = 0
    for cik in todo:
        if clock.left() < 0:
            break
        try:
            read_list(store, cik, cos[cik], client.submissions(cik), today)
            n += 1
        except (EdgarError, ValueError, KeyError) as exc:
            log.info("list %s: %s", cos[cik], exc)
            if "404" in str(exc):
                store.db.execute("INSERT OR REPLACE INTO deep_co (cik, ticker, sic, sub_day, ev) VALUES (?,?,0,?,'[]')", (cik, cos[cik], today.isoformat()))
            else:
                continue                                        # read again in the next run
        store.db.execute("UPDATE wide_queue SET tries=9 WHERE cik=?", (cik,))          # kept as read, so the feed does not bring it back
        store.db.execute("UPDATE wide_rep SET form='~' WHERE ticker=?", (cos[cik],))
    store.db.commit()
    return n


_ISSUER = re.compile(r"<(?:\w+:)?issuerCik>\s*0*(\d+)", re.I)


def step_docs(client, store: MonitorStore, clock: Clock) -> int:
    """Open the waiting Form 4 and 13D/G documents, newest first. A filing about another company's shares is left out."""
    n = 0
    for it in store.rows("SELECT * FROM deep_doc WHERE state=0 ORDER BY kind='hold', date DESC, accession"):
        if clock.left() < 0:
            break
        done = 1
        try:
            if it["doc"].lower().endswith(".xml"):
                text = client._get(client.doc_url(it["cik"], it["accession"], it["doc"]))
                m = _ISSUER.search(text)
                if m and int(m.group(1)) != it["cik"]:
                    done = 2
                elif it["kind"] == "ins":
                    store.upsert_insider({**r, "txn_date": (r["txn_date"] or "")[:10]} for r in parse_form4(text, it["date"], it["accession"], symbol=it["ticker"])
                                         if r["code"] in ("P", "S") and r["shares"])          # some filers add a time zone to the date
                else:
                    _holder(store, it, parse_schedule13(text))
            elif it["kind"] == "hold":
                _holder(store, it, {"holder": None, "pct": None, "shares": None})
        except (EdgarError, ET.ParseError, ValueError) as exc:
            log.info("doc %s: %s", it["accession"], exc)
            done = 3
        store.db.execute("UPDATE deep_doc SET state=? WHERE accession=?", (done, it["accession"]))
        n += 1
        if n % 50 == 0:
            store.db.commit()
    store.db.commit()
    return n


def _holder(store: MonitorStore, it: dict, info: dict) -> None:
    store.upsert("holders13", ["accession", "symbol", "form", "filing_date", "holder", "pct", "shares", "url"],
                 [{"accession": it["accession"], "symbol": it["ticker"], "form": it["form"], "filing_date": it["date"], **info,
                   "url": W.index_url(it["cik"], it["accession"])}])


# ------------------------------------------------------------------ SEC: the company's figures
IFRS = {"revenue": ["Revenue", "RevenueFromContractsWithCustomers"], "gross_profit": ["GrossProfit"],
        "operating_income": ["ProfitLossFromOperatingActivities"], "net_income": ["ProfitLossAttributableToOwnersOfParent", "ProfitLoss"],
        "ocf": ["CashFlowsFromUsedInOperatingActivities"], "capex": ["PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities"],
        "diluted_shares": ["AdjustedWeightedAverageShares", "WeightedAverageShares"]}


def _span(facts: list[dict], end: str, lo: int, hi: int, tol: int = 12) -> dict | None:
    """The newest filing's figure for a period of ``lo``-``hi`` days that ends within ``tol`` days of ``end``."""
    got = [f for f in facts if f.get("start") and f.get("val") is not None and abs(_days(f["end"], end)) <= tol and lo <= _days(f["start"], f["end"]) <= hi]
    return max(got, key=lambda f: (-abs(_days(f["end"], end)), f.get("filed", "")), default=None)


def year_to(facts: list[dict], end: str) -> float | None:
    """The twelve months up to ``end``: the last full year + this year so far - the same months a year before. It works for
    quarters of any length (12 and 16 weeks at restaurants and food chains), where four equal quarters cannot be added."""
    if full := _span(facts, end, 350, 380):
        return float(full["val"])
    ytd = max((f for f in facts if f.get("start") and f.get("val") is not None and f["end"] == end and 70 <= _days(f["start"], end) <= 300),
              key=lambda f: (_days(f["start"], end), f.get("filed", "")), default=None)
    if not ytd:
        return None
    year = _span(facts, ytd["start"], 350, 380)
    n = _days(ytd["start"], end)
    before = _span(facts, (date.fromisoformat(end) - timedelta(days=365)).isoformat(), n - 10, n + 10)
    if not year or not before or abs(_days(before["start"], year["start"])) > 12:
        return None
    return float(year["val"]) + float(ytd["val"]) - float(before["val"])


# all of the company's revenue. The contract tag alone can be a part of it (a bank's fees), so the largest of these counts
_TOTAL = ("Revenues", "RevenuesNetOfInterestExpense")
_BANK = ("InterestIncomeExpenseNet", "NoninterestIncome")


def revenue_facts(js: dict, sector: str, today: date) -> list[dict]:
    """The revenue facts of the tag that holds the whole revenue. For a bank that reports no total: net interest income
    plus other income. Empty when only a part of the revenue is known."""
    ns, recent = (js.get("facts") or {}).get("us-gaap") or {}, (today - timedelta(days=200)).isoformat()

    def of(name):
        f = [x for x in concept_units(ns[name]) if x.get("start") and x.get("val") is not None] if name in ns else []
        return f if f and max(x["end"] for x in f) >= recent else []

    def size(f):                                                # the newest three-month figure, to compare tags
        end = max(x["end"] for x in f)
        return min((_days(x["start"], end), -x["val"]) for x in f if x["end"] == end)
    got = {n: f for n in METRICS["revenue"][2] if (f := of(n))}
    if sector == "financials" and not any(n in got for n in _TOTAL):
        a, b = of(_BANK[0]), of(_BANK[1])
        if not a or not b:
            return [] if any(n.startswith("RevenueFrom") for n in got) else next(iter(got.values()), [])
        last = {}
        for x in sorted(b, key=lambda x: x.get("filed", "")):
            last[(x["start"], x["end"])] = x["val"]
        return [{**x, "val": x["val"] + last[(x["start"], x["end"])]} for x in a if (x["start"], x["end"]) in last]
    if not got:
        return []
    sizes = {n: size(f) for n, f in got.items()}
    short = min(v[0] for v in sizes.values())
    return got[min((n for n in got if sizes[n][0] <= short + 10), key=lambda n: sizes[n][1])]


def quarterly(js: dict, today: date, sector: str = "") -> dict:
    """companyfacts -> {metric: {period_end: value}}, by the same tags and rules as the tracked companies."""
    recent, out = (today - timedelta(days=200)).isoformat(), {}
    for metric, (kind, ns, names) in METRICS.items():
        if metric == "eps":
            continue
        got: dict[str, float] = {}
        if metric == "revenue" and (rf := revenue_facts(js, sector, today)) is not None:
            got, names = {e: v["value"] for e, v in quarterly_series(rf).items()}, []
        for name in names:
            node = ((js.get("facts") or {}).get(ns) or {}).get(name)
            if not node:
                continue
            facts = concept_units(node)
            s = instant_series(facts) if kind == "instant" else quarterly_series(facts, allow_derive=(kind == "duration"))
            got.update({e: r["value"] for e, r in list(s.items())[-20:]})
            if s and max(s) >= recent:
                break
        if got:
            keep = 17 if metric in ("net_income", "diluted_shares") else 9
            out[metric] = dict(sorted(got.items())[-keep:])
    return out


def annual(js: dict, today: date) -> dict:
    """Figures of a company that reports to SEC once a year (20-F, 40-F): {metric: {period_end: value}, "cur": currency}."""
    out, cur = {}, None
    for metric in IFRS:
        best: tuple = ("", {}, None)
        for ns, names in (("ifrs-full", IFRS[metric]), ("us-gaap", METRICS[metric][2])):
            for name in names:
                units = (((js.get("facts") or {}).get(ns) or {}).get(name) or {}).get("units") or {}
                for unit, facts in sorted(units.items(), key=lambda x: -len(x[1])):
                    last: dict[str, dict] = {}
                    for f in facts:
                        if f.get("start") and f.get("val") is not None and 350 <= _days(f["start"], f["end"]) <= 380 and f.get("filed", "") >= last.get(f["end"], {}).get("filed", ""):
                            last[f["end"]] = f
                    if metric != "diluted_shares" and cur and unit != cur:
                        continue                                # all the money figures in one currency
                    if last and max(last) > best[0]:
                        best = (max(last), {e: float(f["val"]) for e, f in sorted(last.items())[-3:]}, unit)
        if best[1]:
            out[metric] = best[1]
            if metric == "revenue" or (cur is None and metric != "diluted_shares"):
                cur = best[2]
    end = max((max(v) for k, v in out.items() if k in ("revenue", "net_income")), default="")
    return {**out, "cur": cur} if end >= (today - timedelta(days=550)).isoformat() else {}


def years(js: dict, today: date, sector: str) -> dict:
    """{metric: [last twelve months, the twelve months before]} and "end", straight from the reported periods."""
    ns, out = (js.get("facts") or {}).get("us-gaap") or {}, {}
    rev = revenue_facts(js, sector, today)
    ni = [f for n in METRICS["net_income"][2] if n in ns for f in concept_units(ns[n]) if f.get("start")]
    end = max((f["end"] for f in rev or ni), default="")
    if end < (today - timedelta(days=200)).isoformat():
        return {}
    ago = (date.fromisoformat(end) - timedelta(days=365)).isoformat()
    for metric in ("revenue", "operating_income", "net_income", "ocf", "capex"):
        for facts in [rev] if metric == "revenue" else [concept_units(ns[n]) for n in METRICS[metric][2] if n in ns]:
            v = year_to(facts, end)
            if v is not None:
                near = min((f["end"] for f in facts if f.get("start") and abs(_days(f["end"], ago)) <= 12), key=lambda e: abs(_days(e, ago)), default=None)
                out[metric] = [v, year_to(facts, near) if near else None]
                break
    return {**out, "end": end} if out else {}


def read_facts(js: dict, today: date, sector: str = "") -> dict:
    q, y = quarterly(js, today, sector), years(js, today, sector)
    end = max((max(q[k]) for k in ("revenue", "net_income") if q.get(k)), default="")
    if end >= (today - timedelta(days=200)).isoformat() or y:
        return {"q": q, "y": y}
    a = annual(js, today)
    return {"a": a} if a else {"q": q, "y": {}} if end >= (today - timedelta(days=400)).isoformat() else {}


def step_facts(client, store: MonitorStore, cos: dict[int, str], today: date, clock: Clock) -> int:
    n, old = 0, (today - timedelta(days=FACT_DAYS)).isoformat()
    # a new 10-Q / 10-K since the last reading (read once more the day after it was filed: SEC adds the figures with a delay), then all in turns
    todo = store.rows("SELECT cik, sic FROM deep_co WHERE facts_day IS NULL OR facts_v IS NOT ? OR last_per >= facts_day OR facts_day <= ? "
                      "ORDER BY facts_day IS NOT NULL, facts_day", (VERSION, old))
    for r in todo:
        if clock.left() < 0:
            break
        try:
            facts = read_facts(json.loads(client._get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{int(r['cik']):010d}.json")), today, sector_of_sic(r["sic"]))
        except EdgarError as exc:
            if "404" not in str(exc):
                log.info("facts %s: %s", r["cik"], exc)
                continue
            facts = {}                                          # a fund or a new listing: no XBRL figures at SEC
        store.db.execute("UPDATE deep_co SET facts=?, facts_day=?, facts_v=? WHERE cik=?", (json.dumps(facts, separators=(",", ":")), today.isoformat(), VERSION, r["cik"]))
        n += 1
        if n % 25 == 0:
            store.db.commit()
    store.db.commit()
    return n


# ------------------------------------------------------------------ Yahoo: prices, market value, earnings date
def fetch_info(symbols: list[str]) -> dict[str, dict]:
    """Yahoo's list quotes, 500 in a request: type, market value, P/E, the next earnings date."""
    from yfinance.data import YfData  # lazy

    fields = "quoteType,currency,regularMarketPrice,marketCap,trailingPE,earningsTimestampStart,earningsTimestamp,isEarningsDateEstimate,averageDailyVolume3Month"
    out = {}
    for i in range(0, len(symbols), 500):
        js = YfData().get_raw_json("https://query1.finance.yahoo.com/v7/finance/quote", timeout=30, params={"symbols": ",".join(symbols[i:i + 500]), "fields": fields})
        for q in js["quoteResponse"]["result"]:
            out[q["symbol"]] = q
    return out


def step_quotes(store: MonitorStore, tickers: list[str], today: date, info=fetch_info) -> int:
    rows = []
    for s, q in info(tickers).items():
        at = [datetime.fromtimestamp(t, NY).date().isoformat() for t in (q.get("earningsTimestampStart"), q.get("earningsTimestamp")) if t]
        nxt = min((d for d in at if d >= today.isoformat()), default=None)
        px = q.get("regularMarketPrice")
        rows.append({"ticker": s, "day": today.isoformat(), "type": q.get("quoteType"), "price": px, "mcap": q.get("marketCap") if q.get("currency") == "USD" else None,
                     "pe": q.get("trailingPE"), "next": nxt, "est": int(bool(q.get("isEarningsDateEstimate"))), "turnover": (px or 0) * (q.get("averageDailyVolume3Month") or 0)})
    return store.upsert("deep_q", ["ticker", "day", "type", "price", "mcap", "pe", "next", "est", "turnover"], rows)


def kept_closes(c: pd.Series) -> list[list]:
    """Weekly and month-end closes: enough for the price at the end of any quarter of the last four years."""
    c = c.iloc[-1010:]
    d = pd.Series(c.index, index=c.index)
    keep = sorted(set(d.groupby(c.index.to_period("W")).last()) | set(d.groupby(c.index.to_period("M")).last()))
    return [[str(pd.Timestamp(i).date()), round(float(c.loc[i]), 4)] for i in keep]


def _naive(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df.index = pd.to_datetime([str(pd.Timestamp(i).date()) for i in df.index])
    return df[~df.index.duplicated(keep="last")]


def step_prices(store: MonitorStore, provider, tickers: list[str], now: datetime, clock: Clock, sectors: dict[str, str]) -> int:
    """Five years of daily bars per stock after each close -> the technical figures; the bars themselves are not kept."""
    session = last_complete_session(now)
    day = session.isoformat()
    have = {r["ticker"] for r in store.rows("SELECT ticker FROM deep_px WHERE day=?", (day,))}
    todo = [t for t in tickers if t not in have]
    if not todo:
        return 0
    bench = {s: _naive(b)["close"] for s, b in provider.fetch(list(SECTOR_ETF.values()) + MARKET[:1], "5y").items()}
    n = empty = 0
    for i in range(0, len(todo), 60):
        if clock.left() < 0 or empty >= 3:
            break
        chunk = todo[i:i + 60]
        got = provider.fetch(chunk, "5y")
        empty = 0 if got else empty + 1                         # three empty answers in a row: Yahoo asks to slow down
        rows = []
        for s in chunk if got else []:
            b = _naive(got[s]) if s in got else None
            b = b[b.index <= pd.Timestamp(session)] if b is not None else None
            if b is None or len(b) < 2 or (pd.Timestamp(session) - b.index[-1]).days > 10:
                rows.append({"ticker": s, "day": day, "tech": None, "wk": "[]"})
                continue
            etf = bench.get(SECTOR_ETF.get(sectors.get(s, ""), ""))
            t = technicals(b, etf, bench.get("SPY"))
            rows.append({"ticker": s, "day": day, "tech": json.dumps(_clean({k: v for k, v in t.items() if k not in ("sma50", "sma200")})) if t else None,
                         "wk": json.dumps(kept_closes(b["close"]), separators=(",", ":"))})
        n += store.upsert("deep_px", ["ticker", "day", "tech", "wk"], rows)
    return n


# ------------------------------------------------------------------ Yahoo: options, once a day after the close
class NoAnswer(Exception):
    """Yahoo refused the question. It never means that the stock has no options."""


def expirations(js: dict) -> list[str]:
    """The expiry dates in Yahoo's answer. A refusal ("Too Many Requests", a stale key) comes without any result; a stock
    without options comes with a result and an empty list."""
    res = ((js or {}).get("optionChain") or {}).get("result")
    if not res:
        raise NoAnswer(json.dumps(js)[:120])
    return [datetime.fromtimestamp(x, timezone.utc).date().isoformat() for x in res[0].get("expirationDates") or []]


def fetch_chain(symbol: str, asof: date, px: float, max_dte: int) -> list[OptionQuote]:
    import yfinance as yf  # lazy
    from yfinance.data import YfData

    dates = expirations(YfData().get_raw_json(f"https://query2.finance.yahoo.com/v7/finance/options/{symbol}", timeout=30))
    time.sleep(0.15)
    if not dates:
        return []
    t, out = yf.Ticker(symbol), []
    for exp in dates:
        e = date.fromisoformat(exp)
        if (e - asof).days > max_dte:
            break
        oc = t.option_chain(exp)
        for right, df in (("C", oc.calls), ("P", oc.puts)):
            out += [OptionQuote(symbol, e, _f(r.strike), right, _f(r.volume), _f(r.openInterest), _f(r.bid), _f(r.ask), _f(r.lastPrice), px,
                                _f(getattr(r, "impliedVolatility", 0.0))) for r in df.itertuples()]
    return out


def step_options(store: MonitorStore, cfg: MonitorConfig, tickers: list[str], now: datetime, clock: Clock, chain=fetch_chain, workers: int = 2, wait: float = 120) -> int:
    """The day's option chains while Wall Street is closed, the most traded stocks first. A stock without options is asked again after two weeks."""
    if market_open(now) or cfg.options.provider != "yfinance":
        return 0
    asof = last_complete_session(now)
    if store.kv_get("deep_opt_v") != 2:                         # before this version a refusal was taken for "no options"
        store.db.execute("DELETE FROM deep_opt WHERE has=0")
        store.kv_set("deep_opt_v", 2)
    seen = {r["ticker"]: r for r in store.rows("SELECT * FROM deep_opt")}
    q = {r["ticker"]: r for r in store.rows("SELECT * FROM deep_q")}
    again = (asof - timedelta(days=14)).isoformat()

    def due(s):
        o = seen.get(s)
        return o is None or (o["day"] < asof.isoformat() if o["has"] else o["day"] <= again)
    todo = sorted((s for s in tickers if (q.get(s) or {}).get("price") and due(s)), key=lambda s: -(q[s]["turnover"] or 0))
    n = failed = waits = 0

    def one(s):
        try:
            return s, chain(s, asof, q[s]["price"], cfg.options.max_dte), None
        except Exception as exc:  # noqa: BLE001  (an unofficial source fails in many ways)
            return s, None, exc
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for i in range(0, len(todo), 40):
            if clock.left() < 0:
                break
            res = list(pool.map(one, todo[i:i + 40]))
            limited = sum(e is not None for *_x, e in res)
            for s, ch, exc in res:
                if exc is not None:
                    failed += 1
                    log.info("options %s: %s", s, type(exc).__name__)
                    continue
                if ch:
                    store_chain(store, cfg, s, ch, asof)
                store.db.execute("INSERT OR REPLACE INTO deep_opt VALUES (?,?,?)", (s, asof.isoformat(), int(bool(ch))))
                n += 1
            store.db.commit()
            if limited > len(res) / 2:
                waits += 1
                if waits > 6 or clock.left() < wait:
                    print(f"options: Yahoo stopped answering after {n}, goes on in the next run", flush=True)
                    break
                time.sleep(wait)
    if failed:
        print(f"options: {failed} without an answer", flush=True)
    return n


# ------------------------------------------------------------------ the funds' quarterly reports (13F)
def funds_due(last: str | None, today: date) -> bool:
    """Every second day while funds file (the first 50 days of a quarter), otherwise every two weeks."""
    if not last:
        return True
    q0 = date(today.year, (today.month - 1) // 3 * 3 + 1, 1)
    return (today - date.fromisoformat(last)).days >= (2 if (today - q0).days <= 50 else 14)


def step_funds(client, store: MonitorStore, cfg: MonitorConfig, names: dict[str, str], wanted: set[str], today: date) -> int:
    """How many of the followed funds bought and sold each stock last quarter. The holdings stay in memory only: hundreds
    of full portfolios would make the database many times larger."""
    import tempfile

    if not funds_due(store.kv_get("deep_funds_day"), today):
        return 0
    url = F.newest_dataset(client._get(F.PAGE))
    if not url:
        raise EdgarError("no 13F data set on SEC's page")
    with tempfile.TemporaryFile() as fh:
        with client.s.get(url, timeout=180, stream=True) as r:
            if r.status_code != 200:
                raise EdgarError(f"HTTP {r.status_code} for {url}")
            for part in r.iter_content(1 << 20):
                fh.write(part)
        fh.seek(0)
        chosen, _stars = F.choose(F.read_filers(fh), cfg.funds, cfg.max_funds or len(cfg.funds))
        fh.seek(0)
        cmap = {c: s for c, s in strict_cusips(F.read_names(fh), names).items() if s in wanted}
    print(f"13F: {len(set(cmap.values()))} of {len(wanted)} stocks matched to a CUSIP, {len(chosen)} funds", flush=True)

    class Mem:                                                  # stands in for the store: collect_13f only adds rows
        rows: list[dict] = []

        def upsert_13f(self, rows):
            self.rows += rows
            return len(rows)
    mem = Mem()
    mem.rows = []
    for cik in chosen:
        try:
            collect_13f(client, mem, cik, n_latest=2, keep=lambda issuers: {c for c in issuers if c in cmap})
        except EdgarError as exc:
            log.info("13F %s: %s", cik, exc)
    closes = {r["ticker"]: json.loads(r["wk"]) for r in store.rows("SELECT ticker, wk FROM deep_px") if r["ticker"] in wanted}

    def close_on(sym, day):
        return next((c for d, c in reversed(closes.get(sym) or []) if d <= day), None)
    old = (today - timedelta(days=330)).isoformat()
    ch = fund_changes([r for r in mem.rows if r["period"] >= old], cmap, close_on)
    for c in ch:
        c["fund"] = chosen.get(c["fund_cik"], c["fund"])
    n = defaultdict(lambda: {"up": 0, "dn": 0, "period": ""})
    for c in ch:
        if c["kind"] in ("new", "add", "trim", "exit"):
            n[c["symbol"]]["up" if c["kind"] in ("new", "add") else "dn"] += 1
            n[c["symbol"]]["period"] = max(n[c["symbol"]]["period"], c["period"])
    al = {a["symbol"]: a for a in build_alerts({"companies": {}, "insiders": [], "holders": [], "funds": ch, "options": [], "reports": [], "fundamentals": {}}, cfg, today, limit=10**6)}
    if len(n) < 0.5 * store.db.execute("SELECT COUNT(*) FROM deep_flow").fetchone()[0]:
        raise EdgarError(f"13F for {len(n)} stocks only, keeping the previous figures")
    store.db.execute("DELETE FROM deep_flow")
    store.upsert("deep_flow", ["ticker", "up", "dn", "period", "alert"],
                 [{"ticker": s, **v, "alert": json.dumps(al[s], ensure_ascii=False) if s in al else None} for s, v in n.items()])
    store.kv_set("deep_funds_day", today.isoformat())
    print(f"13F: {len(mem.rows)} holdings read, moves in {len(n)} stocks", flush=True)
    return len(n)


# ------------------------------------------------------------------ what the app gets
def _ser(v: dict | None) -> dict:
    return {e: {"value": x} for e, x in (v or {}).items()}


def fundamentals_of(facts: dict, sector: str, q: dict, closes: list, price: float | None) -> dict:
    """The stock page's fundamentals. ``ann``: from the yearly report, because the company files no quarterly one with SEC."""
    if facts.get("q") or facts.get("y"):
        m = {k: _ser(v) for k, v in facts["q"].items()}
        met, y = metrics(m, sector), facts.get("y") or {}
        got = {k: v for k, v in y.items() if k != "end"}
        now, was = {k: v[0] for k, v in got.items()}, {k: v[1] for k, v in got.items() if v[1] is not None}
        met["period_end"] = met.get("period_end") or y.get("end")
        if not met["period_end"]:
            return {}

        def fill(k, v):                                        # only what four equal quarters did not give
            if met.get(k) is None and v is not None:
                met[k] = v
        r1, r0 = now.get("revenue"), was.get("revenue")
        om, om0 = (d["operating_income"] / d["revenue"] if d.get("revenue") and "operating_income" in d else None for d in (now, was))
        fill("revenue_growth_ttm", r1 / r0 - 1 if r1 and r0 and r0 > 0 else None)
        fill("op_margin", om)
        fill("op_margin_chg", om - om0 if om is not None and om0 is not None else None)
        fill("net_income_ttm", now.get("net_income"))
        if sector not in NO_EBITDA_SECTORS and "ocf" in now:
            fill("fcf_ttm", now["ocf"] - now.get("capex", 0.0))
            fill("cash_conversion", met["fcf_ttm"] / met["net_income_ttm"] if (met.get("net_income_ttm") or 0) > 0 else None)
        ours = price * met["shares"] if price and met.get("shares") else None
        odd = bool(q.get("mcap") and price and not (ours and 0.67 < ours / q["mcap"] < 1.5))
        if odd:                                                # several share classes, or a split since the report: Yahoo's market value
            met["shares"] = q["mcap"] / price
        val = valuation(m, met, lambda d: next((c for x, c in reversed(closes) if x <= d), None), price, sector)
        if odd:
            val.pop("pe_pctile", None)
        rev = m.get("revenue") or {}
        met["revenue_yoy"] = yoy(rev, max(rev)) if rev else None
        out = {**met, **val}
    elif facts.get("a"):
        a, cur = {k: v for k, v in facts["a"].items() if k != "cur"}, facts["a"].get("cur")
        end = max(a.get("revenue") or a.get("net_income") or {"": 0})
        prev = next((e for e in sorted(a.get("revenue") or a.get("net_income") or {}, reverse=True) if e and 340 <= _days(e, end) <= 390), None)

        def at(k, e):
            return (a.get(k) or {}).get(e) if e else None

        def div(x, y):
            return x / y if x is not None and y else None
        r, r0 = at("revenue", end), at("revenue", prev)
        om, om0 = div(at("operating_income", end), r), div(at("operating_income", prev), r0)
        ocf, ni = at("ocf", end), at("net_income", end)
        fcf = ocf - (at("capex", end) or 0.0) if ocf is not None and sector not in NO_EBITDA_SECTORS else None
        s1, s0 = at("diluted_shares", end), at("diluted_shares", prev)
        met = {"period_end": end, "revenue_growth_ttm": r / r0 - 1 if r and r0 and r0 > 0 else None, "op_margin": om,
               "op_margin_chg": om - om0 if om is not None and om0 is not None else None,
               "cash_conversion": fcf / ni if fcf is not None and ni and ni > 0 else None, "shares_chg_yoy": s1 / s0 - 1 if s1 and s0 else None}
        val = {}
        if q.get("mcap") and cur == "USD":
            val = {"pe": q["mcap"] / ni if ni and ni > 0 else None, "fcf_yield": fcf / q["mcap"] if fcf is not None else None}
        out = {**met, **val, "ann": 1}
    else:
        return {}
    known = [k for k in ("op_margin_chg", "cash_conversion", "nd_ebitda", "shares_chg_yoy", "revenue_growth_ttm", "pe_pctile") if out.get(k) is not None]
    out["score"] = fund_score(out, out) if known else None
    if out.get("pe") is None and q.get("pe") and out.get("ann"):
        out["pe"] = q["pe"]
    return out


def by_filing(rows: list[dict]) -> list[dict]:
    """Newest first, one line per filing and side: a sale filled at six prices is one sale."""
    out: dict[tuple, dict] = {}
    for r in reversed(rows):
        k = (r["url"], r["code"], r["owner"])
        if k in out:
            out[k]["value"] = (out[k]["value"] or 0) + (r["value"] or 0)
        else:
            out[k] = dict(r)
    return list(out.values())


def shard_of(sym: str) -> str:
    """The app's file of a stock: its first two characters (a one-letter symbol: "F_")."""
    return re.sub(r"[^A-Z0-9]", "_", (sym + "_")[:2])


def build(store: MonitorStore, cfg: MonitorConfig, tick: dict[str, dict], today: date) -> dict[str, dict]:
    """{"deep/<AB>": {symbol: figures}} from what the database holds now."""
    since = (today - timedelta(days=INS_DAYS)).isoformat()
    co = {r["cik"]: r for r in store.rows("SELECT * FROM deep_co")}
    px = {r["ticker"]: (json.loads(r["tech"]) if r["tech"] else None, json.loads(r["wk"] or "[]")) for r in store.rows("SELECT * FROM deep_px")}
    q = {r["ticker"]: r for r in store.rows("SELECT * FROM deep_q")}
    flow = {r["ticker"]: r for r in store.rows("SELECT * FROM deep_flow")}
    tech = {s: t for s, (t, _w) in px.items() if t}
    opts = {o["symbol"]: o for o in option_rows(store, cfg, tech, {s: r["next"] for s, r in q.items()})}
    closes = {s: pd.DataFrame({"close": [c for _d, c in w]}, index=pd.to_datetime([d for d, _c in w])) for s, (_t, w) in px.items() if w}
    store.db.execute("UPDATE insider_txn SET txn_date=substr(txn_date,1,10) WHERE LENGTH(txn_date)>10")
    irows = enrich_insiders(store.rows("SELECT * FROM insider_txn WHERE filing_date>=? ORDER BY filing_date", (since,)), closes)
    # whether it is the first purchase in a year is not known from 90 days of filings, so it is never claimed
    for r in irows:
        r.pop("first_in_12m", None)
    iscore, ins = insider_scores(irows, today), defaultdict(list)
    for r in irows:
        role = role_of(r)
        ins[r["symbol"]].append({"symbol": r["symbol"], "owner": r["owner_name"], "role": role, "role_he": ROLE_HE[role], "code": r["code"], "code_he": CODE_HE[r["code"]],
                                 "filing_date": r["filing_date"], "price": r["price"], "value": r["value"], "plan": bool(r["is_10b5_1"]), "stake_pct": r.get("stake_pct"),
                                 "ret_3m_before": r.get("ret_3m_before"), "url": W.index_url(int(r["issuer_cik"] or 0), r["accession"])})
    hold = defaultdict(list)
    for r in store.rows("SELECT * FROM holders13 WHERE filing_date>=? ORDER BY filing_date DESC", ((today - timedelta(days=HOLD_DAYS)).isoformat(),)):
        hold[r["symbol"]].append(r)
    waiting = {r["ticker"] for r in store.rows("SELECT DISTINCT ticker FROM deep_doc WHERE state=0 AND kind='ins'")}
    out: dict[str, dict] = {}
    for s, k in tick.items():
        c, t, o, m = co.get(k["cik"]) or {}, tech.get(s), opts.get(s), k["main"]
        sec, quote = sector_of_sic(c.get("sic")), q.get(s) or {}
        f = fundamentals_of(json.loads(c["facts"]), sec, quote, px.get(s, (None, []))[1], (t or {}).get("close")) if c.get("facts") else {}
        fl, I, H = flow.get(s), ins.get(m, []), hold.get(m, [])
        n = fl["up"] + fl["dn"] if fl else 0
        parts = {"insider": iscore.get(m), "technical": tech_score(t) if t else None, "fundamental": f.get("score"),
                 "options": options_component(o, (o or {}).get("confirmed")), "institutional": (fl["up"] - fl["dn"]) / n * 0.6 if n else None}
        rep = json.loads(c["last_rep"]) if c.get("last_rep") else None
        al = build_alerts({"companies": {}, "insiders": [{**x, "symbol": s} for x in I], "holders": [{**x, "symbol": s} for x in H], "funds": [], "options": [o] if o else [],
                           "reports": [{**rep, "symbol": s}] if rep else [], "fundamentals": {s: f}}, cfg, today)
        if fl and fl["alert"]:
            al = sorted(al + [json.loads(fl["alert"])], key=lambda a: a["date"], reverse=True)
        buy, sell = (sum(x["value"] or 0 for x in I if x["code"] == code) for code in "PS")
        d = {"x": sec, "ty": quote.get("type"), "sc": {"total": composite(parts), **parts}}
        if c.get("sub_day"):
            d["ins"] = {"buy": buy, "sell": sell, "wait": int(m in waiting),
                        "l": [{x: r[x] for x in ("owner", "role_he", "code", "code_he", "filing_date", "value", "url")} for r in by_filing(I)[:6]]}
            d["ev"] = json.loads(c["ev"] or "[]")
        d["inst"] = {"up": fl["up"] if fl else None, "dn": fl["dn"] if fl else None, "n": len(H), "last": [H[0]["holder"], H[0]["pct"], H[0]["url"]] if H else None}
        if o:
            d["opt"] = {x: o[x] for x in ("asof", "n_flagged", "flagged_premium", "score", "implied_move")}
        if t:
            d["tech"] = {x: t.get(x) for x in ("date", "ret_1m", "ret_3m", "rs_sector_3m", "trend", "rsi", "vol_ratio")}
        if f:
            d["fund"] = {x: f.get(x) for x in ("period_end", "revenue_growth_ttm", "op_margin", "pe", "fcf_yield", "ann")}
        d["rep"] = {"next": quote.get("next") if (quote.get("next") or "") >= today.isoformat() else None, "est": quote.get("est"), "last": rep}
        d["al"] = [{x: a[x] for x in ("date", "severity", "text")} for a in al[:5]]
        out.setdefault("deep/" + shard_of(s), {})[s] = d
    return _clean(_round(out))


def _round(o):
    if isinstance(o, float):
        return round(o, 4) if abs(o) < 1000 else round(o)
    if isinstance(o, dict):
        return {k: _round(v) for k, v in o.items()}
    return [_round(v) for v in o] if isinstance(o, list) else o


def coverage(parts: dict[str, dict]) -> dict[str, int]:
    """How many stocks have each figure (for the log)."""
    n: dict[str, int] = defaultdict(int)
    for d in (x for p in parts.values() for x in p.values()):
        n["stocks"] += 1
        n["sector"] += bool(d["x"])
        n["score"] += d["sc"]["total"] is not None
        n["filings"] += "ins" in d
        n["insider trades"] += bool((d.get("ins") or {}).get("l"))
        n["funds"] += d["inst"]["up"] is not None
        n["13D/G"] += d["inst"]["n"] > 0
        n["options"] += "opt" in d
        n["technical"] += "tech" in d
        for k, v in (d.get("fund") or {}).items():
            if k != "period_end":
                n[k] += v is not None
        n["last report"] += d["rep"]["last"] is not None
        n["next report"] += d["rep"]["next"] is not None
        n["events"] += bool(d.get("ev"))
        n["alerts"] += bool(d["al"])
    return dict(n)


def prune(store: MonitorStore, today: date) -> None:
    ins, hold = ((today - timedelta(days=n)).isoformat() for n in (INS_DAYS + 10, HOLD_DAYS + 10))
    store.db.execute("DELETE FROM insider_txn WHERE filing_date<?", (ins,))
    store.db.execute("DELETE FROM holders13 WHERE filing_date<?", (hold,))
    store.db.execute("DELETE FROM deep_doc WHERE (kind='ins' AND date<?) OR date<?", (ins, hold))
    for t in ("opt_daily", "opt_flagged", "opt_iv", "opt_confirm"):
        store.db.execute(f"DELETE FROM {t} WHERE asof<?", ((today - timedelta(days=45)).isoformat(),))
    for t, col in (("wide_queue", "date"), ("wide_rep", "filing_date")):
        store.db.execute(f"DELETE FROM {t} WHERE {col}<?", ((today - timedelta(days=20)).isoformat(),))
    store.db.commit()
    store.db.execute("VACUUM")


# ------------------------------------------------------------------ one run
def run(cfg: MonitorConfig, budget_s: float, sb=None, client=None, provider=None, sample: tuple[str, ...] = ()) -> dict[str, dict]:
    from .collectors import make_client
    from .prices import YFinancePrices
    from .publish import upload

    store = MonitorStore(cfg.db_path)
    store.db.executescript(SCHEMA)
    W.ensure_schema(store)
    client, provider = client or make_client(cfg), provider or YFinancePrices()
    now, clock = datetime.now(NY), Clock(budget_s)
    today = datetime.now(timezone.utc).date()
    W.refresh_index(client, store, today)
    tracked = set(all_symbols(cfg.universe))
    tick = stocks(store, tracked)
    cos = {k["cik"]: s for s, k in tick.items() if k["main"] == s}
    for k in tick.values():                                     # the second share class of a tracked company: its filings are read under this name
        if k["main"] in tracked:
            cos.setdefault(k["cik"], k["main"])
    names = {r["ticker"]: r["name"] for r in store.rows("SELECT ticker, name FROM wide_index") if r["ticker"] in tracked or r["ticker"] in set(cos.values())}
    syms = sorted(tick)
    print(f"deep scan: {len(syms)} stocks of {len(cos)} companies, {budget_s / 60:.0f} minutes", flush=True)
    parts: dict[str, dict] = {}

    def publish() -> None:
        nonlocal parts
        parts = build(store, cfg, tick, today)
        if sb is not None and sb.enabled:
            sent = store.kv_get("uploaded", {}) or {}
            seen = sent.get("deep", {}) if sent.get("day") == today.isoformat() else {}      # all of them once a day
            try:
                k = upload(sb, {f"pro/{n}.json": p for n, p in parts.items()}, seen=seen)
            finally:
                store.kv_set("uploaded", {"day": today.isoformat(), "deep": seen})
            print(f"deep scan: {k} of {len(parts)} files uploaded", flush=True)

    def sectors() -> dict[str, str]:
        sic = {r["cik"]: r["sic"] for r in store.rows("SELECT cik, sic FROM deep_co")}
        return {s: sector_of_sic(sic.get(k["cik"])) for s, k in tick.items()}
    steps = [("lists", lambda: step_lists(client, store, cos, today, clock)), ("quotes", lambda: step_quotes(store, syms, today)),
             ("prices", lambda: step_prices(store, provider, syms, now, clock, sectors())),
             ("options", lambda: step_options(store, cfg, syms, now, Clock(min(clock.left(), max(900, budget_s / 3))))),
             ("funds", lambda: step_funds(client, store, cfg, names, set(cos.values()) - tracked, today) if clock.left() > 900 else 0),
             ("facts", lambda: step_facts(client, store, cos, today, clock)), ("filings", lambda: step_docs(client, store, clock))]
    try:
        for name, f in steps:
            t0 = time.monotonic()
            try:
                n = f()
                store.kv_set(f"deep_ok_{name}", datetime.now(timezone.utc).isoformat())
                print(f"   {name:<8} ok  {n} in {time.monotonic() - t0:.0f}s", flush=True)
            except Exception as exc:  # noqa: BLE001  (one source that fails never holds up the others)
                print(f"   {name:<8} ERR {type(exc).__name__}: {str(exc)[:200]}", flush=True)
            if time.monotonic() - t0 > 600:
                publish()
        prune(store, today)
        publish()
        print("coverage: " + ", ".join(f"{k} {v}" for k, v in coverage(parts).items()), flush=True)
        left = store.rows("SELECT kind, COUNT(*) n FROM deep_doc WHERE state=0 GROUP BY kind")
        print("still waiting: " + (", ".join(f"{r['kind']} {r['n']}" for r in left) or "nothing"), flush=True)
        for s in sample:
            print("SAMPLE " + json.dumps({s: parts.get("deep/" + shard_of(s), {}).get(s)}, ensure_ascii=False), flush=True)
    finally:
        store.close()
    return parts


def main() -> None:
    from .config import load_monitor_config
    from .publish import supabase_from_env

    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True)
    ap.add_argument("--budget", type=float, default=2400)
    ap.add_argument("--dry", action="store_true", help="collect and count, upload nothing")
    ap.add_argument("--sample", default="")
    a = ap.parse_args()
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "WARNING"))
    cfg = load_monitor_config(a.config)
    run(cfg, a.budget, None if a.dry else supabase_from_env(), sample=tuple(x for x in a.sample.split(",") if x))


if __name__ == "__main__":
    main()
