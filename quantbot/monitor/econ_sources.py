"""Official sources of the economic calendar: release dates and published figures, straight from the
US agencies that publish them. All of it is US government work in the public domain; no logos are used.

  BLS     dates: the table below (typed from the agency's published 2027 schedule; its web site refuses
          automated readers, and we respect that). Figures: the public BLS API, which is open to programs.
  BEA     dates: bea.gov release schedule. Figures: the news release pages.
  Census  dates: the economic indicator calendar. Figures: the public time-series files.
  DOL     weekly jobless claims: every Thursday 8:30, exceptions from the department's page. Figures: the release (PDF).
  Fed     dates: the Board's calendar and FOMC pages. Figures: G.17, G.19, H.6 and the FOMC statement.
  Treasury  auctions: treasurydirect.gov (announced and held) and the tentative schedule; the monthly budget: fiscaldata.treasury.gov.
  EIA     weekly crude oil and natural gas stocks: the schedule pages, the series page and the storage file.
  FHFA    house price index: the release dates on its page, the monthly file.

Every parser takes text and returns plain data, so the tests need no network. A figure is kept by
(series, reference period), never by "latest": an event only ever shows the number of its own period.
"""
from __future__ import annotations

import csv
import html
import io
import json
import re
import time
import urllib.error
import urllib.request
import zipfile
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
UA = "Mozilla/5.0 (compatible; LordsAlerts-calendar/1.0; +https://avisitbon67-bit.github.io/smartmoney-monitor/)"
MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"]
ORD = {"first": 1, "second": 2, "third": 3, "fourth": 4, "1st": 1, "2nd": 2, "3rd": 3, "4th": 4}

# ---------------------------------------------------------------- what each release shows
# release -> (source, link, [(title, impact, series, format)]). The impact is OUR fixed rule:
#   high    the Fed's rate decision, press conference and minutes; CPI, PPI, core PCE; the jobs report; retail sales;
#           the first GDP estimate; a speech by the Fed Chair
#   medium  headline PCE and spending, later GDP estimates, jobless claims, JOLTS, durable goods, housing starts,
#           permits, new home sales, industrial production, employment cost index, Beige Book, projections, testimony
#   low     everything else
BLS, BEA, CENSUS, DOL, FED = "BLS", "BEA", "Census", "משרד העבודה", "הפד"
TREASURY, EIA, FHFA = "משרד האוצר", "EIA", "FHFA"
RELEASES = {
    "jobs": (BLS, "https://www.bls.gov/news.release/empsit.nr0.htm", [
        ("Non-Farm Employment Change", "high", "nfp", "k"), ("Unemployment Rate", "high", "unrate", "pct"),
        ("Average Hourly Earnings m/m", "high", "ahe_mm", "pct")]),
    "cpi": (BLS, "https://www.bls.gov/news.release/cpi.nr0.htm", [
        ("CPI m/m", "high", "cpi_mm", "pct"), ("Core CPI m/m", "high", "ccpi_mm", "pct"),
        ("CPI y/y", "high", "cpi_yy", "pct"), ("Core CPI y/y", "high", "ccpi_yy", "pct")]),
    "ppi": (BLS, "https://www.bls.gov/news.release/ppi.nr0.htm", [
        ("PPI m/m", "high", "ppi_mm", "pct"), ("Core PPI m/m", "high", "cppi_mm", "pct"), ("PPI y/y", "medium", "ppi_yy", "pct")]),
    "jolts": (BLS, "https://www.bls.gov/news.release/jolts.nr0.htm", [("JOLTS Job Openings", "medium", "jolts", "m")]),
    "impexp": (BLS, "https://www.bls.gov/news.release/ximpim.nr0.htm", [
        ("Import Prices m/m", "low", "imp_mm", "pct"), ("Export Prices m/m", "low", "exp_mm", "pct")]),
    "eci": (BLS, "https://www.bls.gov/news.release/eci.nr0.htm", [("Employment Cost Index q/q", "medium", "eci", "pct")]),
    "prod": (BLS, "https://www.bls.gov/news.release/prod2.nr0.htm", [
        ("Nonfarm Productivity, annual rate", "low", "prod", "pct"), ("Unit Labor Costs, annual rate", "low", "ulc", "pct")]),
    "gdp1": (BEA, "https://www.bea.gov/data/gdp/gross-domestic-product", [("GDP Advance Estimate", "high", "gdp", "pct")]),
    "gdp2": (BEA, "https://www.bea.gov/data/gdp/gross-domestic-product", [("GDP Second Estimate", "medium", "gdp", "pct")]),
    "gdp3": (BEA, "https://www.bea.gov/data/gdp/gross-domestic-product", [("GDP Third Estimate", "medium", "gdp", "pct")]),
    "pio": (BEA, "https://www.bea.gov/data/income-saving/personal-income", [
        ("Core PCE Price Index m/m", "high", "cpce_mm", "pct"), ("Core PCE Price Index y/y", "high", "cpce_yy", "pct"),
        ("PCE Price Index m/m", "medium", "pce_mm", "pct"), ("PCE Price Index y/y", "medium", "pce_yy", "pct"),
        ("Personal Spending m/m", "medium", "spend_mm", "pct"), ("Personal Income m/m", "low", "inc_mm", "pct")]),
    "ca": (BEA, "https://www.bea.gov/data/intl-trade-investment/international-transactions", [("Current Account", "low", "ca", "b")]),
    "retail": (CENSUS, "https://www.census.gov/retail/sales.html", [
        ("Retail Sales m/m", "high", "retail", "pct"), ("Core Retail Sales m/m", "high", "retail_x", "pct")]),
    "durables": (CENSUS, "https://www.census.gov/manufacturing/m3/adv/current/index.html", [
        ("Durable Goods Orders m/m", "medium", "dur", "pct"), ("Core Durable Goods Orders m/m", "medium", "dur_x", "pct")]),
    "factory": (CENSUS, "https://www.census.gov/manufacturing/m3/current/index.html", [("Factory Orders m/m", "low", "factory", "pct")]),
    "starts": (CENSUS, "https://www.census.gov/construction/nrc/current/index.html", [
        ("Building Permits", "medium", "permits", "ku"), ("Housing Starts", "medium", "starts", "ku")]),
    "newhomes": (CENSUS, "https://www.census.gov/construction/nrs/current/index.html", [("New Home Sales", "medium", "newhomes", "ku")]),
    "constr": (CENSUS, "https://www.census.gov/construction/c30/current/index.html", [("Construction Spending m/m", "low", "constr", "pct")]),
    "businv": (CENSUS, "https://www.census.gov/mtis/current/index.html", [("Business Inventories m/m", "low", "businv", "pct")]),
    "wholesale": (CENSUS, "https://www.census.gov/wholesale/current/index.html", [("Wholesale Inventories m/m", "low", "whinv", "pct")]),
    "trade": (CENSUS, "https://www.census.gov/foreign-trade/Press-Release/current_press_release/index.html", [("Trade Balance", "low", "trade", "b")]),
    "advind": (CENSUS, "https://www.census.gov/econ/indicators/index.html", [
        ("Goods Trade Balance", "low", "goods", "b"), ("Prelim Wholesale Inventories m/m", "low", "whinv_a", "pct"),
        ("Prelim Retail Inventories m/m", "low", "retinv_a", "pct")]),
    "claims": (DOL, "https://www.dol.gov/ui/data.pdf", [
        ("Unemployment Claims", "medium", "claims", "k"), ("Continuing Claims", "low", "cclaims", "kk")]),
    "ip": (FED, "https://www.federalreserve.gov/releases/g17/current/default.htm", [
        ("Industrial Production m/m", "medium", "ip", "pct"), ("Capacity Utilization Rate", "low", "caputil", "pct")]),
    "credit": (FED, "https://www.federalreserve.gov/releases/g19/current/default.htm", [("Consumer Credit", "low", "credit", "b")]),
    "fomc": (FED, "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm", [("Federal Funds Rate", "high", "ffr", "raw")]),
    "fomcsep": (FED, "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm", [("FOMC Economic Projections", "medium", "", "")]),
    "presser": (FED, "https://www.federalreserve.gov/live-broadcast.htm", [("FOMC Press Conference", "high", "", "")]),
    "minutes": (FED, "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm", [("FOMC Meeting Minutes", "high", "", "")]),
    "beige": (FED, "https://www.federalreserve.gov/monetarypolicy/publications/beige-book-default.htm", [("Beige Book", "medium", "", "")]),
    "sloos": (FED, "https://www.federalreserve.gov/data/sloos.htm", [("Senior Loan Officer Survey", "low", "", "")]),
    "m2": (FED, "https://www.federalreserve.gov/releases/h6/current/default.htm", [("M2 Money Supply", "low", "m2", "t")]),
    "budget": (TREASURY, "https://fiscaldata.treasury.gov/datasets/monthly-treasury-statement/", [("Federal Budget Balance", "low", "budget", "b")]),
    "crude": (EIA, "https://www.eia.gov/petroleum/supply/weekly/", [("Crude Oil Inventories", "medium", "crude", "mb")]),
    "natgas": (EIA, "https://ir.eia.gov/ngs/ngs.html", [("Natural Gas Storage", "low", "natgas", "bcf")]),
    "hpi": (FHFA, "https://www.fhfa.gov/data/hpi", [("FHFA House Price Index m/m", "low", "hpi", "pct")]),
}
AUCTION_URL = "https://www.treasurydirect.gov/auctions/upcoming/"

# BLS schedule: typed from https://www.bls.gov/schedule/2027/home.htm and /2026/12_sched_list.htm on 21.12.2026 and compared
# with the OMB list of principal indicators for 2027 (whitehouse.gov, FY2027-PFEI.pdf), which has all but JOLTS.
# ADD THE NEXT YEAR EVERY DECEMBER; the log warns when fewer than 45 days are left.
BLS_DATES = {
    "jobs": ("8:30", "2026-12-04 2027-01-08 2027-02-05 2027-03-05 2027-04-02 2027-05-07 2027-06-04 2027-07-02 2027-08-06 2027-09-03 2027-10-08 2027-11-05 2027-12-03", 1),
    "cpi": ("8:30", "2026-12-10 2027-01-13 2027-02-11 2027-03-10 2027-04-13 2027-05-12 2027-06-10 2027-07-14 2027-08-11 2027-09-14 2027-10-14 2027-11-10 2027-12-10", 1),
    "ppi": ("8:30", "2026-12-15 2027-01-14 2027-02-12 2027-03-12 2027-04-14 2027-05-13 2027-06-11 2027-07-15 2027-08-10 2027-09-10 2027-10-15 2027-11-12 2027-12-15", 1),
    "impexp": ("8:30", "2026-12-17 2027-01-15 2027-02-17 2027-03-17 2027-04-16 2027-05-14 2027-06-16 2027-07-16 2027-08-13 2027-09-17 2027-10-19 2027-11-16 2027-12-16", 1),
}
# release -> [(date, reference period)] where the period is not simply "the month before"
BLS_LISTED = {
    "jolts": ("10:00", "2026-12-01=2026-10 2027-01-05=2026-11 2027-02-02=2026-12 2027-03-09=2027-01 2027-03-30=2027-02 2027-05-04=2027-03 2027-06-02=2027-04 "
                       "2027-06-29=2027-05 2027-08-03=2027-06 2027-08-31=2027-07 2027-10-05=2027-08 2027-11-02=2027-09 2027-12-01=2027-10"),
    "eci": ("8:30", "2027-01-29=2026Q4 2027-04-30=2027Q1 2027-07-30=2027Q2 2027-10-29=2027Q3"),
    "prod": ("8:30", "2026-12-08=2026Q3-R 2027-02-04=2026Q4-P 2027-03-04=2026Q4-R 2027-05-06=2027Q1-P 2027-06-03=2027Q1-R 2027-08-05=2027Q2-P "
                     "2027-09-02=2027Q2-R 2027-11-04=2027Q3-P 2027-12-07=2027Q3-R"),
}


# ---------------------------------------------------------------- small helpers
def get(url: str, data: bytes | None = None, timeout: float = 45.0) -> bytes:
    h = {"User-Agent": UA, "Accept": "*/*"}
    if data:
        h["Content-Type"] = "application/json"
    for wait in (2, 6, None):                              # a dropped connection is tried again; an answer from the site, even 403, is final
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=h), timeout=timeout) as r:  # noqa: S310 (fixed https hosts)
                return r.read()
        except urllib.error.HTTPError:
            raise
        except OSError as exc:
            if wait is None or isinstance(exc, TimeoutError):
                raise OSError(f"{url.split('/')[2]}: {exc}") from None
            time.sleep(wait)
    raise AssertionError("unreachable")


def text(b: bytes | str) -> str:
    """Page -> visible text, tags as '|'."""
    s = b.decode("utf-8", "replace") if isinstance(b, bytes) else b
    s = re.sub(r"(?s)<(script|style).*?</\1>|<!--.*?-->", "", s)
    s = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "|", s)))
    return re.sub(r"[\s|]*\|[\s|]*", "|", s)


def cells(b: bytes | str) -> list[list[str]]:
    s = b.decode("utf-8", "replace") if isinstance(b, bytes) else b
    return [[re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", c))).strip() for c in re.findall(r"(?s)<t[dh]\b.*?</t[dh]>", r)]
            for r in re.findall(r"(?s)<tr\b.*?</tr>", s)]


def utc(day: date, hhmm: str) -> str:
    """'8:30', '10:00 AM' or '2:00 p.m.' New York time on that day -> UTC ISO."""
    m = re.match(r"\s*(\d{1,2}):(\d{2})\s*([ap])?", hhmm.lower())
    h, mi = int(m.group(1)), int(m.group(2))
    if m.group(3) == "p" and h != 12:
        h += 12
    if m.group(3) == "a" and h == 12:
        h = 0
    return datetime(day.year, day.month, day.day, h, mi, tzinfo=ET).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def month_no(name: str) -> int:
    n = name.strip(" .").lower()[:3]
    return next(i + 1 for i, m in enumerate(MONTHS) if m.startswith(n))


def shift(per: str, back: int = 1) -> str:
    """The reference period before: 2027-01 -> 2026-12, 2027Q1 -> 2026Q4, a week -> the week before."""
    if (m := re.fullmatch(r"(\d{4})-(\d\d)", per)):
        n = int(m[1]) * 12 + int(m[2]) - 1 - back
        return f"{n // 12}-{n % 12 + 1:02d}"
    if (m := re.fullmatch(r"(\d{4})Q(\d)", per)):
        n = int(m[1]) * 4 + int(m[2]) - 1 - back
        return f"{n // 4}Q{n % 4 + 1}"
    return (date.fromisoformat(per) - timedelta(days=7 * back)).isoformat()


def before(series: str, per: str, have: dict) -> str | None:
    """Which figure is 'previous' for this event."""
    if series == "gdp":                                   # against the estimate before it; the first against last quarter's third
        q, n = per.split("-")
        return f"{q}-{int(n) - 1}" if n != "1" else f"{shift(q)}-3"
    if series in ("prod", "ulc"):                         # revised against preliminary; preliminary against last quarter
        q, k = per.split("-")
        return f"{q}-P" if k == "R" else f"{shift(q)}-R"
    if series == "ffr" or series.startswith("auc:"):
        return max((k for k in have if k < per), default=None)
    return shift(per)


def period(s: str) -> str | None:
    """'November 2026' -> 2026-11, 'Third Quarter 2026' / '3rd Quarter and Year 2026' -> 2026Q3."""
    if (m := re.search(r"(?i)\b(first|second|third|fourth|1st|2nd|3rd|4th) quarter\b.*?(\d{4})", s)):
        return f"{m[2]}Q{ORD[m[1].lower()]}"
    if (m := re.search(r"(?i)\b(" + "|".join(MONTHS) + r") (\d{4})", s)):
        return f"{m[2]}-{month_no(m[1]):02d}"
    return None


def ev(rel: str, day: date, hhmm: str, per: str | None = None) -> dict:
    return {"rel": rel, "t": utc(day, hhmm), "per": per}


# ---------------------------------------------------------------- release dates
def bls_dates(today: date | None = None) -> list[dict]:
    out = []
    for rel, (hm, days, back) in BLS_DATES.items():
        out += [ev(rel, date.fromisoformat(d), hm, shift(d[:7], back)) for d in days.split()]
    for rel, (hm, pairs) in BLS_LISTED.items():
        out += [ev(rel, date.fromisoformat(d), hm, p) for d, p in (x.split("=") for x in pairs.split())]
    last = max(e["t"] for e in out)[:10]
    if today and (date.fromisoformat(last) - today).days < 45:
        print(f"econ calendar: WARNING the BLS dates in econ_sources.py end on {last}; add the next year's schedule", flush=True)
    return out


def bea_dates(page: bytes | str) -> list[dict]:
    """bea.gov/news/schedule/full and /next-year: rows of 'December 23 8:30 AM | News | title'."""
    out, year = [], None
    for c in cells(page):
        if (m := re.fullmatch(r"Year (\d{4})", c[0] if c else "")):
            year = int(m[1])
            continue
        m = re.match(r"([A-Z][a-z]+) (\d{1,2}) (\d{1,2}:\d{2} [AP]M)", c[0] if c else "")
        if not (year and m):
            continue
        day, title = date(year, month_no(m[1]), int(m[2])), " ".join(c[1:])
        per = period(title)
        if not per:
            continue
        if re.search(r"\b(GDP|Gross Domestic Product)\b", title) and "Q" in per and "County" not in title:
            n = 1 if "Advance" in title else 2 if "Second" in title else 3
            out.append(ev(f"gdp{n}", day, m[3], f"{per}-{n}"))
        elif "Personal Income and Outlays" in title:
            out.append(ev("pio", day, m[3], per))
        elif "International Transactions" in title:
            out.append(ev("ca", day, m[3], per))
    return out


CENSUS_TITLES = (("Advance Monthly Sales for Retail", "retail"), ("Advance Report on Durable Goods", "durables"),
                 ("Full Report - Manufacturers", "factory"), ("New Residential Construction", "starts"), ("New Residential Sales", "newhomes"),
                 ("Construction Spending", "constr"), ("Manufacturing and Trade: Inventories", "businv"), ("Monthly Wholesale Trade", "wholesale"),
                 ("U.S. International Trade in Goods and Services", "trade"), ("Advance Economic Indicators", "advind"))


def census_dates(page: bytes | str) -> list[dict]:
    """census.gov/economic-indicators/calendar-listview*.html: title | January 15, 2027 | 8:30 AM | December 2026."""
    out = []
    for c in cells(page):
        rel = next((r for t, r in CENSUS_TITLES if c and c[0].startswith(t)), None)
        m = re.fullmatch(r"([A-Z][a-z]+) (\d{1,2}), (\d{4})", c[1]) if rel and len(c) > 3 else None
        if m and re.match(r"\d", c[2]) and (per := period(c[3])):
            out.append(ev(rel, date(int(m[3]), month_no(m[1]), int(m[2])), c[2], per))
    return out


def claims_dates(page: bytes | str, today: date, weeks: int = 8) -> list[dict]:
    """Thursdays at 8:30, moved to the day the department lists for weeks with a Thursday holiday."""
    moved = {}
    for m in re.finditer(r"(?:Mon|Tues|Wednes|Fri)day, ([A-Z][a-z]+) (\d{1,2})(?:st|nd|rd|th)?, (\d{4})\|\s*8:30 AM", text(page)):
        d = date(int(m[3]), month_no(m[1]), int(m[2]))
        moved[d - timedelta(days=d.weekday())] = d
    mon, out = today - timedelta(days=today.weekday() + 7), []
    for i in range(weeks):
        m0 = mon + timedelta(days=7 * i)
        out.append(ev("claims", moved.get(m0, m0 + timedelta(days=3)), "8:30", (m0 - timedelta(days=2)).isoformat()))   # the week that ended on Saturday
    return out


HOLIDAYS = {"New Year": "ראש השנה האזרחית", "Martin Luther King": "יום מרטין לותר קינג", "President": "יום הנשיאים", "Memorial": "יום הזיכרון",
            "Juneteenth": "ג'ונטינת'", "Independence Day": "יום העצמאות של ארה\"ב", "Labor": "יום העבודה", "Columbus": "יום קולומבוס",
            "Veterans": "יום הוותיקים", "Thanksgiving": "חג ההודיה", "Christmas": "חג המולד"}


def fed_dates(raw: bytes | str) -> list[dict]:
    """federalreserve.gov/json/calendar.json: meetings, minutes, Beige Book, speeches, G.17, G.19, holidays."""
    s = raw.decode("utf-8-sig") if isinstance(raw, bytes) else raw
    out = []
    for e in json.loads(s, strict=False)["events"]:
        if not re.fullmatch(r"\d{4}-\d\d", e.get("month") or ""):
            continue
        y, mo = map(int, e["month"].split("-"))
        title = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html.unescape(e.get("title") or ""))).strip()
        kind, hm = e.get("type"), e.get("time") or ""
        for d in re.findall(r"\d+", e.get("days") or ""):
            try:
                day = date(y, mo, int(d))
            except ValueError:
                continue
            if title.startswith("Holiday"):
                name = next((h for k, h in HOLIDAYS.items() if k in title), "")
                opened = any(k in title for k in ("Columbus", "Veterans"))
                out.append({"rel": "holiday", "t": utc(day, "0:00"), "per": None, "en": "Bank Holiday: " + title.split("-", 1)[-1].strip(),
                            "he": f"{name or 'חג בנקים'}, " + ("הבנקים סגורים והבורסה פתוחה" if opened else "השווקים סגורים")})
                continue
            if not re.match(r"\d", hm):
                continue
            if kind == "FOMC":
                rel = "presser" if "Press Conference" in title else "minutes" if "Minutes" in title else "fomc" if "Meeting" in title else None
                if rel:
                    out.append(ev(rel, day, hm, day.isoformat() if rel == "fomc" else None))
            elif kind == "Beige":
                out.append(ev("beige", day, hm))
            elif kind == "Stat" and title.startswith("G.17"):
                out.append(ev("ip", day, hm, shift(e["month"])))
            elif kind == "Stat" and title.startswith("G.19"):
                out.append(ev("credit", day, hm, shift(e["month"], 2)))
            elif kind == "Stat" and title.startswith("H.6"):
                out.append(ev("m2", day, hm, shift(e["month"])))
            elif kind == "Stat" and title.startswith("Senior Loan Officer"):
                out.append(ev("sloos", day, hm))
            elif kind in ("Speeches", "Testimony") and " - " in title:
                what, who = (x.strip() for x in title.split(" - ", 1))
                name = re.sub(r"^(Vice Chair for Supervision|Vice Chair(?:man)?|Chair(?:man|woman)?|Governor)\s+", "", who)
                chair = bool(re.match(r"Chair(man|woman)?\b", who))
                word = "עדות בקונגרס" if kind == "Testimony" else "נאום" if what.startswith("Speech") else "שיחה"
                out.append({"rel": "speech", "t": utc(day, hm), "per": None, "en": title, "imp": "high" if chair else "medium" if kind == "Testimony" else "low",
                            "he": f"{word} של {'יו״ר הפד' if chair else 'הפד'}: {name}" if chair else f"{word}: {name}, מועצת הפד"})
    return out


def fomc_dates(page: bytes | str) -> list[dict]:
    """The FOMC calendar page: next year's meetings, before the monthly calendar has them. Decision 14:00, press conference 14:30."""
    t, out = text(page), []
    for m in re.finditer(r"(\d{4}) FOMC Meetings\|(.*?)(?=\d{4} FOMC Meetings|Last Update|$)", t):
        for mm in re.finditer(r"\b((?:" + "|".join(x.title() for x in MONTHS) + r")|[A-Z][a-z]{2}/[A-Z][a-z]{2})\|(\d{1,2})-(\d{1,2})(\*?)\|", m[2]):
            d = date(int(m[1]), month_no(mm[1].split("/")[-1]), int(mm[3]))
            out += [ev("fomc", d, "2:00 p.m.", d.isoformat()), ev("presser", d, "2:30 p.m.")]
            if mm[4]:
                out.append(ev("fomcsep", d, "2:00 p.m."))
    return out


# ---------------------------------------------------------------- published figures: {series: {period: number}}
BLS_SERIES = {"CUSR0000SA0": "cpi", "CUSR0000SA0L1E": "ccpi", "CUUR0000SA0": "cpi_n", "CUUR0000SA0L1E": "ccpi_n",
              "WPSFD4": "ppi", "WPSFD49104": "cppi", "WPUFD4": "ppi_n", "CES0000000001": "emp", "LNS14000000": "unrate", "CES0500000003": "ahe",
              "JTS000000000000000JOL": "jolts", "CIS1010000000000Q": "eci", "PRS85006092": "prod", "PRS85006112": "ulc",
              "EIUIR": "imp", "EIUIQ": "exp"}


def bls_values(raw: bytes | str) -> dict:
    js = json.loads(raw)
    if js.get("status") != "REQUEST_SUCCEEDED":
        raise ValueError("BLS API: " + "; ".join(js.get("message") or [])[:120])
    lv: dict = {}
    for s in js["Results"]["series"]:
        name = BLS_SERIES.get(s["seriesID"])
        for r in s.get("data") or []:
            try:
                v = float(r["value"])
            except ValueError:                             # "-": not published (the 2025 shutdown)
                continue
            p, y = r["period"], r["year"]
            if name and p[0] == "M" and p != "M13":
                lv.setdefault(name, {})[f"{y}-{p[1:]}"] = v
            elif name and p[0] == "Q" and p != "Q05":
                key = f"{y}Q{int(p[1:])}"
                if name in ("prod", "ulc"):
                    codes = {f.get("code") for f in r.get("footnotes") or [] if f}
                    lv.setdefault(name, {})[key + ("-P" if "P" in codes else "-R")] = v
                else:
                    lv.setdefault(name, {})[key] = v
    pct = lambda s, back: {k: round((v / s[shift(k, back)] - 1) * 100, 1) for k, v in s.items() if s.get(shift(k, back))}
    g = lambda n: lv.get(n, {})
    return {"cpi_mm": pct(g("cpi"), 1), "ccpi_mm": pct(g("ccpi"), 1), "cpi_yy": pct(g("cpi_n"), 12), "ccpi_yy": pct(g("ccpi_n"), 12),
            "ppi_mm": pct(g("ppi"), 1), "cppi_mm": pct(g("cppi"), 1), "ppi_yy": pct(g("ppi_n"), 12),
            "nfp": {k: round(v - g("emp")[shift(k)]) for k, v in g("emp").items() if shift(k) in g("emp")},
            "unrate": g("unrate"), "ahe_mm": pct(g("ahe"), 1), "jolts": {k: v / 1000 for k, v in g("jolts").items()},
            "eci": g("eci"), "prod": g("prod"), "ulc": g("ulc"), "imp_mm": pct(g("imp"), 1), "exp_mm": pct(g("exp"), 1)}


def _word_pct(verb: str, num: str) -> float:
    return -float(num) if re.match(r"(decreas|declin|fell)", verb) else float(num)


def pio_values(page: bytes | str, per: str) -> dict:
    """The Personal Income and Outlays release of one month: its table (two months) and the year-over-year sentence."""
    t, out = text(page), {}
    i = t.find("Percent change from preceding month")
    names = {"Current-dollar personal income": "inc_mm", "Current-dollar PCE": "spend_mm", "PCE price index": "pce_mm",
             "PCE price index excluding food and energy": "cpce_mm"}
    this = MONTHS[int(per[5:]) - 1].title()
    head = re.search(r"\|([A-Z][a-z]+)\|" + this + r"\|", t[i:i + 200]) if i >= 0 else None
    if not head:
        raise ValueError("BEA: the release table was not found")
    for en, key in names.items():
        if (m := re.search(r"\|" + re.escape(en) + r"\|([-–]?[\d.]+)\|([-–]?[\d.]+)\|", t[i:])):
            a, b = (float(x.replace("–", "-")) for x in m.groups())
            out[key] = {shift(per): a, per: b}
    flat = re.sub(r"[\s|]+", " ", t).replace(" .", ".")
    v = r"(increased|decreased|declined|fell|rose)"
    if (m := re.search(r"one year ago, the PCE price index for \w+ " + v + r" ([\d.]+) percent\. Excluding food and energy, the PCE price index (?:also )?" + v + r" ([\d.]+) percent", flat)):
        out["pce_yy"], out["cpce_yy"] = {per: _word_pct(m[1], m[2])}, {per: _word_pct(m[3], m[4])}
    return out


def glance_values(page: bytes | str) -> dict:
    """bea.gov/news/glance: GDP (the estimate is in the title) and the current account."""
    t, out = text(page), {}
    num = r"\|([-–+])?\$?([\d.]+)"
    if (m := re.search(r"\|(?:GDP|Gross Domestic Product)\b([^|]*?), (\w+) Quarter[^|]*?(\d{4})\|(Q\d) (\d{4})[^|]*" + num + r"%\|(Q\d) (\d{4})[^|]*" + num + "%", t)):
        n = 1 if "Advance" in m[1] else 2 if "Second" in m[1] else 3
        sg = lambda s, v: float(v) * (-1 if s in ("-", "–") else 1)
        out["gdp"] = {f"{m[5]}{m[4]}-{n}": sg(m[6], m[7]), f"{m[9]}{m[8]}-3": sg(m[10], m[11])}
    if (m := re.search(r"\|U\.S\. International Transactions[^|]*\|(Q\d) (\d{4})" + num + r" B\|(Q\d) (\d{4})" + num + " B", t)):
        sg = lambda s, v: float(v) * (-1 if s in ("-", "–") else 1)
        out["ca"] = {f"{m[2]}{m[1]}": sg(m[3], m[4]), f"{m[6]}{m[5]}": sg(m[7], m[8])}
    if not out:
        raise ValueError("BEA: no figures on the page")
    return out


# program file -> [(category code, data type code, series, multiplier)]; seasonally adjusted, US total
CENSUS_FILES = {
    "MARTS": [("44X72", "MPCSM", "retail", 1), ("44Y72", "MPCSM", "retail_x", 1)],
    "M3ADV": [("MDM", "MPCNO", "dur", 1), ("DXT", "MPCNO", "dur_x", 1)],
    "M3": [("MTM", "MPCNO", "factory", 1)],
    "RESCONST": [("APERMITS", "TOTAL", "permits", 1), ("ASTARTS", "TOTAL", "starts", 1)],
    "RESSALES": [("ASOLD", "TOTAL", "newhomes", 1)],
    "VIP": [("XXXX", "MPCT", "constr", 1)],
    "MTIS": [("TOTBUS", "MPCIM", "businv", 1)],
    "MWTS": [("42", "MPCIM", "whinv", 1)],
    "FTD": [("BOPGS", "BAL", "trade", 0.001)],
    "FTDADV": [("CBG", "BAL", "goods", 0.001)],
    "MWTSADV": [("42", "MPCIM", "whinv_a", 1)],
    "MRTSADV": [("44000", "MPCIM", "retinv_a", 1)],
}


def census_values(raw: bytes | str, program: str, keep: int = 4) -> dict:
    """One program's public time-series file (zip with a csv of sections, then DATA)."""
    if isinstance(raw, bytes):
        z = zipfile.ZipFile(io.BytesIO(raw))
        raw = z.read(next(n for n in z.namelist() if n.endswith("-mf.csv"))).decode("utf-8", "replace")
    sec, code, per = "", {"CATEGORIES": {}, "DATA TYPES": {}}, {}
    want: dict = {}
    col: dict = {}
    out: dict = {s: {} for _, _, s, _ in CENSUS_FILES[program]}
    mult = {s: k for _, _, s, k in CENSUS_FILES[program]}
    for r in csv.reader(io.StringIO(raw)):
        if not r:
            continue
        if len(r) == 1:
            sec = r[0].strip()
            if sec == "DATA":
                want = {(code["CATEGORIES"].get(c), code["DATA TYPES"].get(d)): s for c, d, s, _ in CENSUS_FILES[program]}
            continue
        if r[0] == "per_idx" and sec == "DATA":            # files without sampling errors have no et_idx column
            col = {n: i for i, n in enumerate(r)}
        if not r[0].isdigit():
            continue
        if sec in code:
            code[sec][r[1]] = r[0]
        elif sec == "TIME PERIODS":
            m, y = r[1].split("-")
            per[r[0]] = f"{y}-{month_no(m):02d}"
        elif (sec == "DATA" and len(r) == len(col) and r[col["geo_idx"]] == "1" and r[col["is_adj"]] == "1"
              and ("et_idx" not in col or r[col["et_idx"]] == "0") and (s := want.get((r[1], r[2])))):
            try:
                out[s][per[r[0]]] = round(float(r[col["val"]]) * mult[s], 3)
            except (ValueError, KeyError):
                continue
    if not all(out.values()):
        raise ValueError(f"Census {program}: a series is missing")
    return {s: dict(sorted(v.items())[-keep:]) for s, v in out.items()}


def claims_values(pdf_text: str) -> dict:
    """The weekly claims release: the adjusted rows of the table, dated by the release's own date."""
    t = re.sub(r"\s+", " ", pdf_text)
    y = re.search(r"8:30 A\.M\. \(Eastern\) \w+, ([A-Z][a-z]+) (\d{1,2}), (\d{4})", t)
    if not y:
        raise ValueError("DOL: no release date")
    rel, out = date(int(y[3]), month_no(y[1]), int(y[2])), {}
    for key, row in (("claims", "Initial Claims"), ("cclaims", "Insured Unemployment")):
        m = re.search(r"WEEK ENDING ([A-Z][a-z]+) (\d{1,2}) ([A-Z][a-z]+) (\d{1,2}) Change [^%]{0,60}?" + row + r" \(SA\) ([\d,]+) ([\d,]+) ", t)
        if not m:
            raise ValueError("DOL: the table was not found")
        out[key] = {}
        for mo, d, v in ((m[1], m[2], m[5]), (m[3], m[4], m[6])):
            w = date(rel.year, month_no(mo), int(d))
            w = w if w <= rel else date(rel.year - 1, w.month, w.day)
            if key == "cclaims":
                w += timedelta(days=7)                     # published a week later: filed under the release's own week
            out[key][w.isoformat()] = int(v.replace(",", "")) / 1000
    return out


def pdf_text(raw: bytes) -> str:
    from pypdf import PdfReader
    return "\n".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(raw)).pages[:5])


def g17_values(page: bytes | str) -> dict:
    t = text(page)
    d = re.search(r"Release Date: ([A-Z][a-z]+) \d{1,2}, (\d{4})", t)
    n = r"\|(-?[\d.]+)"
    a, c = re.search(r"\|Total index" + n * 13 + r"\|", t), re.search(r"\|Total industry" + n * 13 + r"\|", t)
    if not (d and a and c):
        raise ValueError("Fed G.17: the table was not found")
    per = shift(f"{d[2]}-{month_no(d[1]):02d}")
    return {"ip": {shift(per): float(a[11]), per: float(a[12])}, "caputil": {shift(per): float(c[11]), per: float(c[12])}}


def g19_values(page: bytes | str) -> dict:
    t = text(page)
    d = re.search(r"Release Date\|?\*?\|?:? ?([A-Z][a-z]+) \d{1,2}, (\d{4})", t)
    m = re.search(r"\|Total outstanding((?:\|[\d,.]+)+)\|", t)
    if not (d and m):
        raise ValueError("Fed G.19: the table was not found")
    v = [float(x.replace(",", "")) for x in m[1].strip("|").split("|")]
    per = shift(f"{d[2]}-{month_no(d[1]):02d}", 2)
    return {"credit": {shift(per): round(v[-2] - v[-3], 1), per: round(v[-1] - v[-2], 1)}}


def fomc_links(rss: bytes | str) -> list[str]:
    s = rss.decode("utf-8", "replace") if isinstance(rss, bytes) else rss
    return re.findall(r"<title>Federal Reserve issues FOMC statement\s*</title>\s*<link><!\[CDATA\[(https://www\.federalreserve\.gov/[^\]]+)\]\]>", s)


def fomc_value(page: bytes | str, link: str) -> dict:
    """'...the federal funds rate ... to 4 to 4-1/4 percent' -> 4.00%–4.25%, filed under the meeting's last day."""
    t = text(page).replace("|", " ")
    f = r"(\d+(?:-\d/\d)?|\d/\d)"
    m = re.search(r"target range for the federal funds rate\b[^.]*?\b(?:to|at) " + f + r" to " + f + r" percent", t)
    d = re.search(r"monetary(\d{4})(\d\d)(\d\d)", link)
    if not (m and d):
        raise ValueError("Fed: no target range in the statement")

    def num(x: str) -> float:
        whole, _, frac = x.rpartition("-") if "/" in x else (x, "", "")
        a, b = map(int, frac.split("/")) if frac else (0, 1)
        return int(whole or 0) + a / b
    return {"ffr": {f"{d[1]}-{d[2]}-{d[3]}": f"{num(m[1]):.2f}%–{num(m[2]):.2f}%"}}


# ---------------------------------------------------------------- Treasury: auctions and the monthly budget
BILLS = ("13-Week", "26-Week", "52-Week")                  # the very short ones are held every week and say little


def _auction(kind: str, term: str) -> dict | None:
    """kind Bill/Note/Bond/TIPS/FRN and a round term ('10-Year') -> titles, series and impact."""
    m = re.fullmatch(r"(\d+)-(Year|Week)", term)
    if not m or (kind == "Bill" and term not in BILLS):
        return None
    n = int(m[1])
    span = f"ל-{n} שבועות" if m[2] == "Week" else "לשנתיים" if n == 2 else f"ל-{n} שנים" if n <= 10 else f"ל-{n} שנה"
    name = {"Bill": 'מכרז מק"מ', "TIPS": 'מכרז אג"ח צמודות מדד (TIPS)', "FRN": 'מכרז אג"ח בריבית משתנה (FRN)'}.get(kind, 'מכרז אג"ח ממשלתיות')
    return {"rel": "auction", "en": f"{term} {kind} Auction", "he": f"{name} {span}", "ser": f"auc:{kind}:{term}",
            "imp": "medium" if kind in ("Note", "Bond") and n >= 10 else "low"}


def _term(x: dict) -> str:
    """A reopened 10-year note is '9-Year 11-Month' and is still the 10-year auction; a bill is named by its own length."""
    return x.get("securityTerm") or "" if x.get("type") == "Bill" else x.get("originalSecurityTerm") or x.get("securityTerm") or ""


def auction_dates(schedule: bytes | str, *lists: bytes | str) -> list[dict]:
    """The tentative schedule (months ahead, no hour) and, over it, the announced auctions with their closing time."""
    out: dict = {}

    def add(kind: str, term: str, day: str, hm: str) -> None:
        a = _auction(kind, term)
        if a and re.fullmatch(r"\d{4}-\d\d-\d\d", day):
            hm = hm or ("11:30 AM" if kind in ("Bill", "FRN") else "1:00 PM")
            out[(a["ser"], day)] = {**a, "t": utc(date.fromisoformat(day), hm), "per": day}
    xml = schedule.decode("utf-8", "replace") if isinstance(schedule, bytes) else schedule
    for b in re.findall(r"(?s)<AuctionCalendarDate>.*?</AuctionCalendarDate>", xml):
        g = lambda k: (re.search(rf"<{k}>\s*(.*?)\s*</{k}>", b) or [0, ""])[1]  # noqa: B023
        kind = "TIPS" if g("TIPS") == "Y" else "FRN" if g("FloatingRate") == "Y" else g("SecurityType").title()
        add(kind, g("SecurityTermWeekYear"), g("AuctionDate"), "")
    for raw in lists:
        for x in json.loads(raw):
            if x.get("cashManagementBill") != "Yes":
                add(x.get("type") or "", _term(x), (x.get("competitiveAuctionCloseDate") or "")[:10], x.get("competitiveAuctionCloseTime") or "")
    return list(out.values())


def auction_values(raw: bytes | str) -> dict:
    out: dict = {}
    for x in json.loads(raw):
        a = _auction(x.get("type") or "", _term(x))
        v = x.get("highRate") or x.get("highYield") or x.get("highDiscountMargin")
        if a and v and x.get("cashManagementBill") != "Yes":
            out.setdefault(a["ser"], {})[x["competitiveAuctionCloseDate"][:10]] = float(v)
    return out


MTS_ID = "015-BFS-2014Q1-13"                               # Monthly Treasury Statement, in the fiscaldata release calendar
MTS_URL = ("https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v1/accounting/mts/mts_table_1?fields=record_date,classification_desc,"
           "current_month_dfct_sur_amt,print_order_nbr&sort=-record_date,print_order_nbr&page[size]=40")


def budget_dates(raw: bytes | str) -> list[dict]:
    """The calendar's hours are UTC."""
    return [{"rel": "budget", "t": f"{x['date']}T{x['time']}:00Z", "per": shift(x["date"][:7])} for x in json.loads(raw) if x.get("datasetId") == MTS_ID]


def mts_values(raw: bytes | str) -> dict:
    """Months under their 'FY 2027' heading; the file counts a deficit as a positive number, we show it as a minus."""
    rows, out, fy = json.loads(raw)["data"], {}, 0
    newest = max(r["record_date"] for r in rows)
    for r in (r for r in rows if r["record_date"] == newest):
        name = r["classification_desc"].strip()
        if (m := re.fullmatch(r"FY (\d{4})", name)):
            fy = int(m[1])
        elif fy and name.lower() in MONTHS and r["current_month_dfct_sur_amt"] not in (None, "null"):
            mo = MONTHS.index(name.lower()) + 1
            out[f"{fy - (mo >= 10)}-{mo:02d}"] = round(-float(r["current_month_dfct_sur_amt"]) / 1e9, 1)
    if not out:
        raise ValueError("Treasury: no months in the budget table")
    return {"budget": dict(sorted(out.items())[-8:])}


# ---------------------------------------------------------------- EIA and FHFA
def _day(s: str) -> date:
    m = re.fullmatch(r"([A-Z][a-z]+) (\d{1,2}), (\d{4})", s)
    return date(int(m[3]), month_no(m[1]), int(m[2]))


def crude_dates(page: bytes | str, today: date, weeks: int = 9) -> list[dict]:
    """Wednesdays at 10:30 for the week that ended on Friday; the page lists the exceptions."""
    t, moved, out = text(page), {}, []
    if "standard release time" not in t:
        raise ValueError("EIA: the schedule page changed")
    d = r"([A-Z][a-z]+ \d{1,2}, \d{4})"
    for m in re.finditer(d + r"\|" + d + r"\|\w+day\|(\d{1,2}:\d\d [ap])\.?m", t):
        moved[_day(m[1])] = (_day(m[2]), m[3])
    fri = today - timedelta(days=(today.weekday() - 4) % 7 + 14)
    for i in range(weeks):
        w = fri + timedelta(days=7 * i)
        day, hm = moved.get(w, (w + timedelta(days=5), "10:30 a"))
        out.append(ev("crude", day, hm, w.isoformat()))
    return out


def natgas_dates(page: bytes | str, today: date, weeks: int = 9) -> list[dict]:
    """Thursdays at 10:30 for the week that ended six days before; the page lists the exceptions by release day."""
    t, moved, out = text(page), {}, []
    if "standard release time" not in t:
        raise ValueError("EIA: the storage schedule page changed")
    for m in re.finditer(r"([A-Z][a-z]+ \d{1,2}, \d{4})(?: -)?\|(?:\(Updated\)\|)?\w+day\|(\d{1,2}:\d\d [ap])\.?m", t):
        d = _day(m[1])                                     # a Monday or Tuesday release is the Thursday before, made up late
        thu = d + timedelta(days=3 - d.weekday() - (7 if d.weekday() < 2 else 0))
        moved[thu] = (d, m[2])
    thu0 = today - timedelta(days=(today.weekday() - 3) % 7 + 14)
    for i in range(weeks):
        thu = thu0 + timedelta(days=7 * i)
        day, hm = moved.get(thu, (thu, "10:30 a"))
        out.append(ev("natgas", day, hm, (thu - timedelta(days=6)).isoformat()))
    return out


def crude_values(page: bytes | str) -> dict:
    """The weekly series page: year-month, then pairs of day and level (thousand barrels). We keep the weekly change in millions."""
    t, lv = text(page), {}
    for m in re.finditer(r"\|(\d{4})-([A-Z][a-z]{2})((?:\|\d\d/\d\d\|[\d,]+)+)", t):
        for d in re.finditer(r"\|(\d\d)/(\d\d)\|([\d,]+)", m[3]):
            lv[f"{m[1]}-{d[1]}-{d[2]}"] = int(d[3].replace(",", ""))
    out = {k: round((v - lv[shift(k)]) / 1000, 3) for k, v in lv.items() if shift(k) in lv}
    if not out:
        raise ValueError("EIA: the crude oil series was not found")
    return {"crude": dict(sorted(out.items())[-8:])}


def crude_overview(raw: bytes | str) -> dict:
    """Table 1 of the weekly report, a PDF: 'Commercial (Excluding SPR)1 423.3 422.5 0.8', million barrels."""
    if isinstance(raw, bytes):
        import pypdf
        raw = pypdf.PdfReader(io.BytesIO(raw)).pages[0].extract_text() or ""
    t = re.sub(r"\s+", " ", raw)
    w = re.search(r"Week Ending (\d{1,2})/(\d{1,2})/(\d{4})", t)
    m = re.search(r"Commercial \(Excluding SPR\)\d?[ .]*(\d[\d,]*\.\d) (\d[\d,]*\.\d) (-?\d+\.\d) ", t)
    if not w or not m:
        raise ValueError("EIA: the overview table changed")
    now, before, diff = (float(x.replace(",", "")) for x in m.groups())
    if abs(now - before - diff) > 0.11:                    # the columns are not the ones we think
        raise ValueError("EIA: the overview columns do not add up")
    return {"crude": {f"{w[3]}-{int(w[1]):02d}-{int(w[2]):02d}": diff}}


def natgas_values(raw: bytes | str) -> dict:
    js = json.loads(raw.decode("utf-8-sig") if isinstance(raw, bytes) else raw)
    s = next(x for x in js["series"] if x["name"] == "total lower 48 states")
    return {"natgas": {js["current_week"]: float(s["calculated"]["net_change"])}}


def hpi_dates(page: bytes | str) -> list[dict]:
    """'2027 HPI Release Dates ... Tuesday, January 26 | Monthly Index | November 2026', always 9:00."""
    t, out = text(page), []
    for y in re.finditer(r"(\d{4}) HPI Release Dates\|(.*?)(?=\d{4} HPI Release Dates|For questions|$)", t):
        for m in re.finditer(r"\w+day, ([A-Z][a-z]+) (\d{1,2})\|[^|]*Index[^|]*\|([A-Z][a-z]+ \d{4})", y[2]):
            out.append(ev("hpi", date(int(y[1]), month_no(m[1]), int(m[2])), "9:00", period(m[3])))
    return out


def hpi_values(raw: bytes | str) -> dict:
    """The national purchase-only monthly index, seasonally adjusted -> monthly change."""
    lv: dict = {}
    for r in csv.DictReader(io.StringIO(raw.decode("utf-8-sig", "replace") if isinstance(raw, bytes) else raw)):
        if r["hpi_type"] == "traditional" and r["hpi_flavor"] == "purchase-only" and r["frequency"] == "monthly" and r["place_id"] == "USA" and r["index_sa"]:
            lv[f"{int(r['yr'])}-{int(r['period']):02d}"] = float(r["index_sa"])
    out = {k: round((v / lv[shift(k)] - 1) * 100, 1) for k, v in lv.items() if shift(k) in lv}
    if not out:
        raise ValueError("FHFA: the monthly index was not found")
    return {"hpi": dict(sorted(out.items())[-8:])}


def h6_values(page: bytes | str) -> dict:
    """Money stock, table 1: 'Nov. 2026 | M1 | M2 | ...', seasonally adjusted, billions -> trillions."""
    t, out = text(page), {}
    for m in re.finditer(r"\|([A-Z][a-z]{2,8})\.? (\d{4})\|[\d,.]+\|([\d,.]+)\|", t[t.find("Money Stock Measures"):]):
        k = f"{m[2]}-{month_no(m[1]):02d}"
        out.setdefault(k, float(m[3].replace(",", "")) / 1000)     # later tables repeat the months with other columns
    if not out:
        raise ValueError("Fed H.6: the table was not found")
    return {"m2": dict(sorted(out.items())[-8:])}


def fmt(v, kind: str) -> str:
    if v is None or v == "":
        return ""
    if kind == "raw":
        return str(v)
    if kind == "pct":
        return f"{v:.1f}%".replace("-0.0%", "0.0%")
    if kind == "k":
        return f"{v:.0f}K"
    if kind == "kk":
        return f"{v / 1000:.2f}M"
    if kind == "ku":                                       # thousands of homes, annual rate
        return f"{v / 1000:.2f}M" if v >= 1000 else f"{v:.0f}K"
    if kind == "m":
        return f"{v:.2f}M"
    if kind == "pct3":
        return f"{v:.3f}%"
    if kind == "t":
        return f"{v:.2f}T"
    if kind == "mb":                                       # weekly change, millions of barrels
        return f"{v:+.1f}M"
    if kind == "bcf":
        return f"{v:+.0f} Bcf"
    return f"{v:.1f}B"


# release -> the group of figures to download for it
def group(rel: str, per: str | None) -> list[str]:
    if rel in BLS_DATES or rel in BLS_LISTED:
        return ["bls"]
    if rel in ("gdp1", "gdp2", "gdp3", "ca"):
        return ["glance"]
    if rel == "pio":
        return [f"pio:{per}"]
    m = {"retail": ["MARTS"], "durables": ["M3ADV"], "factory": ["M3"], "starts": ["RESCONST"], "newhomes": ["RESSALES"], "constr": ["VIP"],
         "businv": ["MTIS"], "wholesale": ["MWTS"], "trade": ["FTD"], "advind": ["FTDADV", "MWTSADV", "MRTSADV"]}
    if rel in m:
        return ["census:" + p for p in m[rel]]
    return {"claims": ["claims"], "ip": ["g17"], "credit": ["g19"], "fomc": ["fomc"], "m2": ["h6"], "budget": ["mts"], "crude": ["crude"],
            "natgas": ["natgas"], "hpi": ["hpi"], "auction": ["auctions"]}.get(rel, [])


def fetch_group(g: str, now: datetime, get=get) -> dict:
    if g == "bls":
        body = {"seriesid": list(BLS_SERIES), "startyear": str(now.year - 2), "endyear": str(now.year)}
        return bls_values(get("https://api.bls.gov/publicAPI/v2/timeseries/data/", json.dumps(body).encode()))
    if g == "glance":
        return glance_values(get("https://www.bea.gov/news/glance"))
    if g.startswith("pio:"):
        per = g[4:]
        mo = MONTHS[int(per[5:]) - 1]
        return pio_values(get(f"https://www.bea.gov/news/{_pio_year(per)}/personal-income-and-outlays-{mo}-{per[:4]}"), per)
    if g.startswith("census:"):
        return census_values(get("https://www.census.gov/econ_getzippedfile/?programCode=" + g[7:]), g[7:])
    if g == "claims":
        return claims_values(pdf_text(get("https://www.dol.gov/ui/data.pdf")))
    if g == "g17":
        return g17_values(get("https://www.federalreserve.gov/releases/g17/current/default.htm"))
    if g == "g19":
        return g19_values(get("https://www.federalreserve.gov/releases/g19/current/default.htm"))
    if g == "fomc":
        link = max(fomc_links(get("https://www.federalreserve.gov/feeds/press_monetary.xml")))
        return fomc_value(get(link), link)
    if g == "h6":
        return h6_values(get("https://www.federalreserve.gov/releases/h6/current/default.htm"))
    if g == "mts":
        return mts_values(get(MTS_URL))
    if g == "crude":
        out, lost = {}, []                                 # the series has the past, but is updated hours late; the overview has this week on time
        for u, read in (("https://www.eia.gov/dnav/pet/hist/LeafHandler.ashx?n=PET&s=WCESTUS1&f=W", crude_values),
                        ("https://ir.eia.gov/wpsr/overview.pdf", crude_overview)):
            try:
                out.update(read(get(u))["crude"])
            except Exception as exc:  # noqa: BLE001
                lost.append(exc)
        if len(lost) == 2:
            raise lost[-1]
        return {"crude": out}
    if g == "natgas":
        return natgas_values(get("https://ir.eia.gov/ngs/wngsr.json"))
    if g == "hpi":
        return hpi_values(get("https://www.fhfa.gov/hpi/download/monthly/hpi_master.csv"))
    if g == "auctions":
        out: dict = {}
        for q in ("Bill&days=40", "Note&days=130", "Bond&days=130", "TIPS&days=250", "FRN&days=70"):
            for k, v in auction_values(get("https://www.treasurydirect.gov/TA_WS/securities/auctioned?format=json&type=" + q)).items():
                out.setdefault(k, {}).update(v)
        return out
    raise KeyError(g)


def _pio_year(per: str) -> int:
    """The address carries the year of publication: December's figures come out in January."""
    return int(per[:4]) + (per[5:] == "12")


def fetch_dates(src: str, now: datetime, get=get) -> list[dict]:
    today = now.astimezone(ET).date()
    if src == "bls":
        return bls_dates(today)
    if src == "bea":
        out = bea_dates(get("https://www.bea.gov/news/schedule/full"))
        if today.month >= 11:
            out += bea_dates(get("https://www.bea.gov/news/schedule/next-year"))
    elif src == "census":
        out = census_dates(get("https://www.census.gov/economic-indicators/calendar-listview.html"))
        if not any(e["t"][:4] == str(today.year) for e in out):     # in December the main page already shows next year
            out += census_dates(get(f"https://www.census.gov/economic-indicators/calendar-listview-{today.year}.html"))
    elif src == "dol":
        out = claims_dates(get("https://oui.doleta.gov/unemploy/claims_arch.asp"), today)
    elif src == "fed":
        out = fed_dates(get("https://www.federalreserve.gov/json/calendar.json"))
        out += fomc_dates(get("https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"))
    elif src == "treasury":
        got, lost = [], []                                 # three sites: one that is down does not take the others with it
        for u in ("https://home.treasury.gov/system/files/221/Tentative-Auction-Schedule.xml",
                  "https://www.treasurydirect.gov/TA_WS/securities/announced?format=json&days=21",
                  "https://www.treasurydirect.gov/TA_WS/securities/upcoming?format=json",
                  "https://api.fiscaldata.treasury.gov/services/calendar/release"):
            try:
                got.append(get(u))
            except OSError as exc:
                got.append(b"[]")
                lost.append(str(exc)[:80])
        if lost:
            print("econ calendar: Treasury, partly missing: " + "; ".join(lost), flush=True)
        out = auction_dates(*got[:3]) + budget_dates(got[3])
    elif src == "eia":
        out = crude_dates(get("https://www.eia.gov/petroleum/supply/weekly/schedule.php"), today)
        out += natgas_dates(get("https://ir.eia.gov/ngs/schedule.html"), today)
    elif src == "fhfa":
        out = hpi_dates(get("https://www.fhfa.gov/data/hpi"))
    else:
        raise KeyError(src)
    if not out:
        raise ValueError(f"{src}: no dates on the page")
    return out


DATE_SOURCES = ("bls", "bea", "census", "dol", "fed", "treasury", "eia", "fhfa")
