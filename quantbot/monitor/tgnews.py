"""News: posts from public Telegram channels, turned into infographic cards in the app.

Channels: Interactive Israel (t.me/interactiveil); TradingIL (t.me/TradingIL), which mixes news with
promotions; and Bizportal (t.me/Bizportal_il), which mixes market news with stories about people, society
and lifestyle. Posts of the mixed channels pass an AI check and only market news is kept (nothing without
the key).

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
# (channel, name shown on original-text cards, keep only posts the AI judges to be news)
CHANNELS = (("interactiveil", "אינטראקטיב ישראל", False), ("TradingIL", "TradingIL", True),
            ("Bizportal_il", "ביזפורטל", True))
KEEP = 200
RULES = 2          # bump when the news check changes: posts of the checked channels are judged again
FEATURE_RULES = 4  # bump when the feature-story check changes: stored posts are checked again (kept or hidden, never refetched)
MODEL = "claude-haiku-5-5"
FEATURE_TEXT = ('כתבה שלא מציגים היא כתבת מגזין כללית שלא קשורה לחברה, נייר ערך או אירוע מסוים: מגמות ארוכות טווח בחברה או בכלכלה, '
                'התנהגות של משקיעים או מנהלים באופן כללי, הסברים ולימוד, טורי דעה כלליים. '
                'דוגמאות: "מה מנהלים יודעים על בכירים שמוכרים לפני נפילות", "הגל הדמוגרפי מגיע עכשיו לכלכלה האמריקאית". '
                'כל מה שעוסק בחברה, מניה, סקטור, מדד, נתון, החלטה, עסקה, המלצת אנליסט, תמחור שוק או אירוע מסוים הוא ידיעה, '
                'גם אם הכותרת בסגנון "מדוע" או "מה". בספק, זו ידיעה. '
                'גם את אלה לא מציגים, ומסמנים אותם ככתבה: '
                '(1) פרסומת או הודעה על שירות, מוצר או מבצע של ברוקר, בנק או חברה, למשל "אפשרות להשקיע גם בסופי שבוע בשירות 24/7"; '
                '(2) פוסט שהוא רק כותרת או הפניה לכתבה בלי עובדה מסוימת (מספר, החלטה, תוצאה או אירוע של חברה, מניה או שוק), '
                'כך שהתקציר יכול רק לומר על מה הכתבה, למשל "גילוי סרטן שד בפחות מחצי שעה: מה מעכב את הבדיקה", '
                '"חברות משרדים נשענות על שוק המגורים להצלה"; '
                '(3) סיפור היסטורי או יום שנה, למשל "מקסיקו מפחיתה את ערך הפסו ונזכרת באירוע מלפני 32 שנה". ')

VAGUE = re.compile(r"(?:^|[\s,(])(?:לפי ה?כתבה|ה?כתבה (?:עוסקת|מזכירה|מתארת|בוחנת|דנה)|הידיעה (?:מתמקדת|עוסקת)|לפי הכותרת|"
                   r"פרטים נוספים[^.]{0,40}באתר)")


def vague(summary: str) -> bool:
    # a summary that only says what an article is about (the post had a headline and a link, no facts)
    return bool(VAGUE.search(summary or ""))


SCHEMA = """
CREATE TABLE IF NOT EXISTS tg_news (id INTEGER PRIMARY KEY, ts TEXT, headline TEXT, summary TEXT,
  tickers TEXT, figures TEXT, url TEXT, link TEXT, ai INTEGER);
CREATE TABLE IF NOT EXISTS tg_posts (key TEXT PRIMARY KEY, ch TEXT, pid INTEGER, ts TEXT, headline TEXT,
  summary TEXT, tickers TEXT, figures TEXT, url TEXT, link TEXT, ai INTEGER, keep INTEGER);
"""


def ensure_schema(store: MonitorStore) -> None:
    store.db.executescript(SCHEMA)
    if "raw" not in {r["name"] for r in store.rows("PRAGMA table_info(tg_posts)")}:
        store.db.execute("ALTER TABLE tg_posts ADD COLUMN raw TEXT")   # the post's text, for the AI writers; never published
    if store.db.execute("SELECT 1 FROM tg_news LIMIT 1").fetchone():      # one-time move to the per-channel table
        store.db.execute("""INSERT OR IGNORE INTO tg_posts (key, ch, pid, ts, headline,
                            summary, tickers, figures, url, link, ai, keep) SELECT 'interactiveil/' || id, 'interactiveil', id, ts, headline,
                            summary, tickers, figures, url, link, ai, 1 FROM tg_news""")
        store.db.execute("DELETE FROM tg_news")
        store.db.commit()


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


def summarise(post: dict, key: str, judge: bool = False) -> dict | None:
    """One call per post: a fresh Hebrew headline and summary, tickers and labelled key figures; with judge,
    also whether the post is real market news (not a promotion, ad, tip, poll or chatter)."""
    check = ('קודם קבע אם זו ידיעה שקשורה לשוק ההון ולבורסה: מניות, מדדים, חברות ציבוריות ותוצאותיהן, הנפקות, '
             'ריבית, אינפלציה ונתוני מאקרו, סחורות, מטבעות או קריפטו. '
             'אינם ידיעה: פרסומת, קידום של ברוקר, בנק או שירות, מבצע, הטבה, הצעה לפתיחת חשבון, טיפ אישי, סקר או שאלה לקוראים, '
             'וגם כתבות על אנשים, עושר אישי, רכילות, נדל"ן למגורים, קריירה, חברה, פשיעה, מדע או תאונות שלא נוגעות לבורסה, '
             'וגם כתבות צרכנות ופיננסים אישיים: דמי ניהול, קרנות נאמנות או סל כמוצר להשוואה, פנסיה, גמל, השתלמות, ביטוח, '
             'משכנתאות, חיסכון, פיקדונות, כרטיסי אשראי ועמלות. ידיעה היא רק מה שמזיז שווקים או מניות. '
             'אם הפוסט מערבב ידיעה ופרסומת, סכם רק את החלק החדשותי. הוסף לשורש ה-JSON את השדה "news": true או false. '
             'אם זו לא ידיעה, החזר {"news": false, "headline": "-"}. ') if judge else ""
    feature = ('קבע גם אם זו ידיעה חדשותית או כתבה. ' + FEATURE_TEXT +
               'אם זו כתבה ולא ידיעה, החזר {"news": false, "headline": "-"}. ') if not judge else FEATURE_TEXT
    prompt = (check + feature + "סכם את הידיעה הפיננסית הבאה בעברית, במילים שלך (אל תעתיק משפטים מהמקור). "
              "החזר JSON בלבד, בלי טקסט נוסף, במבנה: "
              '{"headline": "כותרת קצרה עד 70 תווים", "summary": "שניים-שלושה משפטים קצרים", '
              '"tickers": ["סימבולים של מניות אמריקאיות אם מוזכרות"], '
              '"figures": [{"v": "+4.2%", "l": "תיאור של עד 30 תווים", "d": "pos|neg|"}]} '
              "עד 3 מספרים, רק כאלה שמופיעים בידיעה. בלי המלצות ובלי תחזיות משלך. התקציר מוסר את העובדות עצמן, "
              "ולעולם לא מתאר את הכתבה (בלי 'הכתבה עוסקת', 'לפי הכתבה', 'לפי הכותרת'). "
              "בתוך הטקסט אל תשתמש במירכאות כפולות; לקיצורים כתוב גרשיים ״ (למשל נאסד״ק).\n\nהידיעה:\n" + post["text"][:3000])
    body = json.dumps({"model": MODEL, "max_tokens": 1500, "messages": [{"role": "user", "content": prompt}]}).encode()
    req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=body, method="POST", headers={
        "x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:  # noqa: S310
            js = json.loads(r.read())
            from .admin import spent
            spent(MODEL, js.get("usage"))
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


def classify_features(items: list[dict], key: str) -> set[str]:
    """One call for up to 40 stored posts: the keys of those that are feature stories, not news. Empty on failure."""
    lines = "\n".join(f'{i["key"]}\t{i["headline"]}\t{(i["summary"] or "")[:200]}' for i in items)
    prompt = (FEATURE_TEXT + "לכל שורה (מזהה, טאב, כותרת, טאב, תקציר) קבע אם היא כתבה ולא ידיעה. "
              'החזר JSON בלבד: {"features": ["מזהה", ...]} עם המזהים של הכתבות בלבד, בדיוק כמו שהם מופיעים בתחילת השורה.\n\n' + lines)
    body = json.dumps({"model": MODEL, "max_tokens": 1500, "messages": [{"role": "user", "content": prompt}]}).encode()
    req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=body, method="POST", headers={
        "x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:  # noqa: S310
            js = json.loads(r.read())
            from .admin import spent
            spent(MODEL, js.get("usage"))
        txt = "".join(b.get("text", "") for b in js.get("content", []) if b.get("type") == "text")
        m = re.search(r"\{.*\}", txt, re.S)
        got = json.loads(m.group(0)).get("features") or [] if m else []
        out = {str(k).strip() for k in got} & {i["key"] for i in items}
        print(f"news feature check: {len(items)} posts, {len(got)} marked, {len(out)} matched", flush=True)
        return out
    except Exception as exc:  # noqa: BLE001  (never echo the request: it carries the key)
        print(f"news feature check failed: {type(exc).__name__}", flush=True)
        return set()


RESTORE = ("ההסכם של רדיט עם גוגל בספירה לאחור: מדוע בסיטי אופטימיים?", "בנק אוף אמריקה: ירידות דצמבר נתפסות כאות קנייה",
           "פקיעת אופציות בהיקף שיא עשויה לבחון את הראלי בוול סטריט", "מדוע השוק מתמחר את מיקרון במכפיל נמוך מ-5?",
           "המיזוג בין טסלה ל-SpaceX עוד לא הוכרע", "דיסני מהמרת 700 מיליון דולר על הנוקמים; המשקיעים בוחנים רשת ביטחון",
           "7 המופלאות: מרחק משיא ומכפיל רווח", "השבוע: דוחות אורקל, מיקרון ונייק ומדד המחירים בישראל",
           "מדד PCE בארה״ב וסגירה מוקדמת לפני חג המולד", "השוק מתמחר העלאת ריבית בארה״ב מחר")


RESTORE2 = ("הימור בנקי וול סטריט על מניות סין השתבש", "גופים מוסדיים תובעים את הנהלת וויקס על הטעיית משקיעים",
            "רובינהוד מחברת את ChatGPT לחשבונות המסחר", "בנק אוף אמריקה: ירידות דצמבר נתפסות כאות קנייה",
            "המיזוג בין טסלה ל-SpaceX עוד לא הוכרע", "סוף עידן בוול סטריט: מניית אייקן צונחת ב-22%",
            "דיסני מהמרת 700 מיליון דולר על הנוקמים; המשקיעים בוחנים רשת ביטחון")


def restore_once(store: MonitorStore) -> int:
    n = 0
    for flag, titles in (("news_restore", RESTORE), ("news_restore2", RESTORE2)):
        if store.kv_get(flag) == 1:
            continue
        n += store.db.execute(f"UPDATE tg_posts SET keep=1 WHERE headline IN ({','.join('?' * len(titles))})", titles).rowcount
        store.db.commit()
        store.kv_set(flag, 1)
    if not n:
        return 0
    print(f"news: {n} posts restored", flush=True)
    return n


def recheck_features(store: MonitorStore, key: str, classify=classify_features) -> int:
    """Once per FEATURE_RULES: hide stored feature stories (keep=0). Returns how many were hidden."""
    if not key or store.kv_get("news_features") == FEATURE_RULES:
        return 0
    rows = store.rows("SELECT key, headline, summary FROM tg_posts WHERE keep=1 ORDER BY ts DESC LIMIT 400")
    hidden = {r["key"] for r in rows if vague(r["summary"])}
    for i in range(0, len(rows), 8):            # small batches: the model judges each line more carefully
        hidden |= classify(rows[i:i + 8], key)
    if hidden:
        store.db.executemany("UPDATE tg_posts SET keep=0 WHERE key=?", [(k,) for k in hidden])
        store.db.commit()
    store.kv_set("news_features", FEATURE_RULES)
    print(f"news: {len(hidden)} feature stories hidden", flush=True)
    for r in rows:
        if r["key"] in hidden:
            print(f"   hidden: {(r['headline'] or '')[:80]}", flush=True)
    return len(hidden)


def job_tgnews(store: MonitorStore, cfg=None, fetch=_get, summ=summarise, max_ai: int = 24,
               channels=CHANNELS, classify=classify_features) -> int:
    from .admin import setting
    ensure_schema(store)
    if not setting(store, "telegram"):
        return 0
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    restore_once(store)
    recheck_features(store, key, classify)
    if key and store.kv_get("news_rules") != RULES:   # the check changed: judge the mixed channels' posts again
        for ch, _n, judge in channels:
            if judge:
                store.db.execute("DELETE FROM tg_posts WHERE ch=?", (ch,))
        store.db.commit()
        store.kv_set("news_rules", RULES)
    known = {r["key"]: r["ai"] for r in store.rows("SELECT key, ai FROM tg_posts")}
    rows, ai_used, n_read = [], 0, 0
    for ch, _name, judge in channels:
        if judge and not key:
            continue                                  # a mixed channel is never shown unchecked
        try:
            posts = parse_channel(fetch(f"https://t.me/s/{ch}"), ch)
        except Exception as exc:  # noqa: BLE001
            print(f"telegram news {ch}: {type(exc).__name__}", flush=True)
            continue
        n_read += len(posts)
        for p in sorted(posts, key=lambda p: -p["id"]):
            k = f"{ch}/{p['id']}"
            if k in known and (known[k] or not key):
                store.db.execute("UPDATE tg_posts SET raw=? WHERE key=? AND raw IS NULL AND keep=1", (p["text"][:6000], k))
                continue                              # already stored (and summarised, if a key is set)
            if key and ai_used >= max_ai:
                continue                              # the rest next run
            s = summ(p, key, judge) if key else None
            ai_used += bool(key)
            if judge and not s:
                continue                              # no verdict: try again next run
            if s and (str(s.get("news")).lower() == "false" or vague(s.get("summary", ""))):
                rows.append({"key": k, "ch": ch, "pid": p["id"], "ts": p["ts"], "url": p["url"], "link": p["link"],
                             "headline": "", "summary": "", "tickers": "[]", "figures": "[]", "ai": 1, "keep": 0, "raw": None})
                continue                              # a promotion: remembered, never shown
            rows.append({"key": k, "ch": ch, "pid": p["id"], "ts": p["ts"], "url": p["url"], "link": p["link"], "keep": 1,
                         "raw": p["text"][:6000],
                         **_fields(s, p)})
    print(f"news: {n_read} posts read, {len(rows)} stored, summaries {'on' if key else 'off'}, "
          f"{sum(r['ai'] for r in rows)} checked by AI, {sum(1 for r in rows if not r['keep'])} promotions dropped", flush=True)
    store.db.commit()
    if rows:
        store.upsert("tg_posts", ["key", "ch", "pid", "ts", "headline", "summary", "tickers", "figures", "url", "link", "ai", "keep", "raw"], rows)
        store.db.execute("DELETE FROM tg_posts WHERE key NOT IN (SELECT key FROM tg_posts ORDER BY ts DESC LIMIT ?)", (KEEP * 2,))
        store.db.commit()
    return len(rows)


def _fields(s: dict | None, p: dict) -> dict:
    if s:
        return {"headline": str(s.get("headline"))[:120], "summary": str(s.get("summary") or "")[:600],
                "tickers": json.dumps([t for t in s.get("tickers") or [] if re.fullmatch(r"[A-Z]{1,5}", str(t))][:6]),
                "figures": json.dumps([{"v": str(f.get("v"))[:16], "l": str(f.get("l") or "")[:60],
                                        "d": f.get("d") if f.get("d") in ("pos", "neg") else ""}
                                       for f in (s.get("figures") or [])[:3] if isinstance(f, dict) and f.get("v")]), "ai": 1}
    return {"headline": p["headline"], "summary": "", "tickers": json.dumps(tickers(p["text"])),
            "figures": json.dumps(figures(p["text"])), "ai": 0}


def build_news_part(store: MonitorStore) -> dict:
    ensure_schema(store)
    names = {c: n for c, n, _ in CHANNELS}
    rows = store.rows("SELECT * FROM tg_posts WHERE keep=1 ORDER BY ts DESC LIMIT 150")
    from .writers import articles_for_news
    arts = articles_for_news(store)                   # the AI desks' articles: on the post's card, or a card of their own
    by_key = {a["key"]: a["art"] for a in arts if not a["web"]}
    from .admin import hidden, setting
    hid = hidden(store)
    if not setting(store, "telegram"):                # switched off in the panel: only our own articles
        rows = []
    out = []
    for r in rows:
        if r["key"] in hid:
            continue
        x = {"id": r["key"], "ts": r["ts"], "h": r["headline"], "s": r["summary"], "tk": json.loads(r["tickers"] or "[]"),
             "f": json.loads(r["figures"] or "[]"), "url": r["url"], "link": r["link"], "ai": bool(r["ai"]), "src": names.get(r["ch"], r["ch"])}
        if (a := by_key.get(r["key"])):
            x.update(h=a["h"], s=a["lead"], art=a, tk=list(dict.fromkeys([*x["tk"], *(s["t"] for s in a["st"] if s["t"])]))[:6])
        out.append(x)
    for a in arts:
        if a["web"]:
            out.append({"id": a["key"], "ts": a["created"][:19], "h": a["art"]["h"], "s": a["art"]["lead"], "f": [], "url": a["url"], "link": a["url"],
                        "tk": list(dict.fromkeys(s["t"] for s in a["art"]["st"] if s["t"])), "ai": True, "src": a["src"], "art": a["art"]})
    out.sort(key=lambda x: x["ts"] or "", reverse=True)
    from .admin import pictures
    from .writers import hot, lead
    reads, was = store.kv_get("reads", {}) or {}, store.kv_get("news_lead", {}) or {}
    top = lead(out[:150], arts, reads, was)           # the story at the top of the app, another one every hour
    if top != was:
        store.kv_set("news_lead", top)
        print(f"news: at the top now: {top['key'] or 'none new enough'}", flush=True)
    return {"source": SOURCE, "news": out[:150], "hot": hot(arts, reads), "lead": top["key"], **({"desks": d} if (d := pictures(store)) else {})}
