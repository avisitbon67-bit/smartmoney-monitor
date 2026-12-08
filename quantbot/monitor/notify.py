"""Telegram push for important new alerts. The bot token lives in the TELEGRAM_BOT_TOKEN secret.
If no chat id is configured, the chat that last wrote to the bot (send it /start) is used and remembered."""
from __future__ import annotations

import html
import logging
from datetime import date, timedelta

from .db import MonitorStore

log = logging.getLogger(__name__)
API = "https://api.telegram.org/bot{token}/{method}"
SEV_RANK = {"high": 0, "medium": 1, "low": 2}


def _chat_id(cfg, store: MonitorStore, session) -> str | None:
    if cfg.telegram_chat_id:
        return cfg.telegram_chat_id
    saved = store.kv_get("telegram_chat_id")
    r = session.get(API.format(token=cfg.telegram_token, method="getUpdates"), timeout=20)
    if r.status_code == 200:
        for u in reversed(r.json().get("result", [])):
            chat = (u.get("message") or u.get("my_chat_member") or {}).get("chat")
            if chat and chat.get("id"):
                store.kv_set("telegram_chat_id", str(chat["id"]))
                return str(chat["id"])
    return saved


def notify_new(cfg, store: MonitorStore, session=None, today: date | None = None, max_items: int = 12,
               panel_url: str = "") -> int:
    """Send not-yet-notified alerts of the chosen severity from the last 2 days; older ones are marked
    as handled without sending (no flood after a first run or a long pause)."""
    if not cfg.telegram_token:
        return 0
    if session is None:
        import requests  # lazy

        session = requests.Session()
    today = today or date.today()
    pending = store.rows("SELECT * FROM alert_log WHERE notified=0 ORDER BY date DESC")
    cutoff = (today - timedelta(days=2)).isoformat()
    limit = SEV_RANK.get(cfg.telegram_min_severity, 0)
    send = [a for a in pending if a["date"] >= cutoff and SEV_RANK.get(a["severity"], 2) <= limit][:max_items]
    sent = 0
    if send:
        chat = _chat_id(cfg, store, session)
        if not chat:
            log.warning("telegram: no chat yet - open the bot in Telegram and send /start")
            return 0
        lines = [f"<b>Lord's Alerts · {len(send)} התראות חדשות</b>"]
        for a in send:
            icon = "🔴" if a["severity"] == "high" else "🟠"
            lines.append(f"{icon} <b>{html.escape(a['symbol'])}</b> {html.escape(a['text'])}")
        if panel_url:
            lines.append(f'<a href="{html.escape(panel_url)}">פתח את הפאנל</a>')
        r = session.post(API.format(token=cfg.telegram_token, method="sendMessage"), timeout=20,
                         json={"chat_id": chat, "text": "\n\n".join(lines), "parse_mode": "HTML",
                               "disable_web_page_preview": True})
        if r.status_code != 200:
            log.warning("telegram: HTTP %s %s", r.status_code, r.text[:200])
            return 0
        sent = len(send)
    store.db.executemany("UPDATE alert_log SET notified=1 WHERE key=?", [(a["key"],) for a in pending])
    store.db.commit()
    return sent
