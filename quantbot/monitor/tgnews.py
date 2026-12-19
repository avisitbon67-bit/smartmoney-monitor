"""News: posts from the public Telegram channel of Interactive Israel (t.me/interactiveil), turned into
infographic cards in the app.

Every run the bot reads the channel's public web preview (t.me/s/<channel>), keeps new posts, and pulls
out the headline, tickers and the figures (percent moves, prices, sums). With ANTHROPIC_API_KEY set, each
post is also summarised once in fresh Hebrew wording, with its key figures labelled, so the app shows
our summary and not the channel's text. Every card credits the channel and links to the original post.
"""
from __future__ import annotations

import html
import json
import logging
import os
import re
import urllib.error
import urllib.request

from .db import MonitorStore

log = logging.getLogger(__name__)

CHANNEL = "interactiveil"
SOURCE = "אינטראקטיב ישראל"
KEEP = 200
MODEL = "claude-haiku-5-5"

SCHEMA = """
CREATE TABLE IF NOT EXISTS tg_news (id INTEGER PRIMARY KEY, ts TEXT, headline TEXT, summary TEXT,
  tickers TEXT, figures TEXT, url TEXT, link TEXT, ai INTEGER);
"""


def ensure_schema(store: MonitorStore) -> None:
    store.db.executescript(SCHEMA)


def _get(url: str, timeout: float = 20.0) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (LordsAlerts news)", "Accept-Language": "he"})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 (fixed https host)
        return r.read().decode("utf-8", "replace")


def _text(fragment: str) -> str:
    s = re.sub(r"<br\s*/?>", "\n", fragment)
    s = re.sub(r"<[^>]+>", "", s)
    return html.unescape(s).strip()


def parse_channel(page: str, channel: str = CHANNEL) -> list[dict]:
    """Posts from the channel's web preview: id, time, plain text, first bold line, links."""
    out = []
    for chunk in page.split(f'data-post="{channel}/')[1:]:
        m = re.match(r"(\d+)\"", chunk)
        if not m:
            continue
        pid = int(m.group(1))
        tm = re.search(r'<time datetime="([^"]+)"', chunk)
        body = re.search(r'class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>', chunk, re.S)
        if not body:
            continue                                  # video or image only
        raw = body.group(1)
        text = _text(raw)
        if len(text) < 25:
            continue
        bold = re.search(r"<b>(.*?)</b>", raw, re.S)
        head = _text(bold.group(1)) if bold else text.split("\n")[0]
        links = [html.unescape(h) for h in re.findall(r'<a href="(https?://[^"]+)"', raw)
                 if "t.me/" not in h]
        out.append({"id": pid, "ts": (tm.group(1)[:19] if tm else ""), "text": text, "headline": head.strip()[:220],
                    "url": f"https://t.me/{channel}/{pid}", "link": links[0] if links else ""})
    return out


_TICK = re.compile(r"\(([A-Z]{1,5})\)|\$([A-Z]{1,5})\b|\b([A-Z]{2,5})(?=\s*[:：])")
_PCT = re.compile(r"([+\-–−]?\s?\d+(?:[.,]\d+)?)\s?%")


def tickers(text: str) -> list[str]:
    found = []
    for m in _TICK.finditer(text):
        t = next(g for g in m.groups() if g)
        if t not in found and t not in {"USD", "CEO", "CFO", "AI", "ETF", "IPO", "EPS", "GDP", "CPI", "FED", "NIS"}:
            found.append(t)
    return found[:6]


def figures(text: str) -> list[dict]:
    """Percent moves found in the text, with a sign when the text gives one or says up/down nearby."""
    out = []
    seen = set()
    for m in _PCT.finditer(text):
        raw = m.group(1)
        if raw[:1] in "-–−" and m.start() > 0 and re.match(r"[\u0590-\u05FF]", text[m.start() - 1]):
            raw = raw[1:]                              # "בכ-23%": the hyphen joins the word, it is no minus
        v = raw.replace(" ", "").replace(",", ".").replace("–", "-").replace("−", "-")
        before = text[max(0, m.start() - 25):m.start()]
        d = "neg" if v.startswith("-") or re.search(r"ירד|יורד|צנח|צונח|נפל|נופל|קרס|קורס|איבד|מאבד|נחתך|ירידה|נסוג|צלל|צולל", before) else \
            "pos" if v.startswith("+") or re.search(r"עלה|עלת|עלו|עולה|זנק|זינק|קפץ|קופץ|טיפס|מטפס|נסק|עלייה|זינוק", before) else ""
        val = v.lstrip("+-")
        if val in seen:
            continue
        seen.add(val)
        out.append({"v": f"{'+' if d == 'pos' else '-' if d == 'neg' else ''}{val}%", "l": "", "d": d})
        if len(out) == 3:
            break
    return out


def summarise(post: dict, key: str) -> dict | None:
    """One call per post: a fresh Hebrew headline and summary, tickers and labelled key figures."""
    prompt = ("סכם את הידיעה הפיננסית הבאה בעברית, במילים שלך (אל תעתיק משפטים מהמקור). "
              "החזר JSON בלבד, בלי טקסט נוסף, במבנה: "
              '{"headline": "כותרת קצרה עד 70 תווים", "summary": "שניים-שלושה משפטים קצרים", '
              '"tickers": ["סימבולים של מניות אמריקאיות אם מוזכרות"], '
              '"figures": [{"v": "+4.2%", "l": "תיאור של עד 30 תווים", "d": "pos|neg|"}]} '
              "עד 3 מספרים, רק כאלה שמופיעים בידיעה. בלי המלצות ובלי תחזיות משלך. אם בידיעה יש רק כותרת, סכם אותה בלי לציין שחסר מידע. "
              "בתוך הטקסט אל תשתמש במירכאות כפולות; לקיצורים כתוב גרשיים ״ (למשל נאסד״ק).\n\nהידיעה:\n" + post["text"][:3000])
    body = json.dumps({"model": MODEL, "max_tokens": 1500, "messages": [{"role": "user", "content": prompt}]}).encode()
    req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=body, method="POST", headers={
        "x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:  # noqa: S310
            js = json.loads(r.read())
        txt = "".join(b.get("text", "") for b in js.get("content", []) if b.get("type") == "text")
        m = re.search(r"\{.*\}", txt, re.S)
        raw = m.group(0) if m else ""
        try:
            out = json.loads(raw)
        except ValueError:            # Hebrew abbreviations (נאסד"ק) put stray quotes inside strings
            out = json.loads(re.sub(r'(?<=[\u0590-\u05FF])"(?=[\u0590-\u05FF])', "״", raw))
        if isinstance(out, dict) and out.get("headline"):
            return out
        print(f"news summary unreadable ({js.get('stop_reason')}): {txt[:200]!r}", flush=True)
        return None
    except urllib.error.HTTPError as exc:   # the reply body names the problem; it never holds the key
        print(f"news summary failed: HTTP {exc.code} {exc.read()[:300].decode('utf-8', 'replace')}", flush=True)
        return None
    except Exception as exc:  # noqa: BLE001  (never echo the request: it carries the key)
        print(f"news summary failed: {type(exc).__name__}", flush=True)
        return None


def job_tgnews(store: MonitorStore, cfg=None, fetch=_get, summ=summarise, max_ai: int = 15) -> int:
    ensure_schema(store)
    try:
        posts = parse_channel(fetch(f"https://t.me/s/{CHANNEL}"))
    except Exception as exc:  # noqa: BLE001
        log.warning("telegram news: %s", type(exc).__name__)
        return 0
    known = {r["id"]: r["ai"] for r in store.rows("SELECT id, ai FROM tg_news")}
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    rows, ai_used = [], 0
    for p in sorted(posts, key=lambda p: -p["id"]):
        if p["id"] in known and (known[p["id"]] or not key):
            continue                                  # already stored (and summarised, if a key is set)
        s = summ(p, key) if key and ai_used < max_ai else None
        ai_used += bool(key)
        if s:
            row = {"headline": str(s.get("headline"))[:120], "summary": str(s.get("summary") or "")[:600],
                   "tickers": json.dumps([t for t in s.get("tickers") or [] if re.fullmatch(r"[A-Z]{1,5}", str(t))][:6]),
                   "figures": json.dumps([{"v": str(f.get("v"))[:16], "l": str(f.get("l") or "")[:60], "d": f.get("d") if f.get("d") in ("pos", "neg") else ""}
                                          for f in (s.get("figures") or [])[:3] if isinstance(f, dict) and f.get("v")]), "ai": 1}
        else:
            row = {"headline": p["headline"], "summary": "", "tickers": json.dumps(tickers(p["text"])),
                   "figures": json.dumps(figures(p["text"])), "ai": 0}
        rows.append({"id": p["id"], "ts": p["ts"], "url": p["url"], "link": p["link"], **row})
    print(f"news: {len(posts)} posts read, {len(rows)} stored, summaries {'on' if key else 'off'}, "
          f"{sum(r['ai'] for r in rows)} summarised", flush=True)
    if rows:
        store.upsert("tg_news", ["id", "ts", "headline", "summary", "tickers", "figures", "url", "link", "ai"], rows)
        store.db.execute("DELETE FROM tg_news WHERE id NOT IN (SELECT id FROM tg_news ORDER BY id DESC LIMIT ?)", (KEEP,))
        store.db.commit()
    return len(rows)


def build_news_part(store: MonitorStore) -> dict:
    ensure_schema(store)
    rows = store.rows("SELECT * FROM tg_news ORDER BY id DESC LIMIT 120")
    return {"source": SOURCE, "news": [{"id": r["id"], "ts": r["ts"], "h": r["headline"], "s": r["summary"],
                                        "tk": json.loads(r["tickers"] or "[]"), "f": json.loads(r["figures"] or "[]"),
                                        "url": r["url"], "link": r["link"], "ai": bool(r["ai"])} for r in rows]}
