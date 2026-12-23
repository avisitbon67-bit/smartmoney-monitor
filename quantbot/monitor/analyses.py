"""The owner's analyses in members mode: private in Supabase (supabase/migrations/*_analyses.sql), never on the public site.

The editor in the app writes there as the owner. The bot reads the list for the members' file and the notifications,
and once moves over what an older version kept in the repository (content/analyses)."""
from __future__ import annotations

import logging

from .publish import BUCKET, SupabaseCfg

log = logging.getLogger(__name__)
COLS = "id,ts,sym,title,type,body,pts,img"


class NotReady(Exception):
    """The table is not there yet (the migration was not run)."""


def _http(session=None):
    if session is not None:
        return session
    import requests  # lazy

    return requests


def _headers(cfg: SupabaseCfg, **more) -> dict:
    return {"Authorization": f"Bearer {cfg.service_key}", "apikey": cfg.service_key, **more}


def _item(r: dict) -> dict:
    """A row in the shape the app reads."""
    return {"id": r["id"], "ts": str(r["ts"]).replace("+00:00", "Z"), "sym": r.get("sym") or "", "title": r.get("title") or "",
            "type": r.get("type") or "stock", "text": r.get("body") or "", "pts": r.get("pts") or [], "img": r["img"]}


def fetch(cfg: SupabaseCfg, session=None) -> list[dict]:
    r = _http(session).get(f"{cfg.url}/rest/v1/analyses?select={COLS}&order=ts.desc&limit=1000", headers=_headers(cfg), timeout=30)
    if r.status_code == 404:
        raise NotReady
    if r.status_code >= 300:
        raise RuntimeError(f"analyses: HTTP {r.status_code}")
    return [_item(x) for x in r.json()]


def move(cfg: SupabaseCfg, store, repo: list[dict], folder, session=None) -> int:
    """Copy analyses that are still in the repository to the private storage, each one once (so a deleted one stays deleted)."""
    done = list(store.kv_get("analyses_moved", []) or [])
    n = 0
    for a in repo:
        f = folder / str(a.get("img", "")).split("/")[-1]
        if a["id"] in done or not f.is_file():
            continue
        path = f"news/a/{f.name}"
        r = _http(session).post(f"{cfg.url}/storage/v1/object/{BUCKET}/{path}", data=f.read_bytes(), timeout=60,
                                headers=_headers(cfg, **{"Content-Type": "image/jpeg", "x-upsert": "true", "cache-control": "max-age=31536000"}))
        if r.status_code >= 300:
            raise RuntimeError(f"analysis image: HTTP {r.status_code}")
        row = {"id": a["id"], "ts": a.get("ts"), "sym": a.get("sym") or "", "title": a.get("title") or "", "type": a.get("type") or "stock",
               "body": a.get("text") or "", "pts": a.get("pts") or [], "img": path}
        r = _http(session).post(f"{cfg.url}/rest/v1/analyses?on_conflict=id", json=row, timeout=30,
                                headers=_headers(cfg, Prefer="resolution=merge-duplicates,return=minimal"))
        if r.status_code >= 300:
            raise RuntimeError(f"analysis row: HTTP {r.status_code}")
        done.append(a["id"])
        store.kv_set("analyses_moved", done)
        n += 1
    return n


def members_list(cfg: SupabaseCfg, store, repo: list[dict], folder, session=None) -> tuple[list[dict], bool]:
    """(the list, is it private). Before the migration: the repository's list. When Supabase does not answer: the last list."""
    try:
        fetch(cfg, session)                                 # is the table there?
        n = move(cfg, store, repo, folder, session)
        items = fetch(cfg, session)
        store.kv_set("analyses_list", items)
        if n:
            log.info("analyses: %s moved to the private storage", n)
        return items, True
    except NotReady:
        log.warning("analyses: the table is missing (run supabase/migrations/20261224100000_analyses.sql); still using the repository")
        return repo, False
    except Exception as exc:  # noqa: BLE001
        log.warning("analyses: %s", exc if isinstance(exc, RuntimeError) else type(exc).__name__)
        last = store.kv_get("analyses_list", None)
        return (last, True) if last is not None else (repo, False)
