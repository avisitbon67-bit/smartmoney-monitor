"""Light scan of every NYSE/Nasdaq-listed company (about 6,000), next to the fully tracked universe.

For each company outside the tracked universe the bot keeps:
  * a daily close and day change (Yahoo, one batch download after the US close),
  * open-market insider purchases and sales (Form 4, codes P and S),
  * 5% holders (Schedule 13D / 13G),
  * periodic and current reports (10-K, 10-Q, 8-K) with links to EDGAR.

Filings are found from SEC's own lists, not by polling 6,000 companies: the "latest filings" feed for
today and the daily form index for the previous days. Only the filings of listed companies are opened,
and every run works within a time budget, resuming where the previous run stopped.

Published as ``search.json`` (every listed symbol and name, for the app's search) and one small file per
first letter, ``wide/<L>.json``, that the app loads when a stock without full tracking is opened.
"""
from __future__ import annotations

import logging
import os
import re
import time
from datetime import date, datetime, timedelta
from xml.etree import ElementTree as ET

from ..edgar import EdgarError, parse_form4
from .db import MonitorStore
from .parsing import parse_schedule13

log = logging.getLogger(__name__)

EXCHANGES = ("Nasdaq", "NYSE")
# units, warrants, rights and preferred series are not stocks people search for (BRK-B or BF-B stay)
_NOT_COMMON = re.compile(r"-(U|UN|UT|W|WS|WT|WI|R|RT|RI|P[A-Z]?|PR[A-Z]?)$")
INS_FORMS = ("4", "4/A")
HOLD_FORMS = ("SC 13D", "SC 13D/A", "SC 13G", "SC 13G/A", "SCHEDULE 13D", "SCHEDULE 13D/A", "SCHEDULE 13G", "SCHEDULE 13G/A")
REP_FORMS = ("10-K", "10-Q", "8-K", "10-K/A", "10-Q/A")
FEED_TYPES = ("4", "SCHEDULE 13D", "SCHEDULE 13G", "SC 13D", "SC 13G", "10-K", "10-Q", "8-K")
KEEP_DAYS = 120
BACKFILL_DAYS = 10            # business days of daily indexes read on the first run
BUDGET_S = float(os.environ.get("MONITOR_WIDE_BUDGET", "240"))
PER_SYMBOL = {"ins": 25, "hold": 12, "rep": 10}

SCHEMA = """
CREATE TABLE IF NOT EXISTS wide_index (ticker TEXT PRIMARY KEY, cik INT, name TEXT, exchange TEXT);
CREATE INDEX IF NOT EXISTS ix_wide_index_cik ON wide_index(cik);
CREATE TABLE IF NOT EXISTS wide_queue (accession TEXT PRIMARY KEY, kind TEXT, ticker TEXT, cik INT, date TEXT, path TEXT, tries INT DEFAULT 0);
CREATE TABLE IF NOT EXISTS wide_ins (accession TEXT, idx INT, ticker TEXT, owner TEXT, role TEXT, code TEXT, txn_date TEXT,
  filing_date TEXT, shares REAL, price REAL, value REAL, plan INT, url TEXT, PRIMARY KEY (accession, idx));
CREATE INDEX IF NOT EXISTS ix_wide_ins ON wide_ins(ticker, filing_date);
CREATE TABLE IF NOT EXISTS wide_hold (accession TEXT PRIMARY KEY, ticker TEXT, form TEXT, filing_date TEXT, holder TEXT, pct REAL, shares REAL, url TEXT);
CREATE TABLE IF NOT EXISTS wide_rep (accession TEXT PRIMARY KEY, ticker TEXT, form TEXT, filing_date TEXT, url TEXT);
CREATE TABLE IF NOT EXISTS wide_px (ticker TEXT PRIMARY KEY, close REAL, prev REAL, date TEXT);
"""


def ensure_schema(store: MonitorStore) -> None:
    store.db.executescript(SCHEMA)


# ------------------------------------------------------------------ the listed companies
def refresh_index(client, store: MonitorStore, today: date | None = None) -> int:
    """SEC's ticker file with exchanges, once a day: every NYSE / Nasdaq symbol with its CIK and name."""
    import json

    today = (today or date.today()).isoformat()
    if store.kv_get("wide_index_day2") == today and store.db.execute("SELECT 1 FROM wide_index LIMIT 1").fetchone():
        return 0
    js = json.loads(client._get("https://www.sec.gov/files/company_tickers_exchange.json"))
    fields = js["fields"]
    rows = []
    for rec in js["data"]:
        d = dict(zip(fields, rec))
        tic = str(d.get("ticker") or "").upper().replace(".", "-")
        if d.get("exchange") in EXCHANGES and tic and not _NOT_COMMON.search(tic):
            rows.append({"ticker": str(d["ticker"]).upper().replace(".", "-"), "cik": int(d["cik"]),
                         "name": d.get("name") or "", "exchange": d["exchange"]})
    if rows:
        store.db.execute("DELETE FROM wide_index")
        store.upsert("wide_index", ["ticker", "cik", "name", "exchange"], rows)
        store.kv_set("wide_index_day2", today)
    return len(rows)


def _cik_map(store: MonitorStore, skip: set[str]) -> dict[int, str]:
    """CIK -> the company's main ticker (the shortest one, e.g. the common share), tracked companies left out."""
    out: dict[int, str] = {}
    for r in store.rows("SELECT ticker, cik FROM wide_index ORDER BY LENGTH(ticker), ticker"):
        if r["ticker"] in skip:
            out.setdefault(r["cik"], "")          # tracked: known, but not scanned here
        else:
            out.setdefault(r["cik"], r["ticker"])
    return {k: v for k, v in out.items() if v}


def _kind(form: str) -> str | None:
    f = form.upper().strip()
    return "ins" if f in INS_FORMS else "hold" if f in HOLD_FORMS else "rep" if f in REP_FORMS else None


def _queue(store: MonitorStore, items: list[dict]) -> int:
    n = 0
    for it in items:
        if it["kind"] == "rep":            # a report needs no download: the list entry is enough
            n += store.upsert("wide_rep", ["accession", "ticker", "form", "filing_date", "url"],
                              [{"accession": it["accession"], "ticker": it["ticker"], "form": it["form"],
                                "filing_date": it["date"], "url": index_url(it["cik"], it["accession"])}])
            continue
        if store.seen("wide_ins", it["accession"]) or store.seen("wide_hold", it["accession"]):
            continue
        store.db.execute("INSERT OR IGNORE INTO wide_queue (accession, kind, ticker, cik, date, path) VALUES (?,?,?,?,?,?)",
                         (it["accession"], it["kind"], it["ticker"], it["cik"], it["date"], it["path"]))
        n += 1
    store.db.commit()
    return n


def index_url(cik: int, acc: str) -> str:
    return f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc.replace('-', '')}/{acc}-index.htm"


# ------------------------------------------------------------------ finding filings
_IDX_ROW = re.compile(r"^(\S.*?)\s{2,}(.*?)\s{2,}(\d{1,10})\s{2,}(\d{8})\s{2,}(\S+)\s*$")


def parse_daily_index(text: str, cik_map: dict[int, str]) -> list[dict]:
    """Rows of a daily ``form.YYYYMMDD.idx`` for listed (not tracked) companies and the forms we keep.
    A Form 4 is listed under the issuer and under each reporting person; only the issuer row matches."""
    out, seen = [], set()
    for line in text.splitlines():
        m = _IDX_ROW.match(line)
        if not m:
            continue
        form, _name, cik, d, path = m.groups()
        kind = _kind(form)
        tic = cik_map.get(int(cik))
        if not kind or not tic:
            continue
        acc = path.rsplit("/", 1)[-1].replace(".txt", "")
        if acc in seen:
            continue
        seen.add(acc)
        out.append({"accession": acc, "kind": kind, "form": form.strip(), "ticker": tic, "cik": int(cik),
                    "date": f"{d[:4]}-{d[4:6]}-{d[6:]}", "path": path})
    return out


_ATOM_ENTRY = re.compile(r"<entry>(.*?)</entry>", re.S)
_ATOM_TITLE = re.compile(r"<title>(.*?)</title>", re.S)
_ATOM_LINK = re.compile(r'<link[^>]*href="([^"]+)"')
_ATOM_UPDATED = re.compile(r"<updated>(\d{4}-\d{2}-\d{2})")
_TITLE = re.compile(r"^(.+?) - (.*) \((\d{10})\) \((Issuer|Subject|Filer|Reporting|Filed by)\)", re.S)


def parse_current_feed(xml_text: str, cik_map: dict[int, str]) -> list[dict]:
    """EDGAR 'latest filings' Atom feed: today's filings, newest first."""
    out = []
    for body in _ATOM_ENTRY.findall(xml_text):
        t = _ATOM_TITLE.search(body)
        l = _ATOM_LINK.search(body)
        u = _ATOM_UPDATED.search(body)
        if not (t and l):
            continue
        m = _TITLE.match(t.group(1).strip())
        if not m:
            continue
        form, _name, cik, role = m.groups()
        kind = _kind(form)
        tic = cik_map.get(int(cik))
        if not kind or not tic or role in ("Reporting", "Filed by"):
            continue
        link = l.group(1)
        acc = link.rsplit("/", 1)[-1].replace("-index.htm", "").replace("-index.html", "")
        if not re.fullmatch(r"\d{10}-\d{2}-\d{6}", acc):
            continue
        path = f"edgar/data/{int(cik)}/{acc}.txt"
        out.append({"accession": acc, "kind": kind, "form": form.strip(), "ticker": tic, "cik": int(cik),
                    "date": u.group(1) if u else date.today().isoformat(), "path": path})
    return out


def _business_days(end: date, n: int) -> list[date]:
    out, d = [], end
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    return out


def find_filings(client, store: MonitorStore, cik_map: dict[int, str], today: date | None = None) -> int:
    today = today or date.today()
    n = 0
    # previous days: SEC's daily form index (published each evening), each day read once
    done = set(store.kv_get("wide_days", []))
    for d in sorted(_business_days(today - timedelta(days=1), BACKFILL_DAYS)):
        key = d.isoformat()
        if key in done:
            continue
        q = (d.month - 1) // 3 + 1
        try:
            text = client._get(f"https://www.sec.gov/Archives/edgar/daily-index/{d.year}/QTR{q}/form.{d:%Y%m%d}.idx")
        except EdgarError as exc:          # not published yet (or a holiday): try again next run
            log.info("daily index %s: %s", key, exc)
            continue
        n += _queue(store, parse_daily_index(text, cik_map))
        done.add(key)
    store.kv_set("wide_days", sorted(done)[-40:])
    # today: the latest-filings feed, until a page holds nothing new
    for ftype in FEED_TYPES:
        for start in (0, 100, 200):
            url = ("https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=" + ftype.replace(" ", "+")
                   + f"&company=&dateb=&owner=include&start={start}&count=100&output=atom")
            try:
                items = parse_current_feed(client._get(url), cik_map)
            except EdgarError as exc:
                log.info("current feed %s: %s", ftype, exc)
                break
            fresh = [it for it in items if not (store.seen("wide_queue", it["accession"]) or store.seen("wide_ins", it["accession"])
                                                 or store.seen("wide_hold", it["accession"]) or store.seen("wide_rep", it["accession"]))]
            n += _queue(store, fresh)
            if len(fresh) < len(items) or not items:
                break
    return n


# ------------------------------------------------------------------ opening the filings
_OWN = re.compile(r"<ownershipDocument>.*?</ownershipDocument>", re.S)
_XML = re.compile(r"<XML>\s*(.*?)\s*</XML>", re.S | re.I)


def process_queue(client, store: MonitorStore, budget_s: float = BUDGET_S) -> int:
    """Open queued Form 4 and 13D/G filings (oldest first) until the time budget is spent."""
    t0, n = time.monotonic(), 0
    for it in store.rows("SELECT * FROM wide_queue WHERE tries < 3 ORDER BY date, accession"):
        if time.monotonic() - t0 > budget_s:
            break
        try:
            text = client._get("https://www.sec.gov/Archives/" + it["path"])
            if it["kind"] == "ins":
                n += _store_form4(store, it, text)
            else:
                n += _store_13(store, it, text)
            store.db.execute("DELETE FROM wide_queue WHERE accession=?", (it["accession"],))
        except (EdgarError, ET.ParseError, ValueError) as exc:
            log.info("wide %s %s: %s", it["kind"], it["accession"], exc)
            store.db.execute("UPDATE wide_queue SET tries = tries + 1 WHERE accession=?", (it["accession"],))
        store.db.commit()
    return n


def _store_form4(store: MonitorStore, it: dict, text: str) -> int:
    m = _OWN.search(text)
    if not m:
        return 0
    rows = parse_form4(m.group(0), it["date"], it["accession"], symbol=it["ticker"])
    keep = []
    for r in rows:
        if r["code"] not in ("P", "S") or not r["shares"]:
            continue                         # open-market purchases and sales only
        role = ", ".join(x for x in (r["officer_title"], "דירקטור" if r["is_director"] else "",
                                     "בעל 10%" if r["is_ten_pct"] else "") if x) or "בעל עניין"
        keep.append({"accession": r["accession"], "idx": r["idx"], "ticker": it["ticker"], "owner": r["owner_name"],
                     "role": role, "code": r["code"], "txn_date": r["txn_date"], "filing_date": it["date"],
                     "shares": r["shares"], "price": r["price"], "value": r["value"], "plan": r["is_10b5_1"],
                     "url": index_url(it["cik"], it["accession"])})
    if not keep:                             # remember the filing, so it is not opened again
        keep = [{"accession": it["accession"], "idx": -1, "ticker": it["ticker"], "owner": "", "role": "", "code": "",
                 "txn_date": "", "filing_date": it["date"], "shares": 0, "price": 0, "value": 0, "plan": 0, "url": ""}]
    return store.upsert("wide_ins", ["accession", "idx", "ticker", "owner", "role", "code", "txn_date", "filing_date",
                                     "shares", "price", "value", "plan", "url"], keep)


def _store_13(store: MonitorStore, it: dict, text: str) -> int:
    info = {"holder": None, "pct": None, "shares": None}
    for block in _XML.findall(text):
        if "13" in block[:4000] and ("edgarSubmission" in block or "schedule" in block.lower()[:4000]):
            try:
                info = parse_schedule13(block)
                break
            except ET.ParseError:
                continue
    form = "13D" if "13D" in text[:6000] else "13G"
    return store.upsert("wide_hold", ["accession", "ticker", "form", "filing_date", "holder", "pct", "shares", "url"],
                        [{"accession": it["accession"], "ticker": it["ticker"], "form": form, "filing_date": it["date"],
                          **info, "url": index_url(it["cik"], it["accession"])}])


# ------------------------------------------------------------------ prices, once a day
def refresh_prices(store: MonitorStore, provider, skip: set[str], now: datetime | None = None) -> int:
    from zoneinfo import ZoneInfo

    from .prices import last_complete_session

    session = last_complete_session(now or datetime.now(ZoneInfo("America/New_York")))
    key = session.isoformat() if hasattr(session, "isoformat") else str(session)
    if store.kv_get("wide_px_day") == key or provider is None or not hasattr(provider, "last_two"):
        return 0
    syms = [r["ticker"] for r in store.rows("SELECT ticker FROM wide_index ORDER BY ticker") if r["ticker"] not in skip]
    n = 0
    for i in range(0, len(syms), 400):
        try:
            got = provider.last_two(syms[i:i + 400])
        except Exception as exc:  # noqa: BLE001  (Yahoo fails in many ways; the rest still counts)
            log.warning("wide prices %d: %s", i, exc)
            continue
        n += store.upsert("wide_px", ["ticker", "close", "prev", "date"],
                          [{"ticker": s, "close": c, "prev": p, "date": d} for s, (c, p, d) in got.items()])
    if n:
        store.kv_set("wide_px_day", key)
    return n


def refresh_live(store: MonitorStore, provider, session: str) -> int:
    """The day's price (~15 min delayed) of every light-scan stock that traded today, on top of the daily close.
    A stock that has not traded today keeps its last close. After the close refresh_prices writes the final price."""
    ensure_schema(store)
    if not hasattr(provider, "list_quotes"):
        return 0
    tracked = {c["symbol"] for c in store.companies()}
    own = {r["ticker"]: r["prev"] if r["date"] == session else r["close"] for r in store.rows("SELECT * FROM wide_px")}
    syms = [r["ticker"] for r in store.rows("SELECT ticker FROM wide_index ORDER BY ticker") if r["ticker"] not in tracked]
    rows, odd = [], 0
    for s, (px, prev, day) in provider.list_quotes(syms).items():
        if day != session:
            continue
        # a split day: the price is already in new shares and the previous close is not. A huge move counts only when our own close agrees
        if not 0.6 < px / prev < 1.7 and own.get(s) and not 0.7 < prev / own[s] < 1.4:
            odd += 1
            continue
        rows.append({"ticker": s, "close": px, "prev": prev, "date": day})
    n = store.upsert("wide_px", ["ticker", "close", "prev", "date"], rows)
    print(f"light scan prices: {len(rows)} of {len(syms)} traded today, {odd} left out (split day)", flush=True)
    return n


def prune(store: MonitorStore, today: date | None = None) -> None:
    cut = ((today or date.today()) - timedelta(days=KEEP_DAYS)).isoformat()
    for t in ("wide_ins", "wide_hold", "wide_rep"):
        store.db.execute(f"DELETE FROM {t} WHERE filing_date < ?", (cut,))
    store.db.execute("DELETE FROM wide_queue WHERE date < ?", (cut,))
    store.db.commit()


def job_wide(client, store: MonitorStore, cfg, price_provider=None, today: date | None = None) -> int:
    ensure_schema(store)
    tracked = {c["symbol"] for c in store.companies()}
    refresh_index(client, store, today)
    cik_map = _cik_map(store, tracked)
    n = find_filings(client, store, cik_map, today)
    n += process_queue(client, store)
    if price_provider is None:
        try:
            from .prices import YFinancePrices
            price_provider = YFinancePrices()
        except Exception:  # noqa: BLE001
            price_provider = None
    n += refresh_prices(store, price_provider, tracked)
    prune(store, today)
    return n


# ------------------------------------------------------------------ what the app gets
def build_wide_parts(store: MonitorStore) -> dict[str, object]:
    """``search`` (every listed symbol) and ``wide/<L>`` (light data, by the symbol's first letter)."""
    ensure_schema(store)
    tracked = {c["symbol"] for c in store.companies()}
    idx = store.rows("SELECT ticker, name, exchange FROM wide_index ORDER BY ticker")
    if not idx:
        return {}
    search = {"fields": ["t", "n", "x"], "rows": [[r["ticker"], r["name"], "N" if r["exchange"] == "Nasdaq" else "Y"] for r in idx]}
    shards: dict[str, dict] = {}

    def shard(t: str) -> dict:
        k = t[0] if t[:1].isalpha() else "0"
        return shards.setdefault(k, {"px": {}, "ins": {}, "hold": {}, "rep": {}})

    for r in store.rows("SELECT * FROM wide_px"):
        if r["ticker"] not in tracked and r["close"]:
            chg = (r["close"] / r["prev"] - 1) if r["prev"] else None
            shard(r["ticker"])["px"][r["ticker"]] = [round(r["close"], 4), None if chg is None else round(chg, 5), r["date"]]
    q = {"ins": "SELECT ticker, owner, role, code, txn_date, filing_date, shares, price, value, plan, url FROM wide_ins "
                "WHERE idx >= 0 ORDER BY filing_date DESC, accession DESC",
         "hold": "SELECT ticker, form, filing_date, holder, pct, url FROM wide_hold ORDER BY filing_date DESC",
         "rep": "SELECT ticker, form, filing_date, url FROM wide_rep ORDER BY filing_date DESC"}
    for kind, sql in q.items():
        for r in store.rows(sql):
            t = r.pop("ticker")
            if t in tracked:
                continue
            lst = shard(t)[kind].setdefault(t, [])
            if len(lst) < PER_SYMBOL[kind]:
                lst.append(r)
    out: dict[str, object] = {"search": search}
    for k, v in shards.items():
        out[f"wide/{k}"] = v
    return out
