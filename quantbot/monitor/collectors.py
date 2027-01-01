"""Network jobs. Each one is idempotent (filings are keyed by accession number) and safe to re-run;
everything comes from PUBLIC sources (SEC EDGAR, a market-data provider for option chains)."""
from __future__ import annotations

import csv
import json
import os
import time
import logging
import re
import xml.etree.ElementTree as ET
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from . import funds as F
from ..edgar import EdgarClient, EdgarError, collect_13f, collect_form4
from ..smartmoney import CsvOptionsProvider, YFinanceOptionsProvider, detect_unusual
from .config import MonitorConfig
from .db import MonitorStore
from .events import queue_from
from .fundamentals import METRICS
from .options_extra import atm_iv, confirm_flagged, implied_move
from .parsing import (HOLDER_FORMS, REPORT_FORMS, classify_report, concept_units, instant_series, match_cusips,
                      parse_schedule13, quarterly_series)
from .prices import MARKET, SECTOR_ETF, YFinancePrices, frames_to_rows, last_complete_session
from .universe import sector_of

log = logging.getLogger(__name__)
NY = ZoneInfo("America/New_York")


def make_client(cfg: MonitorConfig, session=None) -> EdgarClient:
    return EdgarClient(cfg.sec_user_agent, cache_dir=cfg.cache_dir, session=session)


def _recent(sub: dict) -> list[dict]:
    rec = (sub.get("filings") or {}).get("recent") or {}
    keys = list(rec.keys())
    n = len(rec.get("accessionNumber", []))
    return [{k: (rec[k][i] if i < len(rec[k]) else "") for k in keys} for i in range(n)]


def _index_url(cik: int, acc: str) -> str:
    return f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc.replace('-', '')}/{acc}-index.htm"


# ----------------------------------------------------------------------------------
def sync_companies(client: EdgarClient, store: MonitorStore, cfg: MonitorConfig) -> int:
    js = json.loads(client._get("https://www.sec.gov/files/company_tickers.json"))
    by = {v["ticker"].upper(): v for v in js.values()}
    rows, missing = [], []
    for sym, sec in sector_of(cfg.universe).items():
        v = by.get(sym) or by.get(sym.replace("-", ".")) or by.get(sym.replace(".", "-"))
        if not v:
            missing.append(sym)
        rows.append({"symbol": sym, "sector": sec, "cik": int(v["cik_str"]) if v else None,
                     "title": v["title"] if v else ""})
    store.set_companies(rows)
    if missing:
        log.warning("no SEC CIK for: %s", ", ".join(missing))
    return len(rows) - len(missing)


# Per-company jobs share each run's time: with ~500 companies a job works through them in turns and
# resumes where the previous run stopped, so a run stays short and every company is reached in order.
JOB_BUDGET_S = float(os.environ.get("MONITOR_JOB_BUDGET", "240"))


def _rotation(store: MonitorStore, name: str, items: list, budget_s: float | None = None):
    if not items:
        return
    budget_s = JOB_BUDGET_S if budget_s is None else budget_s
    start = int(store.kv_get(f"rot_{name}", 0) or 0) % len(items)
    t0, done = time.monotonic(), 0
    for item in items[start:] + items[:start]:
        if done and time.monotonic() - t0 > budget_s:
            log.info("%s: time budget reached after %d of %d, resumes next run", name, done, len(items))
            break
        yield item
        done += 1
        store.kv_set(f"rot_{name}", (start + done) % len(items))


def _companies(store: MonitorStore) -> list[dict]:
    return [c for c in store.companies() if c["cik"]]


# ----------------------------------------------------------------------------------
def fix_issuers(store: MonitorStore) -> int:
    """A company's filing list also holds the Form 4s it files as an OWNER of another company (Berkshire buying Delta).
    Such rows go to the company whose shares were traded, or out of sight ("#CIK") when it is not followed."""
    bad = ("SELECT t.rowid FROM insider_txn t JOIN companies c ON c.symbol=t.symbol WHERE c.cik IS NOT NULL "
           "AND t.issuer_cik<>'' AND CAST(t.issuer_cik AS INT)<>CAST(c.cik AS INT)")
    for r in store.rows(f"SELECT DISTINCT accession, symbol FROM insider_txn WHERE rowid IN ({bad})"):
        store.db.execute("DELETE FROM alert_log WHERE type LIKE 'insider%' AND symbol=? AND url LIKE ?", (r["symbol"], f"%{r['accession'].replace('-', '')}%"))
    n = store.db.execute(f"UPDATE insider_txn SET symbol=COALESCE((SELECT symbol FROM companies WHERE CAST(cik AS INT)=CAST(issuer_cik AS INT) LIMIT 1), "
                         f"'#' || CAST(issuer_cik AS INT)) WHERE rowid IN ({bad})").rowcount
    store.db.commit()
    return n


def job_insiders(client, store: MonitorStore, cfg: MonitorConfig) -> int:
    since = date.today() - timedelta(days=max(cfg.insider_days, cfg.insider_collect_days))
    n = 0
    for c in _rotation(store, "insiders", _companies(store)):
        try:
            n += collect_form4(client, store, c["symbol"], since)
        except EdgarError as exc:
            log.warning("insiders %s: %s", c["symbol"], exc)
    log.info("insiders: %d rows moved to the company whose shares were traded", fix_issuers(store))
    return n


def job_holders(client, store: MonitorStore, cfg: MonitorConfig) -> int:
    since = (date.today() - timedelta(days=cfg.holders_days)).isoformat()
    n = 0
    for c in _rotation(store, "holders", _companies(store)):
        try:
            sub = client.submissions(c["cik"])
        except EdgarError as exc:
            log.warning("holders %s: %s", c["symbol"], exc)
            continue
        for f in _recent(sub):
            if f["form"] not in HOLDER_FORMS or f["filingDate"] < since or store.seen("holders13", f["accessionNumber"]):
                continue
            info = {"holder": None, "pct": None, "shares": None}
            doc = re.sub(r"^xsl[^/]*/", "", f.get("primaryDocument") or "")
            if doc.lower().endswith(".xml"):
                try:
                    info = parse_schedule13(client._get(client.doc_url(c["cik"], f["accessionNumber"], doc), cache=True))
                except (EdgarError, ET.ParseError) as exc:
                    log.info("13D/G parse %s: %s", f["accessionNumber"], exc)
            n += store.upsert("holders13", ["accession", "symbol", "form", "filing_date", "holder", "pct", "shares", "url"],
                              [{"accession": f["accessionNumber"], "symbol": c["symbol"], "form": f["form"],
                                "filing_date": f["filingDate"], **info, "url": _index_url(c["cik"], f["accessionNumber"])}])
    return n


FUND_VERSION = 2          # bump when METRICS changes: every company is refreshed once


def job_reports(client, store: MonitorStore, cfg: MonitorConfig) -> int:
    since = (date.today() - timedelta(days=cfg.reports_days)).isoformat()
    n = 0
    refreshed = set(store.kv_get(f"fund_v{FUND_VERSION}", []))
    for c in _rotation(store, "reports", _companies(store)):
        try:
            sub = client.submissions(c["cik"])
        except EdgarError as exc:
            log.warning("reports %s: %s", c["symbol"], exc)
            continue
        try:
            queue_from(store, c["symbol"], c["cik"], sub)       # its 8-K filings, for "אירועים אחרונים"
        except Exception as exc:  # noqa: BLE001 - never stop the reports over this
            log.warning("events %s: %s", c["symbol"], exc)
        new_periodic = False
        rows = []
        for f in _recent(sub):
            if f["form"] not in REPORT_FORMS or f["filingDate"] < since:
                continue
            kind = classify_report(f["form"], f.get("items", ""))
            if not kind or store.seen("reports", f["accessionNumber"]):
                continue
            new_periodic |= kind in ("annual", "quarterly")
            rows.append({"accession": f["accessionNumber"], "symbol": c["symbol"], "form": f["form"], "kind": kind,
                         "filing_date": f["filingDate"], "report_date": f.get("reportDate", ""),
                         "items": f.get("items", ""),
                         "url": client.doc_url(c["cik"], f["accessionNumber"], f.get("primaryDocument") or "")})
        n += store.upsert("reports", ["accession", "symbol", "form", "kind", "filing_date", "report_date", "items", "url"], rows)
        if new_periodic or c["symbol"] not in refreshed:
            refresh_fundamentals(client, store, c)
            refreshed.add(c["symbol"])
            store.kv_set(f"fund_v{FUND_VERSION}", sorted(refreshed))      # progress survives an interrupted run
    return n


def refresh_fundamentals(client, store: MonitorStore, c: dict, keep: int = 20) -> int:
    """All METRICS for one company (first tag with recent data wins; companies switch tags over time)."""
    rows = []
    recent = (date.today() - timedelta(days=200)).isoformat()
    for metric, (kind, ns, names) in METRICS.items():
        for name in names:
            url = f"https://data.sec.gov/api/xbrl/companyconcept/CIK{int(c['cik']):010d}/{ns}/{name}.json"
            try:
                js = json.loads(client._get(url))
            except EdgarError:
                continue            # 404: tag not used by this company
            facts = concept_units(js)
            series = (instant_series(facts) if kind == "instant"
                      else quarterly_series(facts, allow_derive=(kind == "duration")))
            if not series:
                continue
            for end, r in list(series.items())[-keep:]:
                rows.append({"symbol": c["symbol"], "metric": metric, "period_end": end, "period_start": r["start"],
                             "value": r["value"], "filed": r["filed"], "form": r["form"], "derived": int(r["derived"])})
            if max(series) >= recent:
                break
    return store.upsert("fundamentals", ["symbol", "metric", "period_end", "period_start", "value", "filed", "form", "derived"], rows)


# ----------------------------------------------------------------------------------
def job_funds(client, store: MonitorStore, cfg: MonitorConfig) -> int:
    if cfg.max_funds:
        try:
            F.refresh(client, store, cfg)
        except Exception as exc:  # noqa: BLE001 - keep following the current list
            log.warning("13F list: %s", exc)
    funds = F.tracked(store, cfg)
    known = store.cusip_map()
    big = bool(cfg.max_funds and store.kv_get("funds_src"))

    def keep(issuers: dict[str, str]) -> set[str]:
        """Only holdings in the tracked companies are stored: hundreds of full portfolios would swell the database."""
        return {c for c in issuers if c in known}

    n, done = 0, store.kv_get("funds_done", {})
    for cik in _rotation(store, "funds", list(funds)):
        try:
            sub = client.submissions(int(cik))
            latest = client.filings(int(cik), ("13F-HR",), sub=sub)[:1]
            if not latest or done.get(cik) == latest[0].accession:
                continue            # newest 13F already stored
            got = collect_13f(client, store, cik, n_latest=2, sub=sub, keep=keep if big else None)
            n += got
            if got:
                done[cik] = latest[0].accession
                store.kv_set("funds_done", done)
                store.db.execute("DELETE FROM inst_holding WHERE filer_cik=? AND period NOT IN "
                                 "(SELECT DISTINCT period FROM inst_holding WHERE filer_cik=? ORDER BY period DESC LIMIT 2)",
                                 (str(int(cik)), str(int(cik))))
                store.db.commit()
        except EdgarError as exc:
            log.warning("13F %s: %s", cik, exc)
    if not big:
        update_cusip_map(store, cfg)          # otherwise the map comes from SEC's data set (funds.refresh)
    log.info("13F: %d of %d funds stored", sum(c in done for c in funds), len(funds))
    return n


def update_cusip_map(store: MonitorStore, cfg: MonitorConfig) -> int:
    known = store.cusip_map()
    issuers = {r["cusip"]: r["issuer"] for r in store.rows("SELECT DISTINCT cusip, issuer FROM inst_holding")
               if r["cusip"] not in known}
    companies = {c["symbol"]: c["title"] for c in store.companies() if c["title"]}
    mapping = match_cusips(issuers, companies)
    if cfg.cusip_csv and Path(cfg.cusip_csv).exists():
        with open(cfg.cusip_csv, newline="") as fh:
            for r in csv.DictReader(fh):
                mapping[r["cusip"].strip().upper()] = r["symbol"].strip().upper()
    store.set_cusip_map(mapping)
    return len(mapping)


# ----------------------------------------------------------------------------------
def market_open(now: datetime | None = None) -> bool:
    from .community import trading_day
    t = (now or datetime.now(NY)).astimezone(NY)
    return trading_day(t.date()) and dtime(9, 30) <= t.time() <= dtime(16, 15)


def options_provider(cfg: MonitorConfig):
    p = cfg.options.provider
    if p == "yfinance":
        try:
            import yfinance  # noqa: F401
        except ImportError as exc:
            raise RuntimeError("yfinance is not installed (pip install yfinance), or set options.provider = 'csv'") from exc
        return YFinanceOptionsProvider(max_dte=cfg.options.max_dte)
    if p == "csv":
        return CsvOptionsProvider(cfg.options.csv_path)
    return None


def store_chain(store: MonitorStore, cfg: MonitorConfig, sym: str, chain: list, asof: date) -> bool:
    """One company's option chain -> the day's flow, its flagged contracts, implied volatility and yesterday's confirmation."""
    hist = [h["net_signed_premium"] for h in store.options_history(sym, asof.isoformat(), cfg.options.history_days)]
    try:
        flow = detect_unusual(chain, asof, cfg.options, hist_net=hist)
    except Exception as exc:  # noqa: BLE001  (one bad chain must not stop the other 164)
        log.warning("options %s: %s", sym, exc)
        return False
    store.upsert_options_daily([{"asof": asof.isoformat(), "symbol": sym, "net_signed_premium": flow.net_signed_premium,
                                 "flagged_premium": flow.flagged_premium, "call_volume": flow.call_volume,
                                 "put_volume": flow.put_volume, "n_flagged": flow.n_flagged, "score": flow.score}])
    top = sorted(flow.flagged or [], key=lambda x: -x["premium"])[:25]
    prev = store.rows("SELECT asof, contracts FROM opt_flagged WHERE symbol=? AND asof<? ORDER BY asof DESC LIMIT 1",
                      (sym, asof.isoformat()))
    store.put_flagged(asof.isoformat(), sym, chain[0].underlying_price, top)
    iv = atm_iv(chain, asof)
    mv = implied_move(chain, asof)
    store.upsert("opt_iv", ["asof", "symbol", "atm_iv", "implied_move", "move_expiry"],
                 [{"asof": asof.isoformat(), "symbol": sym, "atm_iv": iv,
                   "implied_move": mv[0] if mv else None, "move_expiry": mv[1] if mv else None}])
    if prev and prev[0]["contracts"]:
        conf = confirm_flagged(json.loads(prev[0]["contracts"]), chain)
        if conf["n"]:
            store.upsert("opt_confirm", ["asof", "symbol", "checked_on", "n", "n_confirmed", "premium", "premium_confirmed"],
                         [{"asof": prev[0]["asof"], "symbol": sym, "checked_on": asof.isoformat(), **conf}])
    return True


def drop_holiday_options(store: MonitorStore) -> int:
    """Chains read while the exchange was shut repeat the last session: saved under the holiday they would count that session twice."""
    from .community import NYSE_OFF
    off, n = sorted(NYSE_OFF), 0
    marks = ",".join("?" * len(off))
    for t in ("opt_daily", "opt_flagged", "opt_iv", "opt_confirm"):
        n += store.db.execute(f"DELETE FROM {t} WHERE asof IN ({marks})", off).rowcount
    n += store.db.execute(f"DELETE FROM alert_log WHERE type='options' AND date IN ({marks})", off).rowcount
    store.db.commit()
    if n:
        log.info("options: %d rows saved on a holiday removed", n)
    return n


def job_options(store: MonitorStore, cfg: MonitorConfig, provider=None, asof: date | None = None) -> int:
    provider = provider or options_provider(cfg)
    if provider is None:
        return 0
    asof = asof or datetime.now(NY).date()
    n = 0
    for c in _rotation(store, "options", list(store.companies())):
        sym = c["symbol"]
        try:
            chain = provider.chain(sym, asof)
        except Exception as exc:  # noqa: BLE001  (unofficial sources fail in many ways)
            log.warning("options %s: %s", sym, exc)
            continue
        if not chain:
            continue
        n += store_chain(store, cfg, sym, chain, asof)
    return n


# ----------------------------------------------------------------------------------
def job_quotes(store: MonitorStore, cfg: MonitorConfig, provider=None, now=None, force: bool = False) -> int:
    """Current (≈15 min delayed) price of every company, sector ETF, SPY and VIX during the US session.
    The daily-bar technicals stay on completed closes; this only feeds the 'live' price and day change."""
    now = now or datetime.now(NY)
    if not force and not market_open(now):
        return 0
    provider = provider or YFinancePrices()
    syms = [c["symbol"] for c in store.companies()] + list(SECTOR_ETF.values()) + MARKET
    session = now.astimezone(NY).date().isoformat()
    from .wide import refresh_live                        # every other listed stock (the light scan): a few list requests, before the long round
    try:
        light = refresh_live(store, provider, session)
    except Exception as exc:  # noqa: BLE001  (the tracked companies go on, whatever happens here)
        log.warning("light scan prices: %s", exc)
        light = 0
    got = provider.quotes(syms)
    n = store.upsert("quotes", ["symbol", "price", "ts", "session"],
                     [{"symbol": s, "price": p, "ts": ts, "session": session} for s, (p, ts) in got.items()])
    return n + light


# ----------------------------------------------------------------------------------
# Major US indices and their futures (Yahoo, ~15 min delayed), shown free on the overview, like a quotes app.
INDICES = [("^DJI", "דאו ג'ונס 30", "US30"), ("^GSPC", "S&P 500", "US500"), ("^IXIC", 'נאסד"ק', "IXIC"),
           ("^NDX", 'נאסד"ק 100', "NDX"), ("^RUT", "ראסל 2000", "US2000"), ("^VIX", "S&P 500 VIX", "VIX")]
FUTURES = [("YM=F", "דאו ג'ונס 30", "US30"), ("ES=F", "S&P 500", "US500"), ("NQ=F", 'נאסד"ק 100', "USTECH"),
           ("RTY=F", "ראסל 2000", "US2000"), ("VX=F", "S&P 500 VIX", "VX"), ("EMD=F", "S&P MidCap 400", "DM")]
# forex, commodities and crypto (Yahoo; forex and crypto trade around the clock), free like the indices
FOREX = [("ILS=X", "דולר / שקל", "USD/ILS"), ("EURILS=X", "יורו / שקל", "EUR/ILS"), ("EURUSD=X", "יורו / דולר", "EUR/USD"),
         ("GBPUSD=X", "ליש\"ט / דולר", "GBP/USD"), ("JPY=X", "דולר / ין", "USD/JPY"), ("DX-Y.NYB", "מדד הדולר", "DXY")]
COMMODITIES = [("GC=F", "זהב", "GOLD"), ("SI=F", "כסף", "SILVER"), ("CL=F", "נפט WTI", "WTI"), ("BZ=F", "נפט ברנט", "BRENT"),
               ("NG=F", "גז טבעי", "NATGAS"), ("HG=F", "נחושת", "COPPER")]
CRYPTO = [("BTC-USD", "ביטקוין", "BTC"), ("ETH-USD", "את'ריום", "ETH"), ("SOL-USD", "סולנה", "SOL"), ("XRP-USD", "ריפל", "XRP"),
          ("BNB-USD", "BNB", "BNB"), ("DOGE-USD", "דוג'קוין", "DOGE")]

# the cards with a mini chart at the top of the home screen (their day's line is fetched with the indices)
SPARK = ["^GSPC", "^NDX", "^DJI", "^RUT", "^VIX", "ILS=X", "GC=F", "CL=F", "BTC-USD",
         "ES=F", "NQ=F", "YM=F", "RTY=F"]              # the futures take the indices' place while Wall Street is closed


def fresh_settlement(store: MonitorStore, dq: dict, provider, now: datetime | None = None) -> dict:
    """A future's previous close has to move once a trading day (from 18:00 in New York the next one). When Yahoo still gives
    the close of the trading day before, the change counts yesterday twice: the last settlement is asked for separately."""
    now = now or datetime.now(NY)
    day = now.date() + timedelta(days=1 if now.hour >= 18 else 0)
    while day.weekday() >= 5:
        day += timedelta(days=1)
    seen, today = store.kv_get("settle", {}) or {}, day.isoformat()
    futs = {s: v for s, v in dq.items() if s.endswith("=F")}
    for s, (_, pc, *_rest) in futs.items():
        rec = seen.get(s) or {}
        if rec.get("day") != today:              # a new trading day: what Yahoo gave on the one before is kept beside it
            seen[s] = {"day": today, "was": rec.get("pc"), "pc": pc}
        elif pc != rec.get("pc"):
            # it moved during the day: Yahoo caught up. What it gave first is kept, in case it goes back to it
            seen[s] = {**rec, "was": rec["pc"] if rec.get("was") is None else rec["was"], "pc": pc}
    store.kv_set("settle", seen)
    # nothing recorded yet (the first day this runs): ask as well, the answer is used only when Yahoo has no bars
    stuck = [s for s, (_, pc, *_rest) in futs.items() if seen[s].get("was") in (None, pc)]
    if not stuck or not hasattr(provider, "last_settlement"):
        return dq
    asked = provider.last_settlement(stuck)
    same = [s for s, pc in asked.items() if abs(pc / dq[s][1] - 1) < 1e-6]
    if len(same) * 2 >= len(asked):               # most agree: Yahoo's own ones are up to date (or nothing is known)
        return dq
    got = {s: pc for s, pc in asked.items() if s not in same and abs(pc / dq[s][1] - 1) < 0.15}
    for s, pc in got.items():
        log.info("settlement %s: %.2f is a day old, %.2f used", s, dq[s][1], pc)
        dq[s] = (dq[s][0], pc, *dq[s][2:])
    if got:                                       # no change is better than a wrong one
        move = lambda s: dq[s][0] / dq[s][1] - 1  # noqa: E731
        hide = [s for s in stuck if s not in got and s not in same]
        # Brent moves with WTI; far apart, Yahoo compares the new month's contract with the one that ended
        if "BZ=F" in got and "CL=F" in got and abs(move("BZ=F") - move("CL=F")) > 0.025:
            hide.append("BZ=F")
        for s in hide:
            log.info("settlement %s: no sure one, its change is not shown", s)
            dq[s] = (dq[s][0], None, *dq[s][2:])
    return dq


def job_indices(store: MonitorStore, cfg: MonitorConfig, provider=None) -> int:
    """Last value, previous close and date of every index and future (futures trade almost around the clock)."""
    provider = provider or YFinancePrices()
    syms = [s for s, _, _ in INDICES + FUTURES + FOREX + COMMODITIES + CRYPTO]
    got = provider.last_two(syms)
    if hasattr(provider, "day_quote"):            # Yahoo's own price and previous close: the change its quote page shows
        try:
            dq = fresh_settlement(store, provider.day_quote(syms), provider)
            for s, (px, pc, *at) in dq.items():
                day = at[0] if at and at[0] else got[s][2] if s in got else datetime.now(NY).date().isoformat()
                got[s] = (px, pc, day)
            for s in ("ES=F", "NQ=F", "YM=F", "GC=F", "BTC-USD"):
                if s in dq and dq[s][1]:
                    log.info("indices %s %.2f prev %.2f (%+.2f%%)", s, dq[s][0], dq[s][1], (dq[s][0] / dq[s][1] - 1) * 100)
        except Exception as exc:  # noqa: BLE001
            log.info("day quote: %s", exc)
    store.kv_set("indices", {s: list(v) for s, v in got.items()})
    if hasattr(provider, "put_call"):              # SPY put/call volume, every 30 minutes, the day's last one is kept
        try:
            pcr, now = store.kv_get("pcr", {}) or {}, datetime.now(NY)
            last = store.kv_get("pcr_at", "")
            if market_open(now) and (not last or (now - datetime.fromisoformat(last)).total_seconds() > 1800):
                v = provider.put_call("SPY")
                if v:
                    pcr[now.date().isoformat()] = v
                    store.kv_set("pcr", dict(sorted(pcr.items())[-400:]))
                    store.kv_set("pcr_at", now.isoformat())
                    log.info("put/call SPY %.3f", v)
        except Exception as exc:  # noqa: BLE001
            log.info("put/call: %s", exc)
    if hasattr(provider, "intraday"):             # the day's line for the cards on the home screen
        try:
            sp = provider.intraday(SPARK)
            if sp:
                store.kv_set("spark", sp)
        except Exception as exc:  # noqa: BLE001
            log.info("intraday: %s", exc)
    return len(got)


# ----------------------------------------------------------------------------------
def job_prices(store: MonitorStore, cfg: MonitorConfig, provider=None, now=None) -> int:
    """Daily bars for the companies, the 11 sector ETFs, SPY and VIX (5 years first, then the last month),
    plus each company's next earnings date once a day."""
    provider = provider or YFinancePrices()
    now = now or datetime.now(NY)
    last = last_complete_session(now)
    syms = [c["symbol"] for c in store.companies()] + list(SECTOR_ETF.values()) + MARKET
    have = store.db.execute("SELECT COUNT(DISTINCT symbol) FROM px_daily").fetchone()[0]
    period = "5y" if have < len(syms) * 0.8 else "1mo"
    rows = frames_to_rows(provider.fetch(syms, period), last)
    if period != "5y":   # a symbol added later (e.g. the Nasdaq index) gets its full history once
        known = {r[0] for r in store.db.execute("SELECT DISTINCT symbol FROM px_daily")}
        new = [s for s in syms if s not in known]
        if new:
            rows += frames_to_rows(provider.fetch(new, "5y"), last)
        # a split since the last download: the stored history is in the old share basis, so it is fetched again
        first = {}
        for r in rows:
            if r["symbol"] in known and (r["symbol"] not in first or r["date"] < first[r["symbol"]]["date"]):
                first[r["symbol"]] = r
        split = [s for s, r in first.items() if r["close"] and (o := store.db.execute(
            "SELECT close FROM px_daily WHERE symbol=? AND date=?", (s, r["date"])).fetchone()) and o[0] and not 0.8 < o[0] / r["close"] < 1.25]
        if split:
            log.info("prices: history fetched again after a split: %s", ", ".join(split))
            rows += frames_to_rows(provider.fetch(split, "5y"), last)
    n = store.upsert("px_daily", ["symbol", "date", "open", "high", "low", "close", "volume"], rows)
    today = now.date().isoformat()
    if store.kv_get("calendar_day") != today and hasattr(provider, "calendar"):
        cal = []
        for c in store.companies():
            try:
                d = provider.calendar(c["symbol"])
            except Exception as exc:  # noqa: BLE001
                log.info("calendar %s: %s", c["symbol"], exc)
                continue
            if d:
                cal.append({"symbol": c["symbol"], "next_date": d, "updated": today})
        store.upsert("earnings_cal", ["symbol", "next_date", "updated"], cal)
        store.kv_set("calendar_day", today)
    return n
