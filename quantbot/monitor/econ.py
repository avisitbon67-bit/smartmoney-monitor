"""Economic calendar: this week's US economic events, in Hebrew, free for everyone.

Source: the free weekly calendar feed of Forex Factory (nfs.faireconomy.media), filtered to USD. Each
event has a time, an impact (low / medium / high, or a bank holiday), a forecast and the previous value.
The free feed does not carry the actual figure.

Hebrew: a fixed dictionary for the common releases (CPI, NFP, FOMC ...), built from the core name plus
its prefix (Prelim, Final ...) and suffix (m/m, y/y, q/q). Titles the dictionary does not know are
translated once by AI when ANTHROPIC_API_KEY is set, and remembered; without the key the English title
is shown. The English title is always kept beside the Hebrew one.

The feed is refreshed every hour (the job's interval); if a fetch fails, the last week stays.
"""
from __future__ import annotations

import json
import logging
import os
import re
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .db import MonitorStore

log = logging.getLogger(__name__)

FEED = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
SOURCE = "Forex Factory"
MODEL = "claude-haiku-5-5"
IMPACT = {"low": "low", "medium": "medium", "high": "high", "holiday": "holiday", "non-economic": "low"}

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
    "Crude Oil Inventories": "מלאי הנפט הגולמי",
    "API Weekly Statistical Bulletin": "מלאי הנפט השבועי (API)",
    "CB Leading Index": "מדד המדדים המובילים (Conference Board)",
    "Natural Gas Storage": "מלאי הגז הטבעי",
    "Bank Holiday": "חג בנקים, השווקים סגורים",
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


def ai_translate(titles: list[str], key: str) -> dict[str, str]:
    """One call for all unknown titles: {english: hebrew}. Empty on any failure (the English stays)."""
    prompt = ("תרגם לעברית את שמות האירועים הכלכליים הבאים מלוח האירועים של ארה\"ב. "
              "תרגום קצר ומקצועי, כמו בלוח כלכלי בעברית. השאר בסוגריים ראשי תיבות מוכרים (למשל CPI, ISM). "
              "m/m = שינוי חודשי, y/y = שינוי שנתי, q/q = שינוי רבעוני. שמות של אנשים השאר באנגלית. "
              "החזר JSON בלבד: אובייקט שהמפתח בו הוא השם באנגלית כמו שהוא והערך הוא התרגום. "
              "בתוך הערכים אל תשתמש במירכאות כפולות; לקיצורים כתוב גרשיים ״.\n\n" + "\n".join(titles))
    body = json.dumps({"model": MODEL, "max_tokens": 2000, "messages": [{"role": "user", "content": prompt}]}).encode()
    req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=body, method="POST", headers={
        "x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:  # noqa: S310
            js = json.loads(r.read())
        txt = "".join(b.get("text", "") for b in js.get("content", []) if b.get("type") == "text")
        m = re.search(r"\{.*\}", txt, re.S)
        out = json.loads(m.group(0)) if m else {}
        return {k: str(v)[:120] for k, v in out.items() if k in titles and v} if isinstance(out, dict) else {}
    except urllib.error.HTTPError as exc:
        print(f"econ translation failed: HTTP {exc.code}", flush=True)
    except Exception as exc:  # noqa: BLE001  (never echo the request: it carries the key)
        print(f"econ translation failed: {type(exc).__name__}", flush=True)
    return {}


def _get(url: str, timeout: float = 30.0) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (LordsAlerts calendar)"})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 (fixed https host)
        return r.read().decode("utf-8", "replace")


def _num(s) -> str:
    return str(s or "").strip()


def parse_feed(raw: str) -> list[dict]:
    """USD events only: {id, t (UTC ISO), en, imp, f, p, a}."""
    out = []
    for e in json.loads(raw):
        if str(e.get("country", "")).upper() != "USD":
            continue
        try:
            t = datetime.fromisoformat(str(e["date"])).astimezone(timezone.utc)
        except (KeyError, ValueError):
            continue
        title = str(e.get("title", "")).strip()
        if not title:
            continue
        imp = IMPACT.get(str(e.get("impact", "")).strip().lower(), "low")
        out.append({"id": f"{t:%Y%m%dT%H%M}|{title}", "t": t.strftime("%Y-%m-%dT%H:%M:%SZ"), "en": title, "imp": imp,
                    "f": _num(e.get("forecast")), "p": _num(e.get("previous")), "a": _num(e.get("actual"))})
    rank = {"holiday": 0, "high": 1, "medium": 2, "low": 3}
    out.sort(key=lambda x: (x["t"], rank[x["imp"]], x["en"]))        # same minute: the important first
    return out


def job_econ(store: MonitorStore, cfg=None, fetch=_get, ai=ai_translate, max_ai: int = 40) -> int:
    """Fetch this week's US events, translate, store in kv 'econ'. Returns the number of events."""
    try:
        events = parse_feed(fetch(FEED))
    except Exception as exc:  # noqa: BLE001  (the last week stays)
        print(f"econ calendar: {type(exc).__name__}", flush=True)
        raise
    cache = store.kv_get("econ_he", {}) or {}
    unknown = sorted({e["en"] for e in events if translate(e["en"]) is None and e["en"] not in cache})
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if unknown and key:
        got = ai(unknown[:max_ai], key)
        if got:
            cache.update(got)
            store.kv_set("econ_he", dict(list(cache.items())[-500:]))
    for e in events:
        e["he"] = translate(e["en"]) or cache.get(e["en"]) or ""
    store.kv_set("econ", {"fetched": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "source": SOURCE,
                          "events": events})
    print(f"econ calendar: {len(events)} US events, {sum(1 for e in events if not e['he'])} without Hebrew", flush=True)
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
