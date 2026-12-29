"""The news section: the desks' articles, written from official publications (sources.py) and from the owner's own facts and opinions (facts.py)."""
from __future__ import annotations

from .db import MonitorStore


def job_news(store: MonitorStore) -> int:
    from .sources import purge
    if store.kv_get("facts_again") != 2:              # 28.12.2026: the headline check turned down "Trump announced..." as if it were a claim of ours. One more try
        from .writers import ensure_schema
        ensure_schema(store)
        store.db.execute("UPDATE articles SET tries=1 WHERE key LIKE 'fact/%' AND tries>1 AND day>='2026-12-27'")
        store.db.commit()
        store.kv_set("facts_again", 2)
    return purge(store)


def build_news_part(store: MonitorStore) -> dict:
    from .admin import pictures
    from .writers import articles_for_news, hot, lead
    arts = articles_for_news(store)
    out = [{"id": a["key"], "ts": a["created"][:19], "h": a["art"]["h"], "s": a["art"]["lead"], "f": [], "url": a["url"], "link": a["url"],
            "tk": a["art"].get("tk") or list(dict.fromkeys(s["t"] for s in a["art"]["st"] if s["t"])), "ai": True, "src": a["src"], "art": a["art"]} for a in arts]
    out.sort(key=lambda x: x["ts"] or "", reverse=True)
    reads, was = store.kv_get("reads", {}) or {}, store.kv_get("news_lead", {}) or {}
    top = lead(out[:150], arts, reads, was)           # the story at the top of the app, another one every hour
    if top != was:
        store.kv_set("news_lead", top)
        print(f"news: at the top now: {top['key'] or 'none new enough'}", flush=True)
    return {"news": out[:150], "hot": hot(arts, reads), "lead": top["key"], **({"desks": d} if (d := pictures(store)) else {})}
