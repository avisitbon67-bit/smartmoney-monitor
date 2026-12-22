"""Economic calendar: US events of last week, this week and next, in Hebrew, free for everyone.

Dates, times and figures come only from the agencies that publish them (econ_sources.py: BLS, BEA, Census,
the Department of Labor, the Federal Reserve, the Treasury, EIA, FHFA). Each event has a time, our own fixed impact rating, the
previous figure and, once it is out, the actual one. There is no analyst forecast: no official source has
one, so it needs a licensed provider; add_forecasts() is where it would plug in.

The job runs on every bot run but is polite: release dates are re-read every 6 hours, and figures are
downloaded only when an event is missing one: every run in the first 40 minutes after a release, then less
often. A source that fails keeps what it gave before; the others go on.

Hebrew: a fixed dictionary, built from the core name plus its prefix (Prelim, Final ...) and suffix (m/m, y/y).
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from . import econ_sources as S
from .econ_info import info
from .db import MonitorStore

log = logging.getLogger(__name__)

SOURCE = "BLS, BEA, Census, EIA, FHFA, משרד העבודה, משרד האוצר והפד"
IL = ZoneInfo("Asia/Jerusalem")
STATE = "econ_official"          # kv: {"dates": {source: {at, ok, ev}}, "vals": {series: {period: v}}, "tried": {group: iso}}
RANK = {"holiday": 0, "high": 1, "medium": 2, "low": 3}

# core release name -> Hebrew (the prefix and the m/m, y/y suffix are added around it)
HE = {
    "Non-Farm Employment Change": 'משרות חדשות מחוץ לחקלאות (NFP)',
    "Unemployment Rate": "שיעור האבטלה",
    "Average Hourly Earnings": "השכר הממוצע לשעה",
    "Unemployment Claims": "תביעות ראשונות לדמי אבטלה",
    "Continuing Claims": "תביעות נמשכות לדמי אבטלה",
    "ADP Non-Farm Employment Change": "שינוי בתעסוקה במגזר הפרטי (ADP)",
    "ADP Weekly Employment Change": "שינוי שבועי בתעסוקה (ADP)",
    "JOLTS Job Openings": "משרות פנויות (JOLTS)",
    "Challenger Job Cuts": "פיטורים מתוכננים (Challenger)",
    "Employment Cost Index": "מדד עלות העבודה (ECI)",
    "Nonfarm Productivity": "פריון העבודה",
    "Unit Labor Costs": "עלות העבודה ליחידה",
    "CPI": "מדד המחירים לצרכן (CPI)",
    "Core CPI": "מדד המחירים לצרכן, ליבה (Core CPI)",
    "PPI": "מדד המחירים ליצרן (PPI)",
    "Core PPI": "מדד המחירים ליצרן, ליבה (Core PPI)",
    "PCE Price Index": "מדד מחירי הצריכה הפרטית (PCE)",
    "Core PCE Price Index": "מדד מחירי הצריכה הפרטית, ליבה (Core PCE)",
    "Import Prices": "מחירי היבוא",
    "Export Prices": "מחירי היצוא",
    "UoM Consumer Sentiment": "סנטימנט הצרכנים (אוניברסיטת מישיגן)",
    "UoM Inflation Expectations": "ציפיות האינפלציה (אוניברסיטת מישיגן)",
    "CB Consumer Confidence": "אמון הצרכנים (Conference Board)",
    "Federal Funds Rate": "החלטת הריבית של הפד",
    "FOMC Statement": "הודעת הפד (FOMC)",
    "FOMC Press Conference": "מסיבת העיתונאים של הפד",
    "FOMC Meeting Minutes": "פרוטוקול ישיבת הפד (FOMC)",
    "FOMC Economic Projections": "התחזיות הכלכליות של הפד",
    "Beige Book": "הספר הבז' של הפד",
    "GDP": "התוצר (GDP)",
    "GDP Price Index": "מדד מחירי התוצר",
    "Retail Sales": "מכירות קמעונאיות",
    "Core Retail Sales": "מכירות קמעונאיות, בלי רכב",
    "Durable Goods Orders": "הזמנות מוצרים בני קיימא",
    "Core Durable Goods Orders": "הזמנות מוצרים בני קיימא, בלי תחבורה",
    "Factory Orders": "הזמנות מפעלים",
    "Industrial Production": "ייצור תעשייתי",
    "Capacity Utilization Rate": "ניצולת כושר הייצור",
    "Business Inventories": "מלאי עסקים",
    "Wholesale Inventories": "מלאי סיטונאי",
    "Personal Income": "הכנסה אישית",
    "Personal Spending": "הוצאה אישית",
    "Consumer Credit": "אשראי צרכני",
    "Trade Balance": "מאזן הסחר",
    "Goods Trade Balance": "מאזן סחר הסחורות",
    "Current Account": "החשבון השוטף",
    "Federal Budget Balance": "מאזן התקציב הפדרלי",
    "TIC Long-Term Purchases": 'רכישות זרים של ני"ע לטווח ארוך (TIC)',
    "ISM Manufacturing PMI": "מדד מנהלי הרכש בתעשייה (ISM)",
    "ISM Manufacturing Prices": "מדד המחירים בתעשייה (ISM)",
    "ISM Services PMI": "מדד מנהלי הרכש בשירותים (ISM)",
    "ISM Services Prices": "מדד המחירים בשירותים (ISM)",
    "Manufacturing PMI": "מדד מנהלי הרכש בתעשייה (S&P Global)",
    "Services PMI": "מדד מנהלי הרכש בשירותים (S&P Global)",
    "Chicago PMI": "מדד מנהלי הרכש של שיקגו",
    "Empire State Manufacturing Index": "מדד הייצור של ניו יורק (Empire State)",
    "Philly Fed Manufacturing Index": "מדד הייצור של פד פילדלפיה",
    "Richmond Manufacturing Index": "מדד הייצור של פד ריצ'מונד",
    "KC Fed Manufacturing Index": "מדד הייצור של פד קנזס סיטי",
    "Building Permits": "היתרי בנייה",
    "Housing Starts": "התחלות בנייה",
    "Existing Home Sales": "מכירות בתים קיימים",
    "New Home Sales": "מכירות בתים חדשים",
    "Pending Home Sales": "עסקאות בתים ממתינות",
    "Construction Spending": "הוצאות בנייה",
    "NAHB Housing Market Index": "מדד שוק הדיור (NAHB)",
    "HPI": "מדד מחירי הדיור (FHFA)",
    "S&P/CS Composite-20 HPI": "מדד מחירי הדיור קייס-שילר (20 ערים)",
    "Crude Oil Inventories": "מלאי הנפט הגולמי, שינוי שבועי",
    "M2 Money Supply": "היצע הכסף (M2)",
    "FHFA House Price Index": "מדד מחירי הבתים (FHFA)",
    "API Weekly Statistical Bulletin": "מלאי הנפט השבועי (API)",
    "CB Leading Index": "מדד המדדים המובילים (Conference Board)",
    "Natural Gas Storage": "מלאי הגז הטבעי, שינוי שבועי",
    "Bank Holiday": "חג בנקים, השווקים סגורים",
    "Retail Inventories": "מלאי קמעונאי",
    "GDP Advance Estimate": "התוצר (GDP), אומדן ראשון, קצב שנתי",
    "GDP Second Estimate": "התוצר (GDP), אומדן שני, קצב שנתי",
    "GDP Third Estimate": "התוצר (GDP), אומדן שלישי, קצב שנתי",
    "Nonfarm Productivity, annual rate": "פריון העבודה, קצב שנתי",
    "Unit Labor Costs, annual rate": "עלות העבודה ליחידה, קצב שנתי",
    "Senior Loan Officer Survey": "סקר האשראי של הפד בבנקים (SLOOS)",
}
PREFIX = {"Prelim": "ראשוני", "Advance": "אומדן מוקדם", "Final": "סופי", "Revised": "מעודכן", "Flash": "ראשוני"}
SUFFIX = {"m/m": "שינוי חודשי", "y/y": "שינוי שנתי", "q/q": "שינוי רבעוני", "3m/3m": "3 חודשים"}
SPEAKS = (  # "<who> <name> Speaks"
    (r"Fed Chair (.+) Speaks", "יו\"ר הפד {} נואם"),
    (r"FOMC Member (.+) Speaks", "חבר ועדת הריבית {} נואם"),
    (r"Fed Vice Chair(?: for Supervision)? (.+) Speaks", "סגן יו\"ר הפד {} נואם"),
    (r"Treasury Secretary (.+) Speaks", "שר האוצר {} נואם"),
    (r"President (.+) Speaks", "הנשיא {} נואם"),
)


def translate(title: str) -> str | None:
    """Hebrew for a known title, or None."""
    t = title.strip()
    if t in HE:
        return HE[t]
    for pat, he in SPEAKS:
        if (m := re.fullmatch(pat, t)):
            return he.format(m.group(1))
    if (m := re.fullmatch(r"(\d+)-y (Bond|Note|Bill) Auction", t)):
        kind = {"Bond": 'אג"ח', "Note": 'אג"ח', "Bill": 'מק"מ'}[m.group(2)]
        return f'מכרז {kind} ל-{m.group(1)} שנים'
    suffix = ""
    if (m := re.fullmatch(r"(.+?) (m/m|y/y|q/q|3m/3m)", t)):
        t, suffix = m.group(1), SUFFIX[m.group(2)]
    prefix = ""
    first, _, rest = t.partition(" ")
    if first in PREFIX and rest:
        t, prefix = rest, PREFIX[first]
    core = HE.get(t)
    if not core:
        return None
    return core + "".join(f", {x}" for x in (prefix, suffix) if x)


def _z(iso: str) -> datetime:
    return datetime.fromisoformat(iso.replace("Z", "+00:00"))


def window(now: datetime) -> tuple[datetime, datetime]:
    """Last week, this one and the next, Sunday to Saturday in Israel."""
    d = now.astimezone(IL)
    sun = (d - timedelta(days=(d.weekday() + 1) % 7)).replace(hour=0, minute=0, second=0, microsecond=0)
    return sun - timedelta(days=7), sun + timedelta(days=14)                            # wall-clock days: right across a clock change


def refresh_dates(state: dict, now: datetime, fetch) -> int:
    """Re-read each source's release dates when they are 6 hours old (a failed one after 30 minutes). Returns how many work."""
    box = state.setdefault("dates", {})
    for src in S.DATE_SOURCES:
        old = box.get(src) or {}
        if old.get("at") and now - _z(old["at"]) < timedelta(minutes=360 if old.get("ok") else 30 if old.get("ev") else 8):
            continue
        rec = {"at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "ok": True}
        lo, hi = now - timedelta(days=16), now + timedelta(days=60)
        try:
            new = [e for e in S.fetch_dates(src, now, fetch) if lo < _z(e["t"]) < hi]
            seen = {(e["rel"], e["t"], e.get("en")) for e in new}
            # a page may list only what is still ahead: keep what we already knew about the past days
            new += [e for e in old.get("ev") or [] if lo < _z(e["t"]) <= now and (e["rel"], e["t"], e.get("en")) not in seen]
            rec["ev"] = new
        except Exception as exc:  # noqa: BLE001  (the dates we have stay)
            print(f"econ calendar: dates from {src} failed: {type(exc).__name__}: {str(exc)[:120]}", flush=True)
            rec.update(ok=False, ev=old.get("ev") or [])
        box[src] = rec
    return sum(1 for r in box.values() if r.get("ev"))


def build(state: dict, now: datetime, span: tuple[datetime, datetime] | None = None) -> tuple[list[dict], dict]:
    """The events of the window with the figures we have, and the figure groups still missing: {group: release time or None}."""
    lo, hi = span or window(now)
    vals, out, need, done = state.get("vals") or {}, [], {}, set()
    for src in S.DATE_SOURCES:
        for e in (state.get("dates", {}).get(src) or {}).get("ev") or []:
            t = _z(e["t"])
            if not lo <= t < hi or (e["rel"], e["t"], e.get("en")) in done:
                continue
            done.add((e["rel"], e["t"], e.get("en")))
            stamp = f"{t:%Y%m%dT%H%M}"
            if e["rel"] in ("holiday", "speech"):
                out.append({"id": f"{stamp}|{e['en']}", "t": e["t"], "en": e["en"], "he": e["he"],
                            "imp": "holiday" if e["rel"] == "holiday" else e["imp"], "f": "", "p": "", "a": "",
                            "src": S.FED, "url": "https://www.federalreserve.gov/newsevents/calendar.htm"})
                continue
            if e["rel"] == "auction":
                src_name, url, measures = S.TREASURY, S.AUCTION_URL, [(e["en"], e["imp"], e["ser"], "pct3")]
            else:
                src_name, url, measures = S.RELEASES[e["rel"]]
            for title, imp, series, kind in measures:
                have, per = vals.get(series) or {}, e.get("per")
                a = p = ""
                if series and per:
                    prev = S.before(series, per, have)
                    p = S.fmt(have.get(prev), kind)
                    if now >= t:                                    # never before the release time, whatever the file holds
                        a = S.fmt(have.get(per), kind)
                        if not a:
                            need.update({g: t for g in S.group(e["rel"], per)})
                    if not p and prev:
                        for g in S.group(e["rel"], prev):
                            need.setdefault(g, None)
                    elif not p:
                        for g in S.group(e["rel"], per):
                            need.setdefault(g, None)
                x = {"id": f"{stamp}|{title}", "t": e["t"], "en": title, "he": e.get("he") or translate(title) or "", "imp": imp, "f": "", "p": p, "a": a,
                     "src": src_name, "url": url}
                if per and e["rel"] != "auction":
                    x["per"] = per.split("-")[0] if "Q" in per else per
                if series and now >= t and not a and now - t < timedelta(hours=12):
                    x["wait"] = 1                                   # out by the clock, the figure has not reached us yet
                out.append(x)
    out.sort(key=lambda x: (x["t"], RANK[x["imp"]]))                # same minute: the important first, then the release's own order
    return out, need


def _pause(released: datetime | None, now: datetime) -> timedelta:
    """How long to wait before asking for the same figures again."""
    if released is None:
        return timedelta(hours=6)
    age = now - released
    return timedelta(minutes=4 if age < timedelta(minutes=40) else 20 if age < timedelta(hours=4) else 180)


def refresh_values(state: dict, need: dict, now: datetime, fetch) -> int:
    """Download the missing figures, politely. Returns the number of groups that answered."""
    tried, vals, n = state.setdefault("tried", {}), state.setdefault("vals", {}), 0
    for g, released in need.items():
        last = tried.get(g)
        if last and not (released and _z(last) < released) and now - _z(last) < _pause(released, now):
            continue
        tried[g] = now.strftime("%Y-%m-%dT%H:%M:%SZ")
        try:
            for series, pts in S.fetch_group(g, now, fetch).items():
                have = {**(vals.get(series) or {}), **pts}
                vals[series] = dict(sorted(have.items())[-8:])
            n += 1
        except Exception as exc:  # noqa: BLE001  (tried again later; the event stays without the figure)
            print(f"econ calendar: figures from {g} failed: {type(exc).__name__}: {str(exc)[:120]}", flush=True)
    state["tried"] = {g: t for g, t in tried.items() if now - _z(t) < timedelta(days=3)}
    return n


def add_forecasts(events: list[dict], provider=None) -> None:
    """The place for a licensed forecast provider: provider(events) -> {event id: "0.3%"}. None today, so 'f' stays empty."""
    if provider:
        got = provider(events) or {}
        for e in events:
            e["f"] = str(got.get(e["id"]) or "")


def job_econ(store: MonitorStore, cfg=None, fetch=S.get, now: datetime | None = None, forecasts=None) -> int:
    """Bring the calendar up to date and store it in kv 'econ'. Returns the number of events."""
    now = now or datetime.now(timezone.utc)
    state = store.kv_get(STATE, {}) or {}
    working = refresh_dates(state, now, fetch)
    if working < 2:                                                 # only the built-in BLS table: keep the last calendar
        store.kv_set(STATE, state)
        raise RuntimeError("no official source answered; the last calendar stays")
    events, need = build(state, now)
    got = refresh_values(state, need, now, fetch) if need else 0
    if got:
        events, need = build(state, now)
    add_forecasts(events, forecasts)
    store.kv_set(STATE, state)
    about = {e["en"]: list(i) for e in events if (i := info(e["en"]))}
    store.kv_set("econ", {"info": about, "fetched": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "source": SOURCE, "events": events})
    print(f"econ calendar: {len(events)} US events, {sum(1 for e in events if e['a'])} with the actual figure, "
          f"{len(need)} groups still missing" + (f" ({', '.join(sorted(need))})" if need else ""), flush=True)
    return len(events)


def econ_block(store: MonitorStore) -> dict:
    return store.kv_get("econ", {}) or {}


def due_alerts(store: MonitorStore, now: datetime | None = None, lead_min: int = 35) -> list[tuple]:
    """High-impact events starting within the next lead_min minutes that were not announced yet.
    [(title, body, "")] for the push; each event is announced once."""
    now = now or datetime.now(timezone.utc)
    ev = (econ_block(store).get("events") or [])
    sent = set(store.kv_get("econ_pushed", []) or [])
    out, new = [], []
    for e in ev:
        if e.get("imp") != "high" or e["id"] in sent:
            continue
        t = datetime.fromisoformat(e["t"].replace("Z", "+00:00"))
        if now < t <= now + timedelta(minutes=lead_min):
            mins = max(1, round((t - now).total_seconds() / 60))
            il = t.astimezone(ZoneInfo("Asia/Jerusalem"))
            out.append(("", f"בעוד {mins} דק׳ ({il:%H:%M}): {e.get('he') or e['en']}", ""))
            new.append(e["id"])
    if new:
        store.kv_set("econ_pushed", (list(sent) + new)[-300:])
    return out
