"""Members mode: the bot uploads the panel data to a PRIVATE Supabase storage bucket, one folder per
plan, and the public site carries only the app shell. Who may read which folder is enforced by the
database (supabase/migrations/*_subscriptions.sql), not by the page.

  free/base.json            market strip, company list           everyone
  news/news.json            news (section to be filled later)    99 ILS and up
  insiders/insiders.json    Form 4 trades, summary, insider alerts 199 ILS and up
  free/px/*.json            the stock page chart              everyone
  pro/core.json, pro/inst.json, pro/reports.json, pro/wide/*.json   399 ILS
"""
from __future__ import annotations

import json
from time import sleep
import logging
import os
from dataclasses import dataclass

log = logging.getLogger(__name__)
BUCKET = "data"
BASE_KEYS = ("generated_at", "today", "demo", "ui_version", "sectors", "companies", "market", "jobs", "settings", "next_run", "indices", "optflow", "econ", "ai_lite")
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
    # a taste of the news for free accounts: the two latest headlines and their time (no body, no figures)
    base["heads"] = [{"h": n.get("h"), "ts": n.get("ts")} for n in ((parts.get("news") or {}).get("news") or [])[:2]]
    scores = core.get("scores") or {}
    files = {
        "free/base.json": base,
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


def upload(cfg: SupabaseCfg, files: dict[str, dict], session=None) -> int:
    """Upsert every file into the private bucket with the service-role key (server side only)."""
    if session is None:
        import requests  # lazy

        session = requests.Session()
    headers = {"Authorization": f"Bearer {cfg.service_key}", "apikey": cfg.service_key,
               "Content-Type": "application/json", "x-upsert": "true", "cache-control": "max-age=60"}
    n = 0
    for path, obj in files.items():
        body = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        for attempt in range(4):   # Supabase answers 5xx now and then for a moment: wait and try again
            try:
                r = session.post(f"{cfg.url}/storage/v1/object/{BUCKET}/{path}", data=body, headers=headers, timeout=60)
            except Exception as exc:  # noqa: BLE001  (connection reset, timeout)
                if attempt == 3:
                    raise RuntimeError(f"upload {path}: {type(exc).__name__}") from None
                sleep(5 * (attempt + 1))
                continue
            if r.status_code < 500 or attempt == 3:
                break
            sleep(5 * (attempt + 1))
        if r.status_code >= 300:
            raise RuntimeError(f"upload {path}: HTTP {r.status_code} {r.text[:200]}")
        n += 1
    return n
