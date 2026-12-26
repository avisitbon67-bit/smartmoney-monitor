"""Which 13F filers the bot follows, and how their changes are cut down to a size a phone can load.

The list is not typed by hand: SEC publishes every quarter a "Form 13F data set" (public domain) with all the filers,
their names, CIKs and portfolio totals. The bot follows, in this order: the funds in the config file, well-known names
(STAR_NAMES, matched to the names in SEC's own file, so a CIK is never guessed), and then the largest filers,
up to ``max_funds``. The list is rebuilt when SEC posts a new data set.
"""
from __future__ import annotations

import csv
import io
import logging
import re
import tempfile
import zipfile
from collections import defaultdict
from datetime import datetime

from ..edgar import EdgarError

log = logging.getLogger(__name__)

PAGE = "https://www.sec.gov/data-research/sec-markets-data/form-13f-data-sets"
_ZIP = re.compile(r'href="([^"]*?(\d{2}[a-z]{3}\d{4})-(\d{2}[a-z]{3}\d{4})_form13f\.zip)"', re.I)

# start of the filer's name as SEC lists it. A name that matches nothing is only logged.
STAR_NAMES = ("TIGER GLOBAL MANAGEMENT", "BAUPOST GROUP", "THIRD POINT", "APPALOOSA", "LONE PINE CAPITAL", "VIKING GLOBAL",
              "DUQUESNE FAMILY OFFICE", "SOROS FUND MANAGEMENT", "GREENLIGHT CAPITAL", "ICAHN CARL", "ELLIOTT INVESTMENT MANAGEMENT",
              "STARBOARD VALUE", "TRIAN FUND MANAGEMENT", "VALUEACT", "TCI FUND MANAGEMENT", "D1 CAPITAL PARTNERS",
              "WHALE ROCK CAPITAL", "MAVERICK CAPITAL", "GLENVIEW CAPITAL", "ARK INVESTMENT MANAGEMENT", "BAILLIE GIFFORD",
              "ALTIMETER CAPITAL", "DRAGONEER", "SITUATIONAL AWARENESS", "BALYASNY", "SCHONFELD", "WALLEYE CAPITAL", "MARSHALL WACE",
              "TUDOR INVESTMENT", "HIMALAYA CAPITAL", "AKRE CAPITAL", "PAULSON", "OAKTREE CAPITAL", "FARALLON", "JANA PARTNERS",
              "SCION ASSET", "CORVEX", "HOUND PARTNERS", "LIGHT STREET", "PERCEPTIVE ADVISORS", "BAKER BROS", "RA CAPITAL",
              "NORGES BANK", "GIC", "JANE STREET", "SUSQUEHANNA INTERNATIONAL")


def _norm(name: str) -> str:
    return " ".join(re.sub(r"[^A-Z0-9 ]", " ", (name or "").upper()).split())


def newest_dataset(html: str) -> str | None:
    best = max(_ZIP.findall(html), key=lambda m: datetime.strptime(m[2].lower(), "%d%b%Y"), default=None)
    if not best:
        return None
    return best[0] if best[0].startswith("http") else "https://www.sec.gov" + best[0]


def read_filers(fh) -> list[dict]:
    """Data set ZIP -> one row per filer (its latest full 13F-HR): cik, name, value. The holdings table is not opened."""
    with zipfile.ZipFile(fh) as z:
        names = {n.rsplit("/", 1)[-1].upper(): n for n in z.namelist()}

        def table(name):
            with z.open(names[f"{name}.TSV"]) as f:
                yield from csv.DictReader(io.TextIOWrapper(f, encoding="utf-8", errors="replace"), delimiter="\t", quoting=csv.QUOTE_NONE)

        subs = {}
        for r in table("SUBMISSION"):
            if r["SUBMISSIONTYPE"] == "13F-HR":
                day = tuple(datetime.strptime(r[k].title(), "%d-%b-%Y") for k in ("PERIODOFREPORT", "FILING_DATE"))
                subs[r["ACCESSION_NUMBER"]] = (str(int(r["CIK"])), day)
        title = {r["ACCESSION_NUMBER"]: r["FILINGMANAGER_NAME"] for r in table("COVERPAGE") if r["ACCESSION_NUMBER"] in subs}
        value = {r["ACCESSION_NUMBER"]: float(r["TABLEVALUETOTAL"] or 0) for r in table("SUMMARYPAGE") if r["ACCESSION_NUMBER"] in subs}
    last: dict[str, dict] = {}
    for acc, (cik, day) in subs.items():
        if cik not in last or day > last[cik]["day"]:
            last[cik] = {"cik": cik, "name": title.get(acc, cik), "value": value.get(acc, 0.0), "day": day}
    return list(last.values())


def choose(filers: list[dict], fixed: dict[str, str], n: int) -> tuple[dict[str, str], list[str]]:
    """({cik: name} of at most ``n`` funds, the CIKs of the well-known ones). The configured funds always stay."""
    out = dict(fixed)
    ranked = sorted(filers, key=lambda f: -f["value"])
    for star in STAR_NAMES:
        hit = next((f for f in ranked if (_norm(f["name"]) + " ").startswith(star + " ")), None)
        if hit is None:
            log.info("13F: no filer named %s", star)
        elif len(out) < n:
            out.setdefault(hit["cik"], hit["name"])
    stars = list(out)
    for f in ranked:
        if len(out) >= n:
            break
        out.setdefault(f["cik"], f["name"])
    return out, stars


def refresh(client, store, cfg) -> None:
    """Rebuild the list when SEC posted a new data set (four times a year) or the setting changed."""
    url = newest_dataset(client._get(PAGE))
    if not url:
        raise EdgarError("no 13F data set on SEC's page")
    want = [url, cfg.max_funds, sorted(cfg.funds), list(STAR_NAMES)]
    if store.kv_get("funds_src") == want:
        return
    with tempfile.TemporaryFile() as fh:
        with client.s.get(url, timeout=120, stream=True) as r:
            if r.status_code != 200:
                raise EdgarError(f"HTTP {r.status_code} for {url}")
            for chunk in r.iter_content(1 << 20):
                fh.write(chunk)
        fh.seek(0)
        filers = read_filers(fh)
    chosen, stars = choose(filers, cfg.funds, cfg.max_funds)
    store.kv_set("funds_list", chosen)
    store.kv_set("funds_stars", stars)
    store.kv_set("funds_src", want)
    log.info("13F: following %d of %d filers (%d well-known)", len(chosen), len(filers), len(stars))


def tracked(store, cfg) -> dict[str, str]:
    return (store.kv_get("funds_list") if cfg.max_funds else None) or dict(cfg.funds)


def for_phone(funds: list[dict], stars: set[str], top: int = 6, top_stars: int = 8) -> dict:
    """All funds are counted (``breadth``), but only the largest moves of each company are listed: with hundreds of
    funds the full list would be tens of MB. ``breadth`` is {symbol: {kind: number of funds}}."""
    by, breadth = defaultdict(list), {}
    for f in funds:
        if f["kind"] not in ("hold", "first_report"):
            by[f["symbol"]].append(f)
            b = breadth.setdefault(f["symbol"], {})
            b[f["kind"]] = b.get(f["kind"], 0) + 1
    keep = []
    for rows in by.values():
        rows = sorted(rows, key=lambda f: -abs((f["value"] or 0) - (f["prev_value"] or 0)))
        first = rows[:top]
        keep += first + [f for f in rows[top:] if f["fund_cik"] in stars][:top_stars]
    keep.sort(key=lambda f: (f["filing_date"], abs((f["value"] or 0) - (f["prev_value"] or 0))), reverse=True)
    return {"funds": keep, "breadth": breadth, "n_funds": len({f["fund_cik"] for f in funds})}
