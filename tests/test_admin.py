"""The owner's control panel: what the bot does with his switches, his message, hidden articles, and the cost it counts."""
import json
import re
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from quantbot.monitor import admin as A, tgnews as T, writers as W
from quantbot.monitor.db import MonitorStore

CFG = SimpleNamespace(url="https://x.test", service_key="k", enabled=True)
NOW = datetime(2026, 12, 23, 10, 0, tzinfo=timezone.utc)


class Rest:
    def __init__(self, **tables):
        self.t, self.sent = tables, []

    def __call__(self, url, key, path, method="GET", data=None):
        if method != "GET":
            self.sent.append((path, data))
            if "state=" not in path and path.startswith("admin_push") and data.get("state") == "sending":
                self.t["admin_push"] = []
            return None
        return self.t.get(path.split("?")[0], [])


class TestAdmin(unittest.TestCase):
    def test_switches(self):
        st = MonitorStore(":memory:")
        self.assertEqual((A.setting(st, "briefs_live"), A.setting(st, "telegram"), A.setting(st, "articles_day")), (False, True, 20))
        rows = [{"key": "briefs_live", "value": True}, {"key": "articles_day", "value": 900}, {"key": "telegram", "value": "no"}, {"key": "x", "value": 1}]
        self.assertEqual(A.load(CFG, st, Rest(admin_settings=rows, hidden_articles=[{"key": "a/1"}])), {"briefs_live": True, "telegram": True, "articles_day": 60, "events_day": 20})
        self.assertEqual(A.hidden(st), {"a/1"})

    def test_telegram_off_and_hidden_articles(self):
        st = MonitorStore(":memory:")
        T.ensure_schema(st); W.ensure_schema(st)
        st.upsert("tg_posts", ["key", "ch", "ts", "headline", "summary", "keep"], [{"key": "c/1", "ch": "c", "ts": "2026-12-23T08:00:00", "headline": "פוסט", "summary": "", "keep": 1}])
        body = json.dumps({"h": "כתבה", "lead": "ל", "facts": ["א"] * 5, "at": "", "angle": "", "market": "", "st": [], "bw": "", "bs": [], "ag": ""})
        st.upsert("articles", ["key", "created", "day", "web", "writer", "importance", "headline", "src", "url", "tries", "body"],
                  [{"key": "fact/1.0", "created": "2026-12-23T09:00:00", "day": "2026-12-23", "web": 2, "writer": "tech", "importance": 5, "headline": "כתבה", "src": "", "url": "", "tries": 0, "body": body}])
        ids = lambda: [n["id"] for n in T.build_news_part(st)["news"]]  # noqa: E731
        self.assertEqual(ids(), ["fact/1.0", "c/1"])
        st.kv_set("settings", {"telegram": False})
        self.assertEqual(ids(), ["fact/1.0"])
        self.assertEqual(T.job_tgnews(st, fetch=lambda *a: 1 / 0), 0)                          # nothing is read
        st.kv_set("hidden_articles", ["fact/1.0"])
        self.assertEqual(ids(), [])
        p = A.panel(st, NOW)
        self.assertEqual((p["arts"][0]["hid"], p["today"]["fact"], p["arts"][0]["by"]), (True, 1, "נועה"))

    def test_the_message_goes_once_and_to_the_right_plans(self):
        rest = Rest(admin_push=[{"id": 4, "title": "ש", "body": "ב", "level": 1}], push_subs=[{"user_id": u, "sub": u} for u in ("free", "paid", "me", "gone")],
                    subscriptions=[{"user_id": "paid", "plan": "news", "status": "active", "current_period_end": "2099-01-01"}])
        got = []

        def send(sub, m, priv):
            got.append(sub)
            return 201
        self.assertEqual(A.broadcast(CFG, rest, send, lambda *a: {"me"}), 2)
        self.assertEqual(got, ["paid", "me"])
        self.assertEqual([d["state"] for _, d in rest.sent], ["sending", "sent"])                # taken before the first phone
        self.assertEqual(A.broadcast(CFG, rest, send, lambda *a: {"me"}), 0)

    def test_cost(self):
        st = MonitorStore(":memory:")
        A.save_cost(st, NOW)
        A.spent("claude-sonnet-5-5", {"input_tokens": 500_000, "output_tokens": 100_000}); A.spent("claude-haiku-5-5", None)
        self.assertAlmostEqual(A.save_cost(st, NOW), 2.0)
        A.spent("claude-sonnet-5-5", {"output_tokens": 50_000}); A.save_cost(st, NOW)
        p = A.panel(st, NOW)
        self.assertEqual((p["cost"][-1], p["month"], len(p["cost"])), (["2026-12-23", 2.5], 2.5, 14))

    def test_the_database_answers_only_the_owner(self):
        sql = (Path(__file__).parents[1] / "supabase/migrations/20261226000000_admin.sql").read_text()
        for f in re.findall(r"create or replace function.*?end \$\$;", sql, re.S):
            self.assertIn("if not is_owner() then raise exception", f)


if __name__ == "__main__":
    unittest.main()
