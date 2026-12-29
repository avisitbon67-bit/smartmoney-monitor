"""The articles' pictures: nothing on them that the article does not say."""
import json
import os
import re
import unittest
from pathlib import Path
from unittest import mock

from quantbot.monitor import graphics as G, writers as W
from quantbot.monitor.db import MonitorStore

TEXT = "דבון דיווחה על הכנסות של 7.8 מיליארד דולר, עלייה של 82.9%. היו״ר יפרוש באסיפת 2027. הוא הודיע על כך ב-26 בדצמבר 2026, אחרי 1,200 ימים. ההשקעה: 24 מיליון דולר."
BOX = [{"label": "הודיע לדירקטוריון", "value": "26 בדצמבר"}, {"label": "הכנסות ברבעון", "value": "7.8 מיליארד $"}, {"label": "לעומת הרבעון המקביל", "value": "עלייה של 82.9%"}]
spec = lambda **k: {"back": "oil", "title": "יו״ר דבון יפרוש", "big": "באסיפת 2027", "sub": "לא בגלל מחלוקת", "boxes": BOX, **k}  # noqa: E731
PLAIN = {"bg": "oil", "v": G.VERSION}
STATIC = Path(G.__file__).with_name("static")


class TestCheck(unittest.TestCase):
    def test_what_is_written_in_the_article_is_printed(self):
        g, bad = G.check(spec(), TEXT)
        self.assertEqual(bad, [])
        self.assertEqual((g["bg"], g["t"], g["n"], g["x"], len(g["b"])), ("oil", "יו״ר דבון יפרוש", "באסיפת 2027", "2027", 3))

    def test_only_the_background_is_left(self):
        for bad in (spec(big="8.7 מיליארד $"), spec(big="7.8 מיליון $"), spec(big="24%"), spec(title=""), spec(boxes=BOX[:2]), spec(title="א" * 40), spec(sub="↑ עלייה"), spec(sub="כדאי לקנות"), spec(sub="<b>מחלוקת</b>")):
            g, why = G.check(bad, TEXT)
            self.assertEqual(g, PLAIN, bad); self.assertTrue(why)
        self.assertIsNone(G.check(spec(back="logo"), TEXT)[0]); self.assertIsNone(G.check(None, TEXT)[0])

    def test_the_small_picture_has_one_clear_number(self):
        for v, x in (("כ-126 מיליון $", "$126M"), ("41% מתחת לשיא", "41%"), ("עד מיליארד $", "$1B"), ("1.92 טריליון $", "$1.92T"), ("933,000 מניות", "933,000"), ("26 בדצמבר", ""), ("15 ביולי 2025", ""), ("פרישה מתוכננת", "")):
            self.assertEqual(G.short(v), x, v)

    def test_source(self):
        self.assertNotIn("http", G.credit({"cr": "Inc42 https://inc42.com/x"}, "")); self.assertEqual(G.credit({}, "דיווח החברה ל-SEC"), "דיווח החברה ל-SEC")
        self.assertEqual(G.credit({"op": True}, "x"), "")

    def test_every_background_is_in_the_app(self):
        for b in G.BACKS:
            for s in ("", "-s"):
                self.assertTrue((STATIC / f"bg-{b}{s}.jpg").is_file(), b)
        page = Path(G.__file__).with_name("dashboard.html").read_text(encoding="utf-8")
        for f in re.findall(r"static/heebo-\d+\.woff2", page):
            self.assertTrue((STATIC.parent / f).is_file())


class TestMake(unittest.TestCase):
    def run_(self, *answers):
        left = list(answers)
        return G.make({"h": TEXT, "facts": []}, "k", lambda *a: left.pop(0), "SEC"), left

    def test_a_second_reading_before_it_is_printed(self):
        ok, no = {"wrong": []}, {"wrong": ["הפוך"]}
        self.assertEqual(self.run_(spec(), ok)[0]["c"], "SEC")
        self.assertEqual(self.run_(spec(), no, ok)[0]["t"], spec()["title"])            # the better model had no objection
        self.assertEqual(self.run_(spec(), no, no, spec(), no, no), (PLAIN, []))
        self.assertEqual(self.run_(spec(big="99%"), spec(), ok)[0]["n"], "באסיפת 2027")
        self.assertIsNone(self.run_(spec(), None)[0])


class TestJob(unittest.TestCase):
    def test_each_article_once_and_failures_stop(self):
        st = MonitorStore(":memory:"); W.ensure_schema(st)
        for n in range(3):
            st.db.execute("INSERT INTO articles (key, created, day, web, writer, importance, headline, src, url, tries, body) VALUES (?, ?, 'd', 2, 'money', 5, 'h', '', '', 0, ?)",
                          (f"fact/{n}.0", f"2026-12-28T1{n}:00:00", json.dumps({"h": TEXT, "lead": "", "facts": [], "img": {"u": "x"}, "g": {"s": "car", "v": 2}, "gt": 3})))
        calls = []
        def call(prompt, tool, key, model):
            calls.append(1)
            return None if len(calls) <= 2 else spec() if tool is G.TOOL else {"wrong": []}
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "k"}):
            self.assertEqual([G.job_graphics(st, call) for _ in range(3)], [2, 1, 0])
        a = json.loads(st.rows("SELECT body FROM articles WHERE key='fact/0.0'")[0]["body"])
        self.assertEqual((a["g"]["bg"], a["img"]), ("oil", None))

    def test_a_background_without_words_is_tried_three_times(self):
        st = MonitorStore(":memory:"); W.ensure_schema(st)
        st.db.execute("INSERT INTO articles (key, created, day, web, writer, importance, headline, src, url, tries, body) VALUES ('a', '2026-12-28T10:00:00', 'd', 2, 'money', 5, 'h', '', '', 0, ?)", (json.dumps({"h": TEXT, "facts": []}),))
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "k"}):
            self.assertEqual([G.job_graphics(st, lambda *a: spec(big="99%")) for _ in range(4)], [1, 1, 1, 0])


if __name__ == "__main__":
    unittest.main()
