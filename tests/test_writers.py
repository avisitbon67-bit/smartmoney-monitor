"""The AI news desks: every shown Telegram post becomes an article, the sites are read from 06:00, nothing unproven is published."""
import json
import os
import unittest
import urllib.error
from datetime import datetime, timezone
from unittest import mock

from quantbot.monitor import tgnews as T
from quantbot.monitor import writers as W
from quantbot.monitor.db import MonitorStore

SRC = "מיקרון ירדה 6.2% אחרי הדוחות. ההכנסות עלו ל-63.61 מיליארד דולר מול צפי של 62.14 מיליארד. צבר ההזמנות 172 מיליארד."
INDEX = {"MU": "MICRON TECHNOLOGY INC", "LRCX": "LAM RESEARCH CORP", "META": "Meta Platforms, Inc."}
AT6 = datetime(2026, 12, 21, 4, 1, tzinfo=timezone.utc)          # 06:01 in Israel (winter)


def draft(**kw):
    return {"headline": "מיקרון יורדת למרות דוח חזק", "lead": "ההכנסות היו מעל הצפי.", "facts": [f"משפט עובדתי {'א' * n} על 63.61 מיליארד דולר." for n in range(1, 10)],
            "angle_title": "הציפיות", "angle": "הפרשנות של הכתב.", "market": "עשוי להשפיע על סקטור השבבים.",
            "stocks": [{"name": "מיקרון", "name_en": "Micron", "ticker": "MU", "direction": "mixed", "why": "הדוח שלה."}],
            "bottleneck": {"what": "ציוד לייצור זיכרון", "stocks": [{"name": "לאם", "name_en": "Lam Research", "ticker": "LRCX", "direction": "up", "why": "מוכרת ציוד."},
                                                                         {"name": "חברה לא קיימת", "name_en": "Nope", "ticker": "META", "direction": "up", "why": "טעות."}]},
            "against": "אם הביקוש ייחלש.", "image_queries": ["Micron fab", "memory chip"], **kw}


FEED = """<?xml version="1.0"?><rss version="2.0"><channel><title>x</title>{}</channel></rss>"""
ITEM = "<item><title>{t}</title><link>https://site.test/{n}</link><description>&lt;p&gt;{t}&lt;/p&gt;</description><pubDate>{d}</pubDate></item>"
COMMONS = {"query": {"pages": [
    {"title": "File:Bratislava building.jpg", "index": 1, "imageinfo": [{"mime": "image/jpeg", "width": 2000, "height": 1200, "thumburl": "https://thumb.test/b.jpg", "extmetadata": {"LicenseShortName": {"value": "CC0"}}}]},
    {"title": "File:Micron fab.jpg", "index": 2, "imageinfo": [{"mime": "image/jpeg", "width": 2000, "height": 1200, "thumburl": "https://thumb.test/m.jpg?utm=1", "descriptionurl": "https://commons.test/m",
                                                               "extmetadata": {"LicenseShortName": {"value": "CC BY-SA 4.0"}, "Artist": {"value": "<a href='x'>Dana</a>"}}}]},
    {"title": "File:Micron logo.jpg", "index": 3, "imageinfo": [{"mime": "image/jpeg", "width": 2000, "height": 1200, "thumburl": "https://thumb.test/l.jpg", "extmetadata": {"LicenseShortName": {"value": "Fair use"}}}]}]}}


class TestChecks(unittest.TestCase):
    def test_numbers_need_a_source(self):
        self.assertEqual(W.unsourced("63.61 מיליארד, 6.2% ו-3 סיבות", SRC), [])
        self.assertEqual(W.unsourced("המחיר יגיע ל-450 דולר", SRC), [450.0])
        self.assertEqual(W.unsourced("כ-400,000 בתים", "400 thousand homes"), [])

    def test_draft_checked_then_cleaned(self):
        bad = draft(angle="הפרשנות. מחיר היעד הוא 450 דולר. ועוד משפט.")
        art, why = W.check_article(bad, SRC, INDEX)
        self.assertIsNone(art); self.assertIn("450", why[0])
        art, _ = W.check_article(bad, SRC, INDEX, final=True)
        self.assertEqual(art["angle"], "הפרשנות. ועוד משפט.")
        self.assertGreaterEqual(len(art["facts"]), 8)
        self.assertEqual([s["t"] for s in art["st"] + art["bs"]], ["MU", "LRCX", ""])     # a wrong ticker is not linked
        self.assertIsNone(W.check_article(draft(facts=["קצר."]), SRC, INDEX, final=True)[0])

    def test_bottleneck_asked_for_and_read_in_any_shape(self):
        d = draft()
        b = d.pop("bottleneck")
        self.assertIn("צוואר", W.check_article(d, SRC, INDEX)[1][0])
        self.assertEqual(W.check_article(d, SRC, INDEX, final=True)[0]["bs"], [])          # none after a second look: published without
        for shape in ({"bottleneck": json.dumps(b)}, {"bottleneck_what": b["what"], "bottleneck_stocks": json.dumps(b["stocks"])}):
            self.assertEqual(W.check_article({**d, **shape}, SRC, INDEX)[0]["bs"][0]["t"], "LRCX")

    def test_no_stock_is_called_a_winner_or_a_loser(self):
        for why, left in (("מספקת זיהוי ותגובה לאיומים, ואירועי פריצה בענף הפיננסי עשויים להגדיל את הביקוש לשכבת הגנה כזו.", "מספקת זיהוי ותגובה לאיומים."),
                          ("פלטפורמת מסחר עם פעילות קריפטו, ולכן עשויה להיות מושפעת מסנטימנט.", "פלטפורמת מסחר עם פעילות קריפטו."),
                          ("החברה שאישרה את האירוע, עם הכנסות של 1.2 מיליארד דולר, ולכן כל פגיעה באמון תורגש.", "החברה שאישרה את האירוע, עם הכנסות של 1.2 מיליארד דולר."),
                          ("עשויה להרוויח מהביקוש.", ""), ("מייצרת זיכרון מסוג HBM.", "מייצרת זיכרון מסוג HBM.")):
            self.assertEqual(W.neutral(why), left)
        art, _ = W.check_article(draft(), SRC, INDEX)
        self.assertEqual({s["d"] for s in art["st"] + art["bs"]}, {"mixed"})

    def test_leaked_markup_never_shown(self):
        ok = "הלחץ עלול לגדול. "
        for bad in (ok + '</market> <stocks> [{"name":"אנבידיה","ticker":"NVDA"}]', ok + '</market> <parameter name="stocks">[]',
                    ok + "</market> <stocks>[]</stocks> <bottleneck> <what></what> </bottleneck> <<against>>אם הנתונים<"):
            self.assertIn("תגיות", W.check_article(draft(market=bad), SRC, INDEX)[1][0])
            self.assertEqual(W.check_article(draft(market=bad), SRC, INDEX, final=True)[0]["market"], ok.strip())
        self.assertEqual(W.tidy("הריבית עולה. מכיוון שהחומר אינו מפרט מדד, אין בסיס למספר. הכתבה לא יכולה לקבוע."), "הריבית עולה.")
        for fine in ("מחיר חומר הגלם עלה, והחומרים התייקרו.", "רווח < 5 אחוז, ו-S&P 500 ירד."):
            self.assertEqual(W.tidy(fine), fine)

    def test_feed_dates_and_robots(self):
        for s in ("Sun, 20 Dec 2026 14:01:00 GMT", "2026-12-20T14:01:00Z", "2026-12-20 14:01:00"):
            self.assertEqual(W.feed_time(s), datetime(2026, 12, 20, 14, 1, tzinfo=timezone.utc))
        W._ROBOTS.clear()
        http = lambda u, *a: b"User-agent: *\nDisallow: /srv/"  # noqa: E731
        self.assertFalse(W.allowed("https://a.test/srv/x", http)); self.assertTrue(W.allowed("https://a.test/x", http))

    def _site(self, *answers):
        """A site that gives these answers in turn; returns the reader, the requests made and the pauses taken."""
        W._ROBOTS.clear(); W._WHY.clear(); W._NEXT.clear()
        left, asked, slept, clock = list(answers), [], [], [1000.0]

        def http(url):
            asked.append(url)
            a = left.pop(0)
            if isinstance(a, Exception):
                raise a
            return a

        def sleep(s):
            slept.append(s); clock[0] += s
        for name, new in (("sleep", sleep), ("monotonic", lambda: clock[0])):
            p = mock.patch.object(W.time, name, new); p.start(); self.addCleanup(p.stop)
        return http, asked, slept

    def _err(self, code):
        return urllib.error.HTTPError("https://a.test/robots.txt", code, "x", None, None)

    def test_refusal_is_respected_and_named(self):
        http, asked, _ = self._site(self._err(403))
        self.assertFalse(W.allowed("https://a.test/feed", http))
        self.assertEqual(W.refusal("https://a.test/feed"), "robots.txt not read (HTTP 403)")
        self.assertEqual(len(asked), 1)                                # a refusal is not asked again
        http, *_ = self._site(b"User-agent: *\nDisallow: /")
        self.assertFalse(W.allowed("https://a.test/feed", http))
        self.assertEqual(W.refusal("https://a.test/feed"), "robots.txt does not allow it")

    def test_passing_fault_gets_one_more_try(self):
        for fault in (self._err(503), urllib.error.URLError("reset"), TimeoutError()):
            http, asked, slept = self._site(fault, b"User-agent: *\nDisallow: /x")
            self.assertTrue(W.allowed("https://a.test/feed", http))
            self.assertEqual((len(asked), slept), (2, [W.RETRY_AFTER]))
        http, asked, _ = self._site(self._err(503), self._err(503))
        self.assertFalse(W.allowed("https://a.test/feed", http))
        self.assertEqual((len(asked), W.refusal("https://a.test/feed")), (2, "robots.txt not read (HTTP 503)"))

    def test_the_pause_a_site_asks_for(self):
        http, _, slept = self._site(b"User-agent: *\nCrawl-delay: 5\nDisallow: /x", b"1", b"2")
        self.assertTrue(W.allowed("https://a.test/1", http))
        W.fetch("https://a.test/1", http); W.fetch("https://a.test/2", http)
        self.assertEqual(slept, [5.0, 5.0])
        http, asked, slept = self._site(b"User-agent: *\nCrawl-delay: 5", b"1", b"2")
        self.assertTrue(W.allowed("https://a.test/1", http)); W.fetch("https://a.test/1", http)
        self.assertTrue(W.allowed("http://a.test/2", http)); W.fetch("http://a.test/2", http)      # a feed that links to http
        self.assertEqual((slept, len(asked)), ([5.0, 5.0], 3))
        W._NEXT["a.test"] = W.time.monotonic() + W.MAX_WAIT + 1
        self.assertRaises(W.TooSlow, W.fetch, "https://a.test/3", http)
        self.assertEqual(W.page_text("https://a.test/3", http), "")

    def test_picture_free_and_related(self):
        got = W.commons("Micron fab", http=lambda u: json.dumps(COMMONS).encode())
        self.assertEqual([(g["u"], g["by"]) for g in got], [("https://thumb.test/m.jpg", "Dana")])


class TestRequest(unittest.TestCase):
    def test_only_the_desk_model_is_forced(self):
        sent = []
        class R:
            def __enter__(s): return s
            def __exit__(s, *a): return False
            def read(s): return json.dumps({"content": [{"type": "thinking"}, {"type": "tool_use", "input": {"i": 1}}]}).encode()
        with mock.patch.object(W.urllib.request, "urlopen", lambda req, timeout=0: sent.append(json.loads(req.data)) or R()):
            for m in (W.WRITE_MODEL, W.DESK_MODEL):
                self.assertEqual(W.ask("x", W.ARTICLE_TOOL, "k", m), {"i": 1})
        self.assertEqual([b["tool_choice"]["type"] for b in sent], ["auto", "tool"])


class TestJob(unittest.TestCase):
    def setUp(self):
        self.st = MonitorStore(":memory:")
        T.ensure_schema(self.st)
        self.st.upsert("tg_posts", ["key", "ch", "pid", "ts", "headline", "summary", "tickers", "figures", "url", "link", "ai", "keep", "raw"], [
            {"key": "interactiveil/1", "ch": "interactiveil", "pid": 1, "ts": "2026-12-20T16:01:00", "headline": "מיקרון", "summary": "קצר", "tickers": "[]",
             "figures": "[]", "url": "https://t.me/interactiveil/1", "link": "", "ai": 1, "keep": 1, "raw": SRC}])
        self.prompts = []

    def http(self, u, *a):
        if u.endswith("/robots.txt"):
            return b"User-agent: *\nAllow: /"
        if "commons" in u:
            return json.dumps(COMMONS).encode()
        if "feed" in u:
            d = "Mon, 21 Dec 2026 03:30:00 GMT"
            return FEED.format("".join(ITEM.format(t=f"{t} 63.61", n=t, d=d) for t in ("big", "small", "again"))).encode()
        return b"<p>" + SRC.encode() + b"</p>"

    def call(self, prompt, tool, key, model, max_tokens=0):
        self.prompts.append(prompt)
        if tool["name"] == "desk":
            n = prompt.split("הידיעות:\n")[-1].strip().split("\n")
            return {"items": [{"i": i, "writer": "tech", "importance": 9 if "big" in l or "again" in l else 2, "duplicate": "again" in l} for i, l in enumerate(n)]}
        return {"i": 0} if tool["name"] == "pick" else draft()

    def run_at(self, now, sites=True):
        feeds = (("אתר", "https://site.test/feed", "US"),)
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-secret"}):
            return W.job_writers(self.st, http=self.http, call=self.call, now=now, feeds=feeds, sites=sites)

    def test_the_daily_limit(self):
        n = {"early": 0, "late": 0}
        for hour, k in ((8, "early"), (17, "late")):                     # 10:00 and 19:00 in Israel
            for m in range(0, 60, 10):
                now = datetime(2026, 12, 21, hour, m, tzinfo=timezone.utc)
                self.st.upsert("articles", ["key", "created", "day", "web", "headline", "tries", "body"], [
                    {"key": f"{k}{m}{x}", "created": now.isoformat(), "day": "2026-12-21", "web": 0, "headline": "x", "tries": 0, "body": "{}"} for x in range(self.room(now))])
            n[k] = self.st.db.execute("SELECT COUNT(*) FROM articles WHERE tries=0").fetchone()[0]
        self.assertEqual(n, {"early": 12, "late": 20})

    def room(self, now):
        """How many articles the job lets itself write now."""
        seen = []
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "k"}), mock.patch.object(W, "redo_list", lambda st: []), \
                mock.patch.object(W, "min", lambda *a: seen.append(min(*a)) or min(*a), create=True):
            W.ensure_schema(self.st)
            W.job_writers(self.st, call=lambda *a: None, now=now, sites=False)
        return max(0, seen[0])

    def test_before_six_only_telegram_then_the_sites(self):
        self.assertEqual(self.run_at(AT6.replace(hour=2)), 1)                 # 04:01: the post only
        self.assertEqual(self.run_at(AT6), 1)                                 # 06:01: the one story worth it, no duplicates
        self.assertEqual(self.run_at(AT6.replace(minute=6)), 0)               # not again five minutes later
        part = T.build_news_part(self.st)
        web, tg = part["news"][0], part["news"][1]
        self.assertTrue(web["id"].startswith("web/")); self.assertEqual(tg["id"], "interactiveil/1")
        self.assertGreaterEqual(len(tg["art"]["facts"]), 8)
        self.assertEqual(tg["art"]["img"]["lic"], "CC BY-SA 4.0")
        self.assertIsNone(web["art"]["img"])                                  # the same photo is not used twice
        self.assertNotIn("sk-secret", json.dumps(part)); self.assertNotIn("raw", tg)
        self.assertEqual(len(W.push_items(self.st, "2000")), 1)

    def test_sites_are_off_by_default(self):
        self.assertFalse(W.SITES)
        self.assertEqual(self.run_at(AT6, sites=None), 1)                     # 06:01: the Telegram post only
        self.assertEqual(self.run_at(AT6.replace(minute=40), sites=None), 0)  # and no scan later
        self.assertEqual(self.st.rows("SELECT key FROM articles WHERE web=1"), [])

    def test_repeat_in_another_channel_keeps_its_short_summary(self):
        self.st.db.execute("INSERT INTO tg_posts SELECT 'Bizportal_il/5', 'Bizportal_il', 5, ts, 'again', summary, tickers, figures, url, link, ai, keep, raw FROM tg_posts")
        self.assertEqual(self.run_at(AT6.replace(hour=2)), 1)
        self.assertEqual(self.run_at(AT6.replace(hour=2)), 0)
        self.assertEqual([("art" in x) for x in sorted(T.build_news_part(self.st)["news"], key=lambda x: x["id"])], [False, True])

    def test_failure_is_retried_then_given_up(self):
        self.call = lambda p, tool, *a: None
        for _ in range(5):
            self.assertEqual(self.run_at(AT6.replace(hour=2)), 0)
        self.assertEqual(self.st.rows("SELECT tries FROM articles")[0]["tries"], W.TRIES)
        self.assertEqual(T.build_news_part(self.st)["news"][0]["s"], "קצר")    # the short summary stays

    def test_faulty_article_is_cleaned_then_written_again_once(self):
        self.run_at(AT6.replace(hour=2))
        b = json.loads(self.st.rows("SELECT body FROM articles")[0]["body"])
        self.st.db.execute("UPDATE articles SET body=?", (json.dumps({**b, "market": "לחץ. </market> <stocks>[]", "bs": []}),))
        self.assertEqual(T.build_news_part(self.st)["news"][0]["art"]["market"], "לחץ.")
        self.st.kv_set("writers_redo", {})
        good, self.call = self.call, lambda p, tool, *a: None
        self.run_at(AT6.replace(day=22, hour=2))                               # the rewriting failed: the cleaned one stays
        self.assertIn("art", T.build_news_part(self.st)["news"][0])
        self.st.kv_set("writers_redo", {}); self.call = good
        self.assertEqual(self.run_at(AT6.replace(day=22, hour=2)), 1)
        self.assertTrue(T.build_news_part(self.st)["news"][0]["art"]["bs"])
        self.assertEqual(self.run_at(AT6.replace(day=22, hour=2)), 0)

    def test_old_database_gets_the_column(self):
        st = MonitorStore(":memory:")
        st.db.executescript(T.SCHEMA); T.ensure_schema(st); T.ensure_schema(st)
        self.assertIn("raw", {r["name"] for r in st.rows("PRAGMA table_info(tg_posts)")})



class TestHot(unittest.TestCase):
    def test_the_top_stories(self):
        from datetime import datetime, timedelta, timezone
        now = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
        a = lambda k, imp, vi, h, t="", web=0: {"key": k, "web": web, "created": (now - timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M:%SZ"), "art": {"imp": imp, "vi": vi, "st": [{"t": t}]}}  # noqa: E731
        L = [a("dull", 3, 3, 1), a("big", 9, 9, 2, "NVDA"), a("same", 8, 9, 1, "NVDA"), a("old", 10, 10, 30), a("mine", 6, 8, 1, "TSLA", 2), a("op", 0, 0, 1, "", 3), a("ok", 7, 6, 1, "GM"), a("read", 6, 6, 1, "F")]
        self.assertEqual(W.hot(L, {}, now), ["big", "mine", "op"])
        self.assertEqual(W.hot(L, {"read": 90}, now)[:3], ["big", "read", "mine"])
        self.assertEqual(W.hot([], {}, now), [])

    def test_another_story_at_the_top_every_hour(self):
        from datetime import datetime, timedelta, timezone
        at = lambda h, m=0: datetime(2026, 12, 24, h, m, tzinfo=timezone.utc)  # noqa: E731
        n = lambda k, h, m, imp, vi: {"id": k, "ts": at(h, m).strftime("%Y-%m-%dT%H:%M:%S"), "art": {"imp": imp, "vi": vi}}  # noqa: E731
        L = [n("four", 14, 30, 9, 9), n("netflix", 17, 40, 7, 8), n("altman", 18, 20, 7, 8), n("palantir", 18, 35, 6, 7), {"id": "post", "ts": "2026-12-24T18:50:00"}]
        go = lambda st, now, L=L: W.lead(L, [], {}, st, now)  # noqa: E731
        s = go({}, at(15)); self.assertEqual(s["key"], "four")
        a = go(s, at(19, 1)); self.assertEqual(a["key"], "altman")                  # four hours old: gone, however big it was
        self.assertEqual(go(a, at(19, 55), L + [n("later", 19, 50, 10, 10)]), a)    # the same one for the whole hour
        b = go(a, at(20, 1)); self.assertEqual(b["key"], "netflix")                 # a stronger story, though an hour older
        c = go(b, at(21, 1)); self.assertEqual(c["key"], "palantir")
        d = go(c, at(22, 1)); self.assertEqual(d["key"], "palantir")                 # nothing new: the last one stays
        self.assertEqual(go(d, at(22, 20), L + [n("x", 22, 15, 5, 5)])["key"], "x")  # and leaves as soon as a story arrives
        self.assertEqual(go(d, at(23, 1))["key"], "")                                # it is old too: none, the day's report takes the place
        self.assertEqual(go(a, at(19, 30), [x for x in L if x["id"] != "altman"])["key"], "netflix")       # the owner hid it
        self.assertEqual(go({}, at(19), [])["key"], "")


if __name__ == "__main__":
    unittest.main()
