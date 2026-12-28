"""The articles' graphics: nothing on them that the article does not say."""
import json
import os
import unittest
from unittest import mock

from quantbot.monitor import graphics as G, writers as W
from quantbot.monitor.db import MonitorStore

TEXT = "המכס על רכב קנדי הוא 25%. טראמפ מאיים להעלות אותו ל-50% ב-1 בינואר 2027. ההכנסות היו 1.5 מיליארד דולר מול 900 מיליון דולר."
spec = lambda **k: {"scene": "car", "kind": "bars", "title": "המכס על רכב קנדי", "big": "50%", "items": [{"label": "היום", "value": "25%"}, {"label": "לפי האיום", "value": "50%"}], **k}  # noqa: E731


class TestCheck(unittest.TestCase):
    def test_bars_are_measured_by_the_code(self):
        g = G.check(spec(), TEXT)
        self.assertEqual([i["p"] for i in g["i"]], [50.0, 100.0])
        g = G.check(spec(big="", items=[{"label": "קודם", "value": "900 מיליון $"}, {"label": "עכשיו", "value": "1.5 מיליארד $"}]), TEXT)
        self.assertEqual([i["p"] for i in g["i"]], [60.0, 100.0])

    def test_only_the_drawing_is_left(self):
        for bad in (spec(big="60%"), spec(title="הזדמנות ברכב"), spec(title="<b>25%"), spec(items=[{"label": "היום", "value": "25%"}]), spec(kind="pie"),
                    spec(items=[{"label": "היום", "value": "25%"}, {"label": "הכנסות", "value": "1.5 מיליארד $"}]), spec(kind="share", big="1.5"), spec(kind="steps"), spec(kind="number", big="")):
            self.assertEqual(G.check(bad, TEXT), {"s": "car", "k": "scene", "v": G.VERSION}, bad)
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
