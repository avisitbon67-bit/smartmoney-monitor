"""The digital course: the owner's lessons in the Vimeo folder "קורס האפליקציה".

Every run (when VIMEO_TOKEN is set):
- locks new videos in the folder: hidden from vimeo.com, playable only when embedded in the app;
- names videos still called by their phone file number ("1000507413") "שיעור N", numbering up from
  the last lesson in the order of those file numbers;
- keeps the list in the bot's database.

The public part carries only lesson numbers, titles, lengths and whether each is ready. The Vimeo IDs
stay in the bot's database: they go out only to buyers, once purchases are switched on. Nothing here
logs IDs or links, since Actions logs are public.
"""
from __future__ import annotations

import json
import logging
import os
import re
import urllib.request

from .db import MonitorStore

log = logging.getLogger(__name__)

API = "https://api.vimeo.com"
FOLDER = "קורס האפליקציה"
DOMAINS = ("avisitbon67-bit.github.io",)
TOTAL = 26
PRICE = 4290

SCHEMA = """
CREATE TABLE IF NOT EXISTS course_lessons (uri TEXT PRIMARY KEY, n INTEGER, title TEXT, dur INTEGER,
  ready INTEGER, locked INTEGER);
"""


def ensure_schema(store: MonitorStore) -> None:
    store.db.executescript(SCHEMA)


def _call(method: str, path: str, body: dict | None = None, token: str = "") -> dict:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(API + path, data=data, method=method, headers={
        "Authorization": f"bearer {token}", "Content-Type": "application/json",
        "Accept": "application/vnd.vimeo.*+json;version=3.4"})
    with urllib.request.urlopen(req, timeout=30) as r:  # noqa: S310 (fixed https host)
        raw = r.read()
        return json.loads(raw) if raw else {}


_LESSON = re.compile(r"^\s*שיעור\s+(\d+)")


def lesson_no(name: str) -> int | None:
    m = _LESSON.match(name or "")
    return int(m.group(1)) if m else None


def plan_names(names: list[str]) -> dict[str, str]:
    """New names for videos still called by a bare file number, numbered after the highest lesson."""
    top = max([n for n in map(lesson_no, names) if n] or [0])
    raw = sorted((s for s in names if re.fullmatch(r"\s*\d+\s*", s or "")), key=lambda s: int(s))
    return {s: f"שיעור {top + i}" for i, s in enumerate(raw, 1)}


def job_course(store: MonitorStore, cfg=None, call=_call) -> int:
    ensure_schema(store)
    token = os.environ.get("VIMEO_TOKEN", "").strip()
    if not token:
        return 0
    req = lambda m, p, b=None: call(m, p, b, token=token)   # noqa: E731
    folders = req("GET", "/me/projects?per_page=100&fields=uri,name").get("data", [])
    folder = next((f for f in folders if (f.get("name") or "").strip() == FOLDER), None)
    if not folder:
        log.warning("course: Vimeo folder not found")
        return 0
    vids, url = [], folder["uri"] + "/videos?per_page=100&fields=uri,name,duration,status,privacy.view,privacy.embed"
    while url:
        js = req("GET", url)
        vids += js.get("data", [])
        url = (js.get("paging") or {}).get("next")
    renames = plan_names([v.get("name", "") for v in vids])
    rows = []
    for v in vids:
        pv = v.get("privacy") or {}
        patch = {}
        if not (pv.get("view") == "disable" and pv.get("embed") == "whitelist"):
            patch["privacy"] = {"view": "disable", "embed": "whitelist"}
        if v.get("name") in renames:
            patch["name"] = renames[v["name"]]
        if patch:
            req("PATCH", v["uri"], patch)
            if "privacy" in patch:
                for d in DOMAINS:
                    req("PUT", f"{v['uri']}/privacy/domains/{d}")
        title = patch.get("name") or v.get("name") or ""
        rows.append({"uri": v["uri"], "n": lesson_no(title) or 0, "title": title, "dur": int(v.get("duration") or 0),
                     "ready": int(v.get("status") == "available"), "locked": 1})
    store.db.execute("DELETE FROM course_lessons")
    if rows:
        store.upsert("course_lessons", ["uri", "n", "title", "dur", "ready", "locked"], rows)
    store.db.commit()
    return len(rows)


def build_course_part(store: MonitorStore) -> dict:
    """Public: what the course holds. No Vimeo IDs."""
    ensure_schema(store)
    les = store.rows("SELECT n, title, dur, ready FROM course_lessons ORDER BY n, title")
    return {"price": PRICE, "total": TOTAL, "open": False,
            "lessons": [{"n": r["n"], "t": r["title"], "d": r["dur"], "r": bool(r["ready"])} for r in les]}
