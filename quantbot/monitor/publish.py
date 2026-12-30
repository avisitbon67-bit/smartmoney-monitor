"""Members mode: the bot uploads the panel data to a PRIVATE Supabase storage bucket, one folder per
plan, and the public site carries only the app shell. Who may read which folder is enforced by the
database (supabase/migrations/*_subscriptions.sql), not by the page.

  free/base.json            market strip, company list           everyone
  free/widget.json          the phone widgets                    everyone
  news/news.json            news (section to be filled later)    99 ILS and up
  news/morning.json         the morning brief (owner/morning.json until the owner switches it on)   99 ILS and up
  insiders/insiders.json    Form 4 trades, summary, insider alerts 199 ILS and up
  free/px/*.json            the stock page chart              everyone
  pro/core.json, pro/inst.json, pro/reports.json, pro/wide/*.json   399 ILS
"""
from __future__ import annotations

import hashlib
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from time import sleep
import logging
import os
from dataclasses import dataclass
from datetime import datetime, timezone

log = logging.getLogger(__name__)
BUCKET = "data"
BASE_KEYS = ("generated_at", "today", "demo", "ui_version", "sectors", "companies", "market", "jobs", "settings", "next_run", "indices", "optflow", "econ", "ai_lite", "fg", "morning_live", "brief_hours", "held")
INSIDER_ALERTS = ("insider_buy", "insider_sell", "insider_cluster")


@dataclass
class SupabaseCfg:
    url: str
    anon_key: str
    service_key: str

    @property
    def enabled(self) -> bool:
        return bool(self.url and self.anon_key and self.service_key)

    def public(self) -> dict:
        """What the page may know (the anon key is public by design; RLS does the protecting)."""
        from .push import vapid_public                   # the public half of the push key pair
        return {"url": self.url, "anon": self.anon_key, "push": vapid_public(self.service_key)}


def supabase_from_env() -> SupabaseCfg:
    return SupabaseCfg(os.environ.get("SUPABASE_URL", "").rstrip("/"), os.environ.get("SUPABASE_ANON_KEY", ""),
                       os.environ.get("SUPABASE_SERVICE_ROLE_KEY", ""))


WIDGET_SYMS = ("^GSPC", "^NDX", "ES=F", "NQ=F", "ILS=X")


def _ms(iso: str | None) -> int | None:
    """ISO time (UTC when it has no zone) -> milliseconds since 1970, which Java and Swift read the same way."""
    try:
        t = datetime.fromisoformat((iso or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return int((t if t.tzinfo else t.replace(tzinfo=timezone.utc)).timestamp() * 1000)


def widget_file(core: dict, heads: list[dict]) -> dict:
    """What the phone's home-screen widgets show, in one small file (they download it every 15-30 minutes).

    px: last price and day change of every tracked company, the 15-minute delayed quote when there is one (the same price
    the free stock page shows). The member's holdings never leave the phone: the widget multiplies them there."""
    idx = {}
    for rows in (core.get("indices") or {}).values():
        for r in rows or []:
            if r.get("s") in WIDGET_SYMS and r["s"] not in idx:
                idx[r["s"]] = {"v": r.get("v"), "pc": r.get("pc"), "sp": (r.get("sp") or [])[-40:]}
    quotes, px = core.get("quotes") or {}, {}
    for s, t in (core.get("tech") or {}).items():
        q = quotes.get(s) or {}
        p, c = (q["p"], q.get("c")) if q.get("p") else (t.get("close"), t.get("ret_1d"))
        if p:
            px[s] = [round(p, 4), None if c is None else round(c, 5)]
    now = datetime.now(timezone.utc).timestamp() * 1000
    econ = [{"t": _ms(e.get("t")), "he": e.get("he") or e.get("en") or "", "imp": e["imp"]}
            for e in (core.get("econ") or {}).get("events") or [] if e.get("imp") in ("high", "medium")]
    econ = [e for e in econ if e["t"] and e["t"] > now][:12]
    at = next((j["finished"] for j in core.get("jobs") or [] if j.get("job") == "indices" and j.get("finished")), None)
    return {"v": 1, "at": _ms(at or core.get("generated_at")), "idx": idx, "px": px, "econ": econ,
            "heads": [{"h": n["h"], "t": _ms(n.get("ts"))} for n in heads if n.get("h")]}


def taste(news: list[dict]) -> list[dict]:
    """What free accounts see of the news: five headlines with their time, and of the newest article its graphic and opening sentence."""
    out = [{"id": n.get("id"), "h": n.get("h"), "ts": n.get("ts")} for n in news[:5]]
    if out and (a := news[0].get("art")):
        out[0].update({"s": a.get("lead"), "k": a.get("k")}, **({"g": a["g"]} if a.get("g") else {"img": {"u": a["img"]["u"]}} if a.get("img") else {}))
    return out


def tier_files(parts: dict[str, dict], next_run: dict | None = None) -> dict[str, dict]:
    core = dict(parts["core"])
    if next_run is not None:
        core["next_run"] = next_run
    base = {k: core.get(k) for k in BASE_KEYS}
    market_syms = {"SPY", "^VIX", "QQQ"} | {s.get("etf") for s in (core.get("market") or {}).get("sectors", [])}
    base["quotes"] = {k: v for k, v in (core.get("quotes") or {}).items() if k in market_syms}
    # the overview's smart-money bars are free: insider buys and sells summed over all tracked companies
    isum = core.get("insider_summary") or {}
    base["smart"] = {"buy": sum((v or {}).get("buy") or 0 for v in isum.values()),
                     "sell": sum((v or {}).get("sell") or 0 for v in isum.values())}
    # "התיק שלי" is free: last close and day change of every listed company (no scores, no indicators)
    base["px1"] = {s: {k: t.get(k) for k in ("close", "ret_1d", "date")} for s, t in (core.get("tech") or {}).items()}
    base["heads"] = taste((parts.get("news") or {}).get("news") or [])
    scores = core.get("scores") or {}
    files = {
        "free/base.json": base,
        "free/widget.json": widget_file(core, base["heads"][:2]),   # the home-screen widgets of the phone apps
        "news/news.json": {**(parts.get("news") or {"news": []}), "generated_at": core.get("generated_at")},
        "insiders/insiders.json": {
            **parts["insiders"],
            "insider_summary": core.get("insider_summary") or {},
            "insider_scores": {s: v.get("insider") for s, v in scores.items()},
            "alerts": [a for a in core.get("alerts") or [] if a["type"] in INSIDER_ALERTS],
        },
        "pro/core.json": core,
        "pro/inst.json": parts["inst"],
        "pro/reports.json": parts["reports"],
    }
    if "events" in parts:                                # company events from SEC filings: the news plan and up
        files["news/events.json"] = parts["events"]
    if "videos" in parts:                                # videos go with the news plan and up
        files["news/videos.json"] = parts["videos"]
    if "analyses" in parts:                              # the owner's analyses: 99 and up
        files["news/analyses.json"] = parts["analyses"]
    if "course" in parts:                                # the course: the listing for all, the player links only for the owner
        c = parts["course"]
        files["free/course.json"] = {**c, "lessons": [{k: v for k, v in l.items() if k != "v"} for l in c.get("lessons") or []]}
        files["owner/course.json"] = c                   # folder "owner": readable only by the owner account (RLS)
    if "search" in parts:                                # every listed symbol, for the search box
        files["free/search.json"] = parts["search"]
    if "wpx" in parts:                                   # price and day change of every listed stock (free portfolio)
        files["free/wpx.json"] = parts["wpx"]
    for name, obj in parts.items():
        if name.startswith("px/"):                       # the stock page chart is free (prices are public)
            files[f"free/{name}.json"] = obj
        elif name.startswith("wide/"):
            files[f"pro/{name}.json"] = obj
    return files


def upload(cfg: SupabaseCfg, files: dict[str, dict], session=None, seen: dict | None = None, workers: int = 8) -> int:
    """Upsert the files into the private bucket with the service-role key (server side only). Returns how many were sent.

    The price files (px/..., one per company, ~500) are sent ``workers`` at a time, and only when their content changed
    since the last run: ``seen`` is {path: digest}, updated here as files arrive. Everything else is always sent, first."""
    headers = {"Authorization": f"Bearer {cfg.service_key}", "apikey": cfg.service_key,
               "Content-Type": "application/json", "x-upsert": "true", "cache-control": "max-age=60"}
    local = threading.local()

    def client():
        if session is not None:
            return session
        if not hasattr(local, "s"):
            import requests  # lazy

            local.s = requests.Session()                     # one connection per thread
        return local.s

    def send(path: str, body: bytes) -> None:
        for attempt in range(4):   # Supabase answers 5xx (or 429) now and then for a moment: wait and try again
            try:
                r = client().post(f"{cfg.url}/storage/v1/object/{BUCKET}/{path}", data=body, headers=headers, timeout=60)
            except Exception as exc:  # noqa: BLE001  (connection reset, timeout)
                if attempt == 3:
                    raise RuntimeError(f"upload {path}: {type(exc).__name__}") from None
                sleep(5 * (attempt + 1))
                continue
            if (r.status_code < 500 and r.status_code != 429) or attempt == 3:
                break
            sleep(5 * (attempt + 1))
        if r.status_code >= 300:
            raise RuntimeError(f"upload {path}: HTTP {r.status_code} {r.text[:200]}")

    n, many = 0, []
    for path, obj in files.items():
        body = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if "px/" not in path and "deep/" not in path:
            send(path, body)
            n += 1
            continue
        digest = hashlib.sha1(body).hexdigest()
        if seen is None or seen.get(path) != digest:
            many.append((path, body, digest))
    if many:
        def one(x):
            send(x[0], x[1])
            if seen is not None:
                seen[x[0]] = x[2]
        with ThreadPoolExecutor(max_workers=workers) as pool:
            n += len(list(pool.map(one, many)))
    return n
