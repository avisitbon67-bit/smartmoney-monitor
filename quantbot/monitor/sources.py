"""Where the news may come from: official publications, and what the owner writes himself. Nothing else is read, kept or shown.

  official(url)               is this address on the site of an official body
  purge(store)                deletes every article and post that came from a news site or a Telegram channel, for good
  waiting(store, limit, ...)  what the desks write next: the companies' own 8-K filings and the releases of the official bodies,
                              the ones most people will care about first. All of them are written (the owner's rule, 28.12.2026): only a repeat is left out
"""
from __future__ import annotations

import hashlib
import json
import urllib.parse
from datetime import datetime, time, timedelta, timezone

from .db import MonitorStore

HOSTS = ("sec.gov", "federalreserve.gov", "whitehouse.gov", "ftc.gov", "fda.gov", "justice.gov", "congress.gov", "house.gov", "senate.gov", "treasury.gov",
         "commerce.gov", "bis.gov", "energy.gov", "ferc.gov", "eia.gov", "bea.gov", "bls.gov", "census.gov", "dol.gov")
OWN = ("fact/", "op/")                                    # written from the owner's facts and opinions
DAYS = 5                                                  # how old a filing or a release may be, in Wall Street's working days: nobody files on a holiday
HIGH, KEEP_FOR_HIGH, UNTIL = 10, 4, 21                    # importance + how many will want to read (2-20) of a strong story; the last places of the daily limit wait for such stories until this hour in Israel
RUN, JUDGE = 2, 25                                        # articles in one bot run; subjects sorted in one call


def official(url: str | None) -> bool:
    p = urllib.parse.urlsplit(url or "")
    h = (p.hostname or "").lower()
    return p.scheme == "https" and any(h == x or h.endswith("." + x) for x in HOSTS)


def allowed(key: str, url: str | None) -> bool:
    return key.startswith(OWN) or official(url)


def purge(store: MonitorStore) -> int:
    """Everything that is not ours leaves the bot's database, the text it was written from included. Runs every time; normally finds nothing."""
    from . import writers as WR
    WR.ensure_schema(store)
    tables = {r["name"] for r in store.rows("SELECT name FROM sqlite_master WHERE type='table'")}
    keys = [r["key"] for r in store.rows("SELECT key, url FROM articles") if not allowed(r["key"], r["url"])]
    posts = sum(store.db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("tg_posts", "tg_news") if t in tables)
    if not keys and not tables & {"tg_posts", "tg_news"}:
        return 0
    store.db.executemany("DELETE FROM articles WHERE key=?", [(k,) for k in keys])
    if "article_orig" in tables:
        store.db.executemany("DELETE FROM article_orig WHERE key=?", [(k,) for k in keys])
    for t in ("tg_posts", "tg_news"):
        store.db.execute(f"DROP TABLE IF EXISTS {t}")
    store.db.commit()
    lead = store.kv_get("news_lead", {}) or {}
    if lead.get("key") and lead["key"] in keys:
        store.kv_set("news_lead", {**lead, "key": "", "hour": ""})
    for k in ("writers_redo", "writers_scan", "news_rules", "news_features", "news_restore", "news_restore2"):
        store.kv_set(k, None)
    store.db.commit()
    store.db.execute("VACUUM")                            # the deleted text does not stay in the file
    print(f"sources: deleted {len(keys)} articles and {posts} posts that were not from an official source", flush=True)
    return len(keys) + posts


# ---------------------------------------------------------------- what to write next
def since(now: datetime) -> datetime:
    """The start of the fifth working day back, today included when it is one."""
    from . import community as CM
    d, n = now.astimezone(CM.NY).date(), 0
    while True:
        n += CM.trading_day(d)
        if n == DAYS:
            return datetime.combine(d, time(0), CM.NY).astimezone(timezone.utc)
        d -= timedelta(days=1)


def dated(text: str, day: str) -> str:
    return f"התאריך שבו זה פורסם: {day[8:10]}.{day[5:7]}.{day[:4]}. הכתבה אומרת מתי זה קרה, ולא מציגה את זה כידיעה של היום אם זה לא היום.\n{text}"


def filings(store: MonitorStore, now: datetime) -> list[dict]:
    """The companies' events that already passed the check of the events section (a routine filing is not among them)."""
    from . import events
    events.ensure_schema(store)
    names = {c["symbol"]: c.get("title") or c["symbol"] for c in store.companies()}
    rows = store.rows("SELECT * FROM co_events WHERE status='show' AND filed >= ? ORDER BY filed DESC, accession DESC LIMIT 60",
                      (since(now).date().isoformat(),))
    return [{"key": "sec/" + r["accession"], "title": f"{names.get(r['symbol'], r['symbol'])} ({r['symbol']}): {r['t']}", "text": r["x"] or "", "day": r["filed"], "url": r["url"],
             "src": "דיווח החברה ל-SEC", "sym": r["symbol"], "filing": dict(r)} for r in rows]


def releases(store: MonitorStore, now: datetime, http) -> list[dict]:
    """Releases of the official bodies, read once an hour."""
    from . import morning
    hour, kept = now.strftime("%Y-%m-%dT%H"), store.kv_get("releases2", {}) or {}
    if kept.get("hour") != hour:
        core = {"companies": {c["symbol"]: {"title": c.get("title") or ""} for c in store.companies()}}
        try:
            got = morning.official(core, now, since(now), http)
        except Exception as exc:  # noqa: BLE001
            print(f"sources: releases {type(exc).__name__}", flush=True)
            got = []
        items = [{"key": "web/" + hashlib.sha1(i["url"].encode()).hexdigest()[:16], "title": i["title"], "text": i["text"], "day": i["ts"].date().isoformat(), "url": i["url"], "src": i["src"],
                  "sym": (i.get("syms") or [""])[0], "at": i["ts"].isoformat()} for i in got]
        kept = {"hour": hour, "items": items or kept.get("items") or []}
        store.kv_set("releases2", kept)
    return [i for i in kept["items"] if i["at"] >= since(now).isoformat() and (i["sym"] or i["src"] != "משרד המשפטים")]      # its cases that name no listed company are not market news


def waiting(store: MonitorStore, limit: int, key: str, call, http, client=None, now: datetime | None = None) -> list[dict]:
    from . import facts, writers as WR
    if limit <= 0:
        return []
    now = now or datetime.now(timezone.utc)
    done = {r["key"]: r["tries"] for r in store.rows("SELECT key, tries FROM articles")}
    urls = {r["url"] for r in store.rows("SELECT url FROM articles WHERE url<>''")} | {t["url"] for t in (store.kv_get("radar", {}) or {}).get("write") or []}
    L = [i for i in [*filings(store, now), *releases(store, now, http)] if official(i["url"])
         and (i["key"] not in done and i["url"] not in urls or 0 < done.get(i["key"], 0) < WR.TRIES)]
    marks = {k: v for k, v in (store.kv_get("official_desk", {}) or {}).items() if v["at"] > (now - timedelta(days=7)).isoformat()}
    new = [i for i in L if i["key"] not in marks][:JUDGE]
    if new:                                               # each subject is sorted once
        recent = [r["headline"] for r in store.rows("SELECT headline FROM articles WHERE tries=0 ORDER BY created DESC LIMIT 60")]
        for n, d in WR.sort_desk(new, recent, key, call).items():
            marks[new[n]["key"]] = {**d, "at": now.isoformat()}
        store.kv_set("official_desk", marks)
    score = lambda i: marks[i["key"]]["importance"] + marks[i["key"]]["viral"]  # noqa: E731
    L = sorted((i for i in L if i["key"] in marks and not marks[i["key"]]["duplicate"]), key=score, reverse=True)
    ready = L if limit > KEEP_FOR_HIGH or now.astimezone(WR.IL).hour >= UNTIL else [i for i in L if score(i) >= HIGH]
    out = []
    for i in ready[:min(limit, RUN)]:
        text = i["text"]
        if i.get("filing") and client is not None:
            from .events import filing_text
            try:
                text += "\n\nמתוך הדיווח עצמו:\n" + filing_text(client, i["filing"])[:6500]
            except Exception as exc:  # noqa: BLE001      (the short text of the events section is enough)
                print(f"sources: {i['key']} {type(exc).__name__}", flush=True)
        elif not i.get("filing"):
            text += "\n" + WR.page_text(i["url"], http)
        figures = facts.company_lines(store, i["sym"]) if i.get("sym") else []
        out.append({"key": i["key"], "title": i["title"], "text": ("נתונים מהאפליקציה:\n" + "\n".join(figures) + "\n\n" if figures else "") + dated(text, i["day"]), "url": i["url"], "link": "",
                    "web": 1, "src": i["src"], "country": "", "fact": True, "long": len(text) > 700, "desk": marks[i["key"]]})
    if new or out:
        print(f"sources: {len(new)} new subjects sorted, {len(L)} waiting for an article, {len(out)} written now", flush=True)
    return out
