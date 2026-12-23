"""The owner's facts: from his screen to an article, to the closing report and to the next morning's brief."""
import json
import os
import re
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from quantbot.monitor import cli, facts as F, morning as M, writers as W
from quantbot.monitor.db import MonitorStore
from tests.test_morning import CORE, EVENTS, FEED, GOOD, LONG, http

U = timezone.utc
CFG = SimpleNamespace(url="https://x.test", service_key="k")
NOW = datetime(2026, 12, 22, 18, 0, tzinfo=U)                        # Tuesday, 13:00 in New York
ROW = {"id": 7, "created_at": "2026-12-22T17:55:00+00:00", "body": "S&P הורידה את הדירוג של אנבידיה מ-AA ל-AA- עם תחזית שלילית", "src": "CNBC", "url": "https://www.cnbc.com/x", "syms": "nvda", "during": True, "state": "new"}


class Rest:
    def __init__(self, rows):
        self.rows, self.sent = rows, []

    def __call__(self, url, key, path, method="GET", data=None):
        if method != "GET":
            self.sent.append((path, data))
            return None
        return self.rows


def store():
    st = MonitorStore(":memory:")
    st.set_companies([{"symbol": "NVDA", "sector": "technology", "cik": 1, "title": "NVIDIA CORP"}])
    st.upsert("px_daily", ["symbol", "date", "close"], [{"symbol": "NVDA", "date": "2026-12-21", "close": 141.43}, {"symbol": "NVDA", "date": "2026-12-22", "close": 134.93}])
    return st


def article(**kw):
    return {"headline": "אנבידיה חטפה מכה מ-S&P", "lead": "הדירוג ירד לפי CNBC.", "facts": [f"משפט {'א' * n}." for n in range(1, 7)], "angle_title": "ז", "angle": "פרשנות.", "market": "השפעה.",
            "stocks": [], "bottleneck_what": "מימון", "bottleneck_stocks": [{"name": "x", "name_en": "x", "ticker": "", "direction": "up", "why": "y"}], "against": "z", "image_queries": [], **kw}


class TestFacts(unittest.TestCase):
    def test_when_it_happened(self):
        close = datetime(2026, 12, 22, 20, 59, tzinfo=U)
        self.assertEqual(F.happened(datetime(2026, 12, 23, 6, 0, tzinfo=U), True), close)               # typed the next morning in Israel
        self.assertEqual(F.happened(datetime(2026, 12, 22, 23, 0, tzinfo=U), True), close)
        self.assertEqual(F.happened(NOW, True), NOW)                                                    # during the session itself
        self.assertEqual(F.happened(datetime(2026, 12, 27, 9, 0, tzinfo=U), True), datetime(2026, 12, 24, 17, 59, tzinfo=U))      # Sunday, after Christmas and a half day
        self.assertEqual(F.happened(datetime(2026, 12, 23, 6, 0, tzinfo=U), False), datetime(2026, 12, 23, 6, 0, tzinfo=U))

    def job(self, st, answer):
        asked, opened = [], []

        def call(prompt, tool, key, model, *a):
            asked.append(prompt)
            return answer if tool["name"] == "article" else None
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "k"}):
            W.job_writers(st, call=call, http=lambda u, *a: opened.append(u) or b"", now=NOW, sites=False)
        return asked, opened

    def test_from_the_screen_to_the_news(self):
        st, rest = store(), Rest([ROW])
        self.assertEqual((F.sync(CFG, st, rest, NOW), F.sync(CFG, st, rest, NOW)), (1, 0))
        asked, opened = self.job(st, article())
        self.assertIn("134.93", asked[-1]); self.assertIn("-4.6%", asked[-1]); self.assertIn("ייחס את העובדה ל-CNBC", asked[-1])
        self.assertFalse([u for u in opened if "cnbc" in u])                                            # the link is never opened
        a = W.articles_for_news(st)[0]
        self.assertEqual((a["key"], a["src"], a["url"], a["art"]["h"]), ("fact/7", "CNBC", "https://www.cnbc.com/x", "אנבידיה חטפה מכה מ-S&P"))
        self.assertEqual((F.report(CFG, st, rest), F.report(CFG, st, rest)), (1, 0))
        self.assertEqual(rest.sent, [("owner_facts?id=eq.7", {"state": "done", "head": "אנבידיה חטפה מכה מ-S&P"})])
        self.assertEqual(F.waiting(st, NOW, 5), [])
        F.sync(CFG, st, Rest([]), NOW)                                                                   # deleted on the screen: the article goes too
        self.assertEqual((W.articles_for_news(st), st.rows("SELECT * FROM my_facts")), ([], []))

    def test_a_number_that_is_not_in_the_fact_is_not_published(self):
        st, rest = store(), Rest([ROW])
        F.sync(CFG, st, rest, NOW)
        for _ in range(3):
            self.job(st, article(headline="אנבידיה צפויה לאבד 777 מיליארד", lead="777."))
        self.assertEqual(W.articles_for_news(st), [])
        F.report(CFG, st, rest)
        self.assertEqual(rest.sent[-1][1]["state"], "fail")

    def test_the_facts_reach_the_closing_report_and_the_next_brief(self):
        st = store()
        F.sync(CFG, st, Rest([ROW]), NOW)
        core = {**CORE, "jobs": [{"job": "indices", "ok": 1, "finished": "2026-12-22T21:38:00Z"}]}
        core["econ"] = {"events": [{"id": "conf", "t": "2026-12-22T15:00:00Z", "he": "אמון הצרכנים", "imp": "high", "p": "90", "a": "88.7"}, *CORE["econ"]["events"]]}
        got = {**GOOD, "cause": 0, "yesterday": LONG + " אנבידיה ירדה אחרי ש-S&P הורידה את הדירוג, לפי CNBC."}

        def run(ed, now, core):
            asked = []

            def call(prompt, tool, *a):
                asked.append(prompt)
                return {"bad": []} if tool["name"] == "check" else got
            with mock.patch.object(M.official, "__defaults__", (M.WR._http, FEED)):
                return M.run_morning(st, core, EVENTS, call=call, http=http, now=now, key="k", ed=ed), asked
        self.assertEqual(run("closing", datetime(2026, 12, 22, 21, 10, tzinfo=U), core)[0], "not the hour")
        msg, asked = run("closing", datetime(2026, 12, 22, 21, 40, tzinfo=U), core)
        self.assertTrue(msg.startswith("written"), msg)
        self.assertIn("[0] עובדה מהעורך, לפי CNBC", asked[0]); self.assertIn("אמון הצרכנים: 88.7", asked[0]); self.assertNotIn("החוזים עכשיו", asked[0])
        b = st.kv_get("closing")
        self.assertEqual((b["h"], b["next"], b["session"], b["cause"]["src"]), ("סיום המסחר: נאסד״ק \u200e-1.2%, השבבים שוב במרכז", "מחר", "2026-12-22", "CNBC"))
        self.assertEqual([w["id"] for w in b["watch"]], ["pce", "homes"])
        self.assertEqual([f["s"] for f in b["focus"]][0], "NVDA")
        self.assertIn("already written", run("closing", datetime(2026, 12, 22, 22, 40, tzinfo=U), core)[0])
        msg, asked = run("morning", datetime(2026, 12, 23, 5, 50, tzinfo=U), CORE)
        self.assertTrue(msg.startswith("written"), msg)
        self.assertIn("עובדה מהעורך, לפי CNBC", asked[0])
        self.assertEqual(sorted(M.files(st)), ["owner/closing.json", "owner/morning.json"])

    def test_prices_are_read_again_after_the_close(self):
        at = lambda h, m: datetime(2026, 12, 22, h, m, tzinfo=U)  # noqa: E731
        self.assertTrue(cli.after_close(at(21, 35), at(21, 5)))
        self.assertFalse(cli.after_close(at(21, 40), at(21, 35)))
        self.assertFalse(cli.after_close(at(21, 25), at(20, 50)))

    def test_only_the_owner(self):
        sql = (Path(__file__).parents[1] / "supabase/migrations/20261225000000_owner_facts.sql").read_text()
        self.assertEqual(len(re.findall(r"public\.is_owner\(\)", sql)), 3)
        self.assertIn("revoke all on public.owner_facts from anon, authenticated", sql)


if __name__ == "__main__":
    unittest.main()
