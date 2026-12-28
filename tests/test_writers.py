"""The AI news desks: every shown Telegram post becomes an article, the sites are read from 06:00, nothing unproven is published."""
import json
import os
import unittest
from datetime import datetime, timezone
from unittest import mock

from quantbot.monitor import news as T, sources as SO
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
    """Only official publications and the owner's own words become articles, and what came from anywhere else is deleted."""
    def setUp(self):
        self.st = MonitorStore(":memory:")
        W.ensure_schema(self.st)
        from quantbot.monitor import events
        events.ensure_schema(self.st)
        self.st.kv_set("releases2", {"hour": AT6.strftime("%Y-%m-%dT%H"), "items": []})
        for n, t in enumerate(("big", "small", "again")):
            self.st.db.execute("INSERT INTO co_events (accession, symbol, cik, filed, items, doc, status, t, x, url) VALUES (?,?,1,'2026-12-20','8.01','d.htm','show',?,?,?)",
                               (f"000{n}", "MU", t, SRC, f"https://www.sec.gov/Archives/{n}"))
        self.sorted, self.written = [], 0

    def http(self, u, *a):
        return json.dumps(COMMONS).encode() if "commons" in u else b""

    def call(self, prompt, tool, key, model, max_tokens=0):
        if tool["name"] == "desk":
            n = prompt.split("הידיעות:\n")[-1].strip().split("\n")
            self.sorted.append(len(n))
            return {"items": [{"i": i, "writer": "tech", "importance": 2 if "small" in l else 9, "viral": 2 if "small" in l else 8, "duplicate": "again" in l} for i, l in enumerate(n)]}
        if tool["name"] == "headline":
            return {"added": [], "headline": "x"}
        return {"i": 0} if tool["name"] == "pick" else draft()

    def run_at(self, now):
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-secret"}):
            return W.job_writers(self.st, http=self.http, call=self.call, now=now)

    def old(self, key, web, url, tries=0):
        self.st.db.execute("INSERT INTO articles (key, created, day, web, writer, importance, headline, src, url, tries, body) VALUES (?, '2026-12-20T10:00:00', '2026-12-20', ?, 'tech', 9, 'x', 's', ?, ?, ?)",
                           (key, web, url, tries, json.dumps({"h": "ישן", "lead": "ל", "facts": ["א"] * 8, "at": "", "angle": "", "market": "", "st": [], "bw": "", "bs": [], "ag": ""})))

    def test_only_what_is_worth_it_and_each_is_sorted_once(self):
        self.assertEqual(self.run_at(AT6), 1)                                 # 06:00: only the big one; the regular ones start at 07:00
        self.assertEqual(self.run_at(AT6.replace(minute=6)), 0)
        self.assertEqual(self.sorted, [3])
        x = next(x for x in T.build_news_part(self.st)["news"] if x["id"] == "sec/0000")
        self.assertEqual((x["id"], x["url"], x["src"]), ("sec/0000", "https://www.sec.gov/Archives/0", "דיווח החברה ל-SEC"))
        self.assertEqual(x["art"]["img"]["lic"], "CC BY-SA 4.0")
        self.assertNotIn("sk-secret", json.dumps(x))
        self.assertEqual(len(W.push_items(self.st, "2000")), 1)

    def test_failure_is_retried_then_given_up(self):
        good = self.call
        self.call = lambda p, tool, *a: good(p, tool, *a) if tool["name"] == "desk" else None
        for _ in range(5):
            self.assertEqual(self.run_at(AT6), 0)
        self.assertEqual(self.st.rows("SELECT tries FROM articles")[0]["tries"], W.TRIES)
        self.assertEqual(T.build_news_part(self.st)["news"], [])

    def test_the_daily_limit(self):
        for n in range(30):
            self.old(f"sec/x{n}", 1, "https://www.sec.gov/x")
        self.st.db.execute("UPDATE articles SET day='2026-12-21'")
        with mock.patch.object(SO, "releases", lambda *a: []):
            self.assertEqual(self.run_at(AT6), 0)                             # 30 before 15:00
            self.assertEqual(self.run_at(AT6.replace(hour=17)), 2)            # and more for Wall Street's hours

    def test_a_regular_story_every_half_hour_on_top_of_the_strong_ones(self):
        go = lambda hour, minute: [i["key"] for i in SO.waiting(self.st, 5, "k", self.call, self.http, None, AT6.replace(hour=hour, minute=minute))]  # noqa: E731
        with mock.patch.object(SO, "releases", lambda *a: []):
            self.assertEqual(go(10, 0), ["sec/0001", "sec/0000"])              # the regular one and the strong one together
            self.old("sec/0001", 1, "https://www.sec.gov/Archives/1")
            self.st.db.execute("UPDATE articles SET created=?", (AT6.replace(hour=10).isoformat(),))
            self.st.db.execute("INSERT INTO co_events (accession, symbol, cik, filed, items, doc, status, t, x, url) VALUES ('0009','MU',1,'2026-12-20','8.01','d.htm','show','small two','x','https://www.sec.gov/Archives/9')")
            self.assertEqual(go(10, 15), ["sec/0000"])                         # a strong one never waits
            self.assertEqual(go(10, 30), ["sec/0009", "sec/0000"])             # half an hour later: the next regular one, whatever else was written
            self.assertEqual(go(23, 30), ["sec/0000"])                         # not in the middle of the night

    def test_big_insider_purchases(self):
        self.st.db.execute("INSERT INTO companies (symbol, sector, cik, title) VALUES ('MU', 'x', 723125, 'Micron')")
        q = "INSERT INTO insider_txn (accession, idx, symbol, issuer_cik, owner_name, is_director, officer_title, txn_date, filing_date, code, acq_disp, shares, price, value, owned_after) VALUES (?,0,'MU','723125','DOE JOHN',1,'','2026-12-17','2026-12-18',?,'A',?,?,?,5000)"
        self.st.db.execute(q, ("0000723125-26-000001", "P", 6000, 100, 600000)); self.st.db.execute(q, ("0000723125-26-000002", "A", 9000, 0, 0))
        x = SO.insiders(self.st, AT6)
        self.assertEqual([(i["key"], SO.official(i["url"])) for i in x], [("ins/MU-2026-12-18", True)])
        self.st.db.execute("INSERT INTO holders13 VALUES ('0001', 'MU', 'SCHEDULE 13D', '2026-12-18', 'Fund X', 6.2, 1000000, 'https://www.sec.gov/a'), ('0002', 'MU', 'SCHEDULE 13G/A', '2026-12-18', 'Fund Y', 7, 1, 'https://www.sec.gov/b')")
        self.assertEqual([i["key"] for i in SO.owners(self.st, AT6)], ["own/0001"])
        self.assertIn("600,000", x[0]["text"])

    def test_a_long_weekend_does_not_empty_the_news(self):
        self.assertEqual(SO.since(datetime(2026, 12, 28, 9, tzinfo=timezone.utc)).date().isoformat(), "2026-12-21")      # Mon, Thu 24, Wed 23, Tue 22, Mon 21; Fri 25 is a holiday
        self.assertIn("20.12.2026", SO.waiting(self.st, 5, "k", self.call, self.http, None, AT6)[0]["text"])

    def test_purge(self):
        self.st.db.executescript("CREATE TABLE tg_posts (key TEXT, raw TEXT); INSERT INTO tg_posts VALUES ('Bizportal_il/1', 'text'), ('interactiveil/2', 'text')")
        self.old("Bizportal_il/1", 0, "https://t.me/Bizportal_il/1"); self.old("web/a", 1, "https://www.globes.co.il/x"); self.old("interactiveil/9", 0, "https://t.me/x", 3)
        self.old("web/b", 1, "https://www.sec.gov/news/x"); self.old("radar/c", 1, "https://www.federalreserve.gov/x"); self.old("fact/1.0", 2, ""); self.old("op/2", 3, "")
        shown = {x["id"] for x in T.build_news_part(self.st)["news"]}
        self.assertEqual(shown, {"web/b", "radar/c", "fact/1.0", "op/2"})     # not shown even before the purge
        self.assertEqual(SO.purge(self.st), 5)
        self.assertEqual({r["key"] for r in self.st.rows("SELECT key FROM articles")}, shown)
        self.assertEqual(self.st.rows("SELECT name FROM sqlite_master WHERE name LIKE 'tg_%'"), [])
        self.assertEqual(SO.purge(self.st), 0)

    def test_what_is_official(self):
        for u in ("https://www.sec.gov/x", "https://www.whitehouse.gov/a"):
            self.assertTrue(SO.official(u))
        for u in ("https://sec.gov.evil.com/x", "https://notsec.gov/x", "http://www.sec.gov/x", "https://t.me/x", "https://www.bizportal.co.il/", "", None):
            self.assertFalse(SO.official(u))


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
