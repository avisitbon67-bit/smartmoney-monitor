"""The articles' graphics: nothing on them that the article does not say."""
import json
import os
import unittest
from unittest import mock

from quantbot.monitor import graphics as G, writers as W
from quantbot.monitor.db import MonitorStore

TEXT = "המכס על רכב קנדי הוא 25%. טראמפ מאיים להעלות אותו ל-50% ב-1 בינואר 2027. ההכנסות היו 1.5 מיליארד דולר מול 900 מיליון דולר."
spec = lambda **k: {"scene": "car", "more": ["gate", "car", "logo"], "kind": "bars", "big": "50%", "sequence": True, "items": [{"icon": "car", "value": "25%"}, {"icon": "gate", "value": "50%"}], **k}  # noqa: E731
PLAIN = {"s": "car", "m": ["gate"], "k": "scene", "v": G.VERSION}


class TestCheck(unittest.TestCase):
    def test_columns_are_measured_by_the_code_and_have_no_words(self):
        g = G.check(spec(), TEXT)
        self.assertEqual([(i["v"], i["p"]) for i in g["i"]], [("25%", 50.0), ("50%", 100.0)])
        g = G.check(spec(big="", items=[{"icon": "coins", "value": "900 מיליון דולר"}, {"icon": "coins", "value": "1.5 מיליארד $"}]), TEXT)
        self.assertEqual([(i["v"], i["p"]) for i in g["i"]], [("$900M", 60.0), ("$1.5B", 100.0)])
        self.assertNotRegex(json.dumps(g, ensure_ascii=False), "[א-ת]")

    def test_only_the_drawings_are_left(self):
        for bad in (spec(big="60%"), spec(big="הרבה"), spec(items=[{"icon": "car", "value": "25%"}]), spec(kind="pie"), spec(items=[{"icon": "car", "value": "25%"}, {"icon": "gate", "value": "עולה"}]),
                    spec(items=[{"icon": "car", "value": "25%"}, {"icon": "coins", "value": "1.5 מיליארד $"}]), spec(kind="share", big="1.5"), spec(kind="steps"), spec(kind="number", big="")):
            self.assertEqual(G.check(bad, TEXT), PLAIN, bad)
        self.assertIsNone(G.check(spec(scene="logo"), TEXT)); self.assertIsNone(G.check(None, TEXT))

    def test_share(self):
        self.assertEqual(G.check(spec(kind="share", big="25%", items=[]), TEXT)["p"], 25)

    def test_every_drawing_exists_in_the_app(self):
        html = W.__file__.replace("writers.py", "dashboard.html")
        page = open(html, encoding="utf-8").read()
        for s in G.SCENES:
            self.assertRegex(page, rf"(?m)^{s}:'<")


class TestJob(unittest.TestCase):
    def test_each_article_once_and_failures_stop(self):
        st = MonitorStore(":memory:"); W.ensure_schema(st)
        for n in range(3):
            st.db.execute("INSERT INTO articles (key, created, day, web, writer, importance, headline, src, url, tries, body) VALUES (?, ?, 'd', 2, 'money', 5, 'h', '', '', 0, ?)",
                          (f"fact/{n}.0", f"2026-12-28T1{n}:00:00", json.dumps({"h": TEXT, "lead": "", "facts": [], "img": {"u": "x"}})))
        calls = []
        def call(prompt, tool, key, model):
            calls.append(1)
            return None if len(calls) <= 2 else spec()
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "k"}):
            self.assertEqual([G.job_graphics(st, call) for _ in range(3)], [2, 1, 0])
        a = json.loads(st.rows("SELECT body FROM articles WHERE key='fact/0.0'")[0]["body"])
        self.assertEqual((a["g"]["k"], a["img"]), ("bars", None))


if __name__ == "__main__":
    unittest.main()
