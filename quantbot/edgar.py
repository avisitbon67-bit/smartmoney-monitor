"""SEC EDGAR access for PUBLIC filings only: Form 4 (insider transactions) and 13F-HR (institutional
holdings). Nothing here touches non-public information, and the bot must never be fed any.

SEC fair-access rules (https://www.sec.gov/os/accessing-edgar-data): declare a descriptive
User-Agent with a contact e-mail and stay below 10 requests per second. This client sleeps
between requests (~8/s), sends the declared User-Agent, retries politely and caches documents.

The parsers (``parse_form4``, ``parse_13f_info_table``) are covered by offline tests on sample XML
written from the public form specifications. The HTTP client could not be run against the live
service where this code was written: run ``quantbot doctor`` and a small ``refresh-signals``
first and inspect what lands in the database.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import date
from pathlib import Path

log = logging.getLogger(__name__)
MIN_INTERVAL = 0.12      # seconds between requests: ~8 req/s < SEC limit of 10 req/s


class EdgarError(RuntimeError):
    pass


# ----------------------------------------------------------------------------------
# parsing
# ----------------------------------------------------------------------------------
def _safe_parse(xml_text: str) -> ET.Element:
    """Parse filing XML, refusing DTD/entity declarations (never present in genuine SEC ownership or
    13F documents, and the classic vehicle for entity-expansion attacks on the stdlib parser)."""
    head = xml_text[:4096].upper()
    if "<!DOCTYPE" in head or "<!ENTITY" in xml_text.upper():
        raise ET.ParseError("DTD / entity declarations are not accepted in filing XML")
    return _strip_ns(ET.fromstring(xml_text))


def _strip_ns(root: ET.Element) -> ET.Element:
    for el in root.iter():
        if isinstance(el.tag, str):
            el.tag = el.tag.split("}", 1)[-1]
    return root


def _txt(el: ET.Element | None, path: str) -> str | None:
    if el is None:
        return None
    n = el.find(path)
    return n.text.strip() if n is not None and n.text and n.text.strip() else None


def _num(s: str | None) -> float:
    try:
        return float(s.replace(",", "")) if s else 0.0
    except ValueError:
        return 0.0


def _flag(el: ET.Element | None, tag: str) -> int:
    return int((_txt(el, tag) or "").lower() in ("1", "true"))


def parse_form4(xml_text: str, filing_date: str, accession: str, symbol: str | None = None) -> list[dict]:
    """Non-derivative transactions of one Form 4 as flat dict rows (matching ``insider_txn``)."""
    root = _safe_parse(xml_text)
    issuer_cik = _txt(root, "issuer/issuerCik") or ""
    sym = (symbol or _txt(root, "issuer/issuerTradingSymbol") or "").upper()
    owner = root.find("reportingOwner")
    owner_cik = _txt(owner, "reportingOwnerId/rptOwnerCik") or ""
    owner_name = _txt(owner, "reportingOwnerId/rptOwnerName") or ""
    rel = owner.find("reportingOwnerRelationship") if owner is not None else None
    title = _txt(rel, "officerTitle") or ""
    doc_10b5 = (_txt(root, "aff10b5One") or "").lower() in ("1", "true")
    footnotes = {f.get("id"): (f.text or "") for f in root.findall("footnotes/footnote")}
    rows: list[dict] = []
    table = root.find("nonDerivativeTable")
    if table is None:
        return rows
    for i, tx in enumerate(table.findall("nonDerivativeTransaction")):
        code = _txt(tx, "transactionCoding/transactionCode") or ""
        shares = _num(_txt(tx, "transactionAmounts/transactionShares/value"))
        price = _num(_txt(tx, "transactionAmounts/transactionPricePerShare/value"))
        fn_ids = [e.get("id") for e in tx.iter("footnoteId")]
        in_plan = doc_10b5 or any("10b5-1" in footnotes.get(f, "").lower() for f in fn_ids)
        rows.append({
            "accession": accession, "idx": i, "symbol": sym, "issuer_cik": issuer_cik,
            "owner_cik": owner_cik, "owner_name": owner_name,
            "is_officer": _flag(rel, "isOfficer"), "is_director": _flag(rel, "isDirector"),
            "is_ten_pct": _flag(rel, "isTenPercentOwner"), "officer_title": title,
            "txn_date": _txt(tx, "transactionDate/value") or "", "filing_date": filing_date,
            "code": code, "acq_disp": _txt(tx, "transactionAmounts/transactionAcquiredDisposedCode/value") or "",
            "shares": shares, "price": price, "value": shares * price,
            "owned_after": _num(_txt(tx, "postTransactionAmounts/sharesOwnedFollowingTransaction/value")),
            "is_10b5_1": int(in_plan),
        })
    return rows


def parse_13f_info_table(xml_text: str) -> dict[str, dict]:
    """Aggregate a 13F information table by CUSIP. Options (put/call) and bonds are skipped."""
    root = _safe_parse(xml_text)
    out: dict[str, dict] = {}
    for it in root.iter("infoTable"):
        if _txt(it, "putCall"):
            continue
        if (_txt(it, "shrsOrPrnAmt/sshPrnamtType") or "SH").upper() != "SH":
            continue
        cusip = (_txt(it, "cusip") or "").upper()
        if not cusip:
            continue
        d = out.setdefault(cusip, {"issuer": _txt(it, "nameOfIssuer") or "", "shares": 0.0, "value": 0.0})
        d["shares"] += _num(_txt(it, "shrsOrPrnAmt/sshPrnamt"))
        d["value"] += _num(_txt(it, "value"))
    return out


# ----------------------------------------------------------------------------------
# HTTP client
# ----------------------------------------------------------------------------------
@dataclass
class Filing:
    accession: str
    form: str
    filing_date: str
    report_date: str
    primary_doc: str


class EdgarClient:
    def __init__(self, user_agent: str, cache_dir: str | Path | None = None, session=None,
                 min_interval: float = MIN_INTERVAL, max_retries: int = 3):
        if not user_agent or "@" not in user_agent:
            raise ValueError("EDGAR requires a descriptive User-Agent that includes a contact e-mail, "
                             "e.g. general.sec_user_agent = 'Jane Doe jane@example.com'")
        if session is None:
            import requests  # lazy

            session = requests.Session()
        self.s = session
        self.s.headers.update({"User-Agent": user_agent, "Accept-Encoding": "gzip, deflate"})
        self.cache = Path(cache_dir) if cache_dir else None
        if self.cache:
            self.cache.mkdir(parents=True, exist_ok=True)
        self.min_interval, self.max_retries = min_interval, max_retries
        self._last = 0.0
        self._tickers: dict[str, int] | None = None

    def _get(self, url: str, cache: bool = False) -> str:
        path = self.cache / (hashlib.sha1(url.encode()).hexdigest() + ".txt") if (cache and self.cache) else None
        if path is not None and path.exists():
            return path.read_text(encoding="utf-8")
        err: Exception | None = None
        for i in range(self.max_retries):
            wait = self.min_interval - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
            try:
                r = self.s.get(url, timeout=30)
            except Exception as exc:  # noqa: BLE001
                err = exc
                time.sleep(1.0 * 2 ** i)
                continue
            if r.status_code == 200:
                if path is not None:
                    path.write_text(r.text, encoding="utf-8")
                return r.text
            if r.status_code in (429, 500, 502, 503, 504):
                err = EdgarError(f"HTTP {r.status_code}")
                time.sleep(2.0 * 2 ** i)
                continue
            if r.status_code == 403:
                raise EdgarError(f"403 for {url}: check the User-Agent declaration and request rate")
            raise EdgarError(f"HTTP {r.status_code} for {url}")
        raise EdgarError(f"giving up on {url}: {err}")

    def ticker_cik(self) -> dict[str, int]:
        if self._tickers is None:
            js = json.loads(self._get("https://www.sec.gov/files/company_tickers.json", cache=False))
            self._tickers = {v["ticker"].upper(): int(v["cik_str"]) for v in js.values()}
        return self._tickers

    def cik_for(self, symbol: str) -> int | None:
        t = self.ticker_cik()
        return t.get(symbol.upper()) or t.get(symbol.upper().replace("-", ".")) or t.get(symbol.upper().replace(".", "-"))

    def submissions(self, cik: int) -> dict:
        return json.loads(self._get(f"https://data.sec.gov/submissions/CIK{int(cik):010d}.json"))

    def filings(self, cik: int, forms: tuple[str, ...], since: date | None = None,
                sub: dict | None = None) -> list[Filing]:
        sub = sub or self.submissions(cik)
        rec = (sub.get("filings") or {}).get("recent") or {}
        out: list[Filing] = []
        for i, acc in enumerate(rec.get("accessionNumber", [])):
            form = rec["form"][i]
            if form not in forms:
                continue
            fd = rec["filingDate"][i]
            if since and fd < since.isoformat():
                continue
            out.append(Filing(acc, form, fd, (rec.get("reportDate") or [""] * (i + 1))[i] or "",
                              (rec.get("primaryDocument") or [""] * (i + 1))[i] or ""))
        return sorted(out, key=lambda f: f.filing_date, reverse=True)

    @staticmethod
    def doc_url(cik: int, accession: str, doc: str) -> str:
        return f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}/{doc}"

    def form4_xml(self, issuer_cik: int, f: Filing) -> str:
        # primaryDocument for Form 4 usually points at the XSL-rendered HTML (xslF345X05/<name>.xml);
        # the raw XML lives at the same name without the xsl folder.
        raw = re.sub(r"^xsl[^/]*/", "", f.primary_doc)
        return self._get(self.doc_url(issuer_cik, f.accession, raw), cache=True)

    def filing_files(self, cik: int, accession: str) -> list[str]:
        js = json.loads(self._get(self.doc_url(cik, accession, "index.json"), cache=True))
        return [it["name"] for it in (js.get("directory") or {}).get("item", [])]

    def info_table_xml(self, cik: int, f: Filing) -> str:
        names = [n for n in self.filing_files(cik, f.accession) if n.lower().endswith(".xml")]
        cands = [n for n in names if "primary_doc" not in n.lower()]
        cands.sort(key=lambda n: (("info" not in n.lower() and "table" not in n.lower()), n))
        if not cands:
            raise EdgarError(f"no information-table XML in {f.accession}")
        return self._get(self.doc_url(cik, f.accession, cands[0]), cache=True)


# ----------------------------------------------------------------------------------
# collectors (network) -> rows for the Store
# ----------------------------------------------------------------------------------
def collect_form4(client: EdgarClient, store, symbol: str, since: date, max_filings: int = 400) -> int:
    cik = client.cik_for(symbol)
    if cik is None:
        log.warning("no CIK for %s", symbol)
        return 0
    n = 0
    for f in client.filings(cik, ("4", "4/A"), since)[:max_filings]:
        if store.insider_seen(f.accession):
            continue
        try:
            rows = parse_form4(client.form4_xml(cik, f), f.filing_date, f.accession, symbol=symbol)
        except (EdgarError, ET.ParseError) as exc:
            log.warning("form4 %s %s: %s", symbol, f.accession, exc)
            continue
        n += store.upsert_insider(rows)
    return n


def collect_13f(client: EdgarClient, store, cik: str | int, n_latest: int = 2, sub: dict | None = None, keep=None) -> int:
    """``keep``: optional {cusip: issuer} -> set of the CUSIPs worth storing."""
    cik = int(cik)
    sub = sub or client.submissions(cik)
    name = sub.get("name", "")
    rows = []
    for f in client.filings(cik, ("13F-HR",), sub=sub)[:n_latest]:
        try:
            table = parse_13f_info_table(client.info_table_xml(cik, f))
        except (EdgarError, ET.ParseError) as exc:
            log.warning("13F %s %s: %s", cik, f.accession, exc)
            continue
        wanted = keep({c: d["issuer"] for c, d in table.items()}) if keep else table
        for cusip, d in table.items():
            if cusip not in wanted:
                continue
            rows.append({"filer_cik": str(cik), "filer_name": name, "period": f.report_date or f.filing_date,
                         "filing_date": f.filing_date, "cusip": cusip, "issuer": d["issuer"],
                         "shares": d["shares"], "value": d["value"]})
    return store.upsert_13f(rows)


class OpenFigiMapper:
    """CUSIP -> ticker through the free OpenFIGI mapping API (optional; or supply a CSV)."""

    URL = "https://api.openfigi.com/v3/mapping"

    def __init__(self, api_key: str = "", session=None):
        if session is None:
            import requests  # lazy

            session = requests.Session()
        self.s, self.key = session, api_key
        self.batch = 100 if api_key else 10
        self.pause = 0.3 if api_key else 2.6

    def map(self, cusips: list[str]) -> dict[str, str]:
        out: dict[str, str] = {}
        headers = {"Content-Type": "application/json"}
        if self.key:
            headers["X-OPENFIGI-APIKEY"] = self.key
        for i in range(0, len(cusips), self.batch):
            chunk = cusips[i:i + self.batch]
            jobs = [{"idType": "ID_CUSIP", "idValue": c, "exchCode": "US"} for c in chunk]
            try:
                r = self.s.post(self.URL, headers=headers, data=json.dumps(jobs), timeout=30)
                if r.status_code != 200:
                    log.warning("OpenFIGI HTTP %s", r.status_code)
                    continue
                for c, res in zip(chunk, r.json()):
                    data = res.get("data") or []
                    if data and data[0].get("ticker"):
                        out[c] = data[0]["ticker"].upper()
            except Exception as exc:  # noqa: BLE001
                log.warning("OpenFIGI failed: %s", exc)
            time.sleep(self.pause)
        return out
