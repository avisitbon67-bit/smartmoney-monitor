"""Videos: the owner's Instagram videos (Reels and video posts), pulled automatically into the app.

The owner posts the same videos to Instagram and TikTok, so one source is enough. Instagram's own API
(Instagram API with Instagram Login, for professional accounts) lists the account's media with a
permanent link and a thumbnail; the app plays each video through Instagram's embed player.

Access, either way: a Facebook page token ("EAA...", Instagram API with Facebook Login; it does not
expire and needs no refresh), or a long-lived Instagram user token in the secret ``IG_ACCESS_TOKEN`` (valid 60 days). The bot
refreshes it about once a week; when Instagram returns a different token, it is written to the file
named by ``MONITOR_SECRETS_OUT`` and the workflow stores it back in the repository secret. The token is
never logged, published or kept in the database.
"""
from __future__ import annotations

import json
import logging
import os
import re
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .db import MonitorStore

log = logging.getLogger(__name__)

API = "https://graph.instagram.com"
FB_API = "https://graph.facebook.com/v21.0"   # Instagram API with Facebook Login (page token, "EAA...")
FIELDS = "id,caption,media_type,media_product_type,permalink,thumbnail_url,media_url,timestamp"
KEEP = 300                       # newest videos kept and published
REFRESH_EVERY = timedelta(days=7)

SCHEMA = """
CREATE TABLE IF NOT EXISTS videos (id TEXT PRIMARY KEY, source TEXT, caption TEXT, permalink TEXT,
  embed TEXT, thumb TEXT, ts TEXT, src TEXT);
"""


def ensure_schema(store: MonitorStore) -> None:
    store.db.executescript(SCHEMA)
    if "src" not in {r[1] for r in store.db.execute("PRAGMA table_info(videos)")}:
        store.db.execute("ALTER TABLE videos ADD COLUMN src TEXT")     # the video file itself: plays full screen


def _get_json(url: str, timeout: float = 20.0) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "LordsAlerts/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 (fixed https host)
        return json.loads(r.read().decode("utf-8"))


def embed_url(permalink: str) -> str | None:
    """Instagram's embed player for a post or reel link (https://www.instagram.com/reel/<code>/embed/)."""
    m = re.search(r"instagram\.com/(?:[\w.]+/)?(p|reel|tv)/([\w-]+)", permalink or "")
    return f"https://www.instagram.com/{m.group(1)}/{m.group(2)}/embed/" if m else None


def parse_media(items: list[dict]) -> list[dict]:
    """Videos only (Reels and video posts); photos and carousels are left out."""
    out = []
    for it in items:
        if it.get("media_type") != "VIDEO":
            continue
        emb = embed_url(it.get("permalink", ""))
        if not emb:
            continue
        out.append({"id": f"ig:{it['id']}", "source": "instagram", "caption": (it.get("caption") or "").strip()[:600],
                    "permalink": it["permalink"], "embed": emb, "thumb": it.get("thumbnail_url") or "",
                    "src": it.get("media_url") or "", "ts": (it.get("timestamp") or "")[:19]})
    return out


def _token_file() -> Path | None:
    p = os.environ.get("MONITOR_SECRETS_OUT")
    return Path(p) if p else None


def refresh_token(store: MonitorStore, token: str, now: datetime | None = None, fetch=_get_json) -> str:
    """Refresh the long-lived token about once a week (Instagram needs it to be at least a day old)."""
    now = now or datetime.now(timezone.utc)
    last = store.kv_get("ig_token_refreshed")
    if last and now - datetime.fromisoformat(last) < REFRESH_EVERY:
        return token
    try:
        js = fetch(f"{API}/refresh_access_token?" + urllib.parse.urlencode({"grant_type": "ig_refresh_token", "access_token": token}))
    except Exception as exc:  # noqa: BLE001
        log.warning("instagram token refresh failed: %s", type(exc).__name__)
        return token
    new = js.get("access_token") or token
    store.kv_set("ig_token_refreshed", now.isoformat())
    if new != token and (f := _token_file()):
        f.parent.mkdir(parents=True, exist_ok=True)
        (f.parent / "IG_ACCESS_TOKEN").write_text(new, encoding="utf-8")   # the workflow saves it as the secret
    return new


def _fb_ig_user(store: MonitorStore, token: str, fetch=_get_json) -> str | None:
    """The Instagram professional account linked to the Facebook page (page token or user token)."""
    try:
        f = "instagram_business_account{id,username}"
        js = fetch(f"{FB_API}/me?" + urllib.parse.urlencode({"fields": f, "access_token": token}))
        acc = js.get("instagram_business_account") or {}
        if not acc.get("id"):   # a user token: look through the user's pages
            js = fetch(f"{FB_API}/me/accounts?" + urllib.parse.urlencode({"fields": f, "access_token": token}))
            acc = next((p["instagram_business_account"] for p in js.get("data", []) if p.get("instagram_business_account")), {})
        ig = acc.get("id")
        if acc.get("username"):
            store.kv_set("ig_username", acc["username"])     # for the link to the profile in the app
    except Exception as exc:  # noqa: BLE001
        log.warning("instagram account lookup: %s", type(exc).__name__)
        return store.kv_get("ig_user_id")
    if ig:
        store.kv_set("ig_user_id", ig)
    return ig


def job_videos(store: MonitorStore, cfg=None, fetch=_get_json, pages: int = 3) -> int:
    ensure_schema(store)
    token = os.environ.get("IG_ACCESS_TOKEN", "").strip()
    if not token:
        return 0                                     # not connected yet
    params = {"fields": FIELDS, "limit": 50, "access_token": token}
    if token.startswith("EAA"):                      # Facebook Login: a page token, never expires, no refresh
        ig = _fb_ig_user(store, token, fetch=fetch)
        if not ig:
            log.warning("instagram: no Instagram account is linked to the Facebook page")
            return 0
        url = f"{FB_API}/{ig}/media?" + urllib.parse.urlencode(params)
    else:                                            # Instagram Login: refreshed weekly
        params["access_token"] = token = refresh_token(store, token, fetch=fetch)
        url = f"{API}/me/media?" + urllib.parse.urlencode(params)
    rows: list[dict] = []
    for _ in range(pages):                           # newest first; three pages = 150 posts
        try:
            js = fetch(url)
        except Exception as exc:  # noqa: BLE001  (never echo the URL: it carries the token)
            log.warning("instagram media: %s", type(exc).__name__)
            break
        rows += parse_media(js.get("data", []))
        url = (js.get("paging") or {}).get("next")
        if not url:
            break
    if rows:   # thumbnails are signed links that expire, so every run stores the fresh ones
        store.upsert("videos", ["id", "source", "caption", "permalink", "embed", "thumb", "ts", "src"], rows)
        store.db.execute("DELETE FROM videos WHERE id NOT IN (SELECT id FROM videos ORDER BY ts DESC LIMIT ?)", (KEEP,))
        store.db.commit()
    return len(rows)


def build_video_part(store: MonitorStore) -> dict | None:
    ensure_schema(store)
    rows = store.rows("SELECT id, source, caption, permalink, embed, thumb, ts, src FROM videos ORDER BY ts DESC LIMIT ?", (KEEP,))
    return {"videos": rows} if rows else None
