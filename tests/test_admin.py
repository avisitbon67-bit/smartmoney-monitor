"""The owner's control panel: what the bot does with his switches, his message, hidden articles, and the cost it counts."""
import json
import re
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from quantbot.monitor import admin as A, community as CM, news as T, writers as W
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
        self.assertEqual((A.setting(st, "briefs_live"), A.setting(st, "articles_day")), (False, 50))
        rows = [{"key": "briefs_live", "value": True}, {"key": "articles_day", "value": 900}, {"key": "telegram", "value": "no"}, {"key": "x", "value": 1}]
        self.assertEqual(A.load(CFG, st, Rest(admin_settings=rows, hidden_articles=[{"key": "a/1"}])), {"briefs_live": True, "articles_day": 60, "events_day": 40, "brief_hours": 2, "paused": False})
        self.assertEqual(A.hidden(st), {"a/1"})

    def test_hidden_articles(self):
        st = MonitorStore(":memory:")
        W.ensure_schema(st)
        body = json.dumps({"h": "כתבה", "lead": "ל", "facts": ["א"] * 5, "at": "", "angle": "", "market": "", "st": [], "bw": "", "bs": [], "ag": ""})
        st.upsert("articles", ["key", "created", "day", "web", "writer", "importance", "headline", "src", "url", "tries", "body"],
                  [{"key": k, "created": f"2026-12-23T0{9 - w}:00:00", "day": "2026-12-23", "web": w, "writer": "tech", "importance": 5, "headline": "כתבה", "src": "", "url": u, "tries": 0, "body": body}
                   for k, w, u in (("fact/1.0", 2, ""), ("sec/1", 1, "https://www.sec.gov/x"))])
        ids = lambda: [n["id"] for n in T.build_news_part(st)["news"]]  # noqa: E731
        self.assertEqual(ids(), ["sec/1", "fact/1.0"])
        st.kv_set("hidden_articles", ["fact/1.0"])
        self.assertEqual(ids(), ["sec/1"])
        p = A.panel(st, NOW)
        self.assertEqual((p["arts"][1]["hid"], p["today"]["fact"], p["today"]["official"], p["arts"][1]["by"], p["arts"][0]["from"]), (True, 1, 1, "נועה", "official"))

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

    def test_an_offer_goes_only_to_who_asked_for_offers(self):
        yes = lambda i, u, m: {"id": i, "user_id": u, "marketing": m}  # noqa: E731
        subs = [{"user_id": u, "sub": u} for u in ("yes", "no", "changed", "never", "me")]
        rows = [yes(1, "yes", True), yes(2, "no", False), yes(3, "changed", True), yes(4, "changed", False)]
        out = {}
        for ad in (True, False):
            rest, got = Rest(admin_push=[{"id": 4, "title": "ש", "body": "ב", "level": 0, "ad": ad}], push_subs=subs, consents=rows), []
            A.broadcast(CFG, rest, lambda sub, m, priv: got.append((sub, m["title"], m["body"])) or 201, lambda *a: {"me"})
            out[ad] = got
        self.assertEqual([g[0] for g in out[True]], ["yes", "me"])
        self.assertTrue(all(t.startswith("פרסומת: ") and "Lord Investing" in b and "להסרה" in b for _, t, b in out[True]))
        self.assertEqual([g[0] for g in out[False]], ["yes", "no", "changed", "never", "me"])
        self.assertEqual({g[1:] for g in out[False]}, {("ש", "ב")})

    def test_the_consents_are_read_to_the_last_one(self):
        rows = [{"id": i, "user_id": f"u{i % 700}", "marketing": i > 1400} for i in range(1, 2101)]
        rest = lambda url, key, path: [r for r in rows if r["id"] > int(re.search(r"id=gt\.(\d+)", path)[1])][:1000]  # noqa: E731
        self.assertEqual(len(A.marketing(CFG, rest)), 700)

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
        fns = re.findall(r"create or replace function public\.(admin_\w+)(.*?)end \$\$;", sql, re.S)
        self.assertEqual(len(fns), 9)
        for name, body in fns:
            gate = "is_editor()" if name in ("admin_edit", "admin_support", "admin_reply") else "is_owner()"
            self.assertIn(f"if not {gate} then raise exception", body, name)

    def test_a_message_for_later_waits(self):
        m = {"title": "ש", "body": "ב", "level": 0}
        rows = [{"id": 1, **m, "send_at": "2026-12-23T12:00:00+00:00"}, {"id": 2, **m, "send_at": "2026-12-23T09:00:00+00:00"}, {"id": 3, **m, "send_at": None}]
        ids = lambda hold: [p.split("eq.")[1] for p, d in run(hold).sent if d["state"] == "sent"]  # noqa: E731

        def run(hold):
            rest = Rest(admin_push=list(rows))
            A.broadcast(CFG, rest, None, lambda *a: set(), now=NOW, hold=hold)
            return rest
        self.assertEqual((ids(False), ids(True)), (["2", "3"], ["3"]))

    def test_stop_button(self):
        from quantbot.monitor.server import Scheduler
        st = MonitorStore(":memory:")
        st.kv_set("settings", {"paused": True})
        sched = Scheduler.__new__(Scheduler)
        for j in A.WRITING:
            sched.run_job(st, j)                                                                 # returns before it touches anything
        self.assertEqual(st.jobs(), [])

    def test_the_desks(self):
        base = dict(W.WRITERS)
        try:
            A.desks({"tech": {"name": "גל", "f": False, "mind": ""}, "money": {"off": True}, "nobody": {"name": "x"}})
            self.assertEqual((W.WRITERS["tech"][0], W.WRITERS["tech"][2]), ("גל", base["tech"][2]))
            self.assertNotIn("tech", CM.WOMEN)
            self.assertEqual((W.working("money"), W.working("tech")), ("macro", "tech"))
            A.desks({k: {"off": True} for k in base})
            self.assertEqual(W.working("tech"), "tech")                                          # never all of them
        finally:
            A.desks({})
        self.assertEqual((W.WRITERS, W.OFF, "tech" in CM.WOMEN), (base, set(), True))
        st = MonitorStore(":memory:")
        st.kv_set("desks", {"tech": {"img": "data:image/jpeg;base64,AAAA"}, "money": {"img": "https://x/y.jpg"}, "macro": {"img": 'data:image/png;base64,A" onload="x'}})
        self.assertEqual(list(A.pictures(st)), ["tech"])

    def art(self, st):
        W.ensure_schema(st)
        body = {"h": "כותרת", "lead": "ל", "facts": ["המניה ירדה 5%."], "at": "ז", "angle": "א", "market": "מ", "st": [], "bw": "", "bs": [], "ag": "ג", "img": None}
        st.upsert("articles", ["key", "created", "day", "web", "writer", "importance", "headline", "src", "url", "tries", "body"],
                  [{"key": "op/1", "created": "2026-12-23T09:00:00", "day": "2026-12-23", "web": 3, "writer": "tech", "importance": 5, "headline": "כותרת", "src": "", "url": "", "tries": 0, "body": json.dumps(body)}])
        return lambda: (st.rows("SELECT headline, body FROM articles")[0]["headline"], json.loads(st.rows("SELECT body FROM articles")[0]["body"]))

    def test_correcting_an_article(self):
        st = MonitorStore(":memory:")
        now = self.art(st)
        go = lambda e, call=None: (rest := Rest(article_edits=[{"key": "op/1", "patch": None, "redo": None, **e}]), A.edits(CFG, st, rest, call, "k", NOW), rest.sent)[2]  # noqa: E731
        self.assertEqual(go({"patch": {"h": "חדשה", "facts": ["עובדה", " "], "evil": "x"}})[0][1]["state"], "done")
        self.assertEqual((now()[0], now()[1]["facts"], now()[1]["ag"], "evil" in now()[1], now()[1]["ed"]), ("חדשה", ["עובדה"], "ג", False, "2026-12-23T10:00:00Z"))
        sent = go({"patch": {"h": "כדאי לקנות את המניה"}})
        self.assertEqual((sent[0][1]["state"], now()[0]), ("refused", "חדשה"))
        good = {"h": "שלישית", "lead": "ל", "facts": ["ירדה 5%."], "at": "ז", "angle": "א", "market": "מ", "ag": "ג"}
        go({"redo": "קצר יותר"}, lambda *a: good)
        self.assertEqual(now()[0], "שלישית")
        bad = go({"redo": "קצר יותר"}, lambda *a: {**good, "h": "ירדה 77%"})                      # a number nobody wrote
        self.assertEqual((bad[0][1]["state"], now()[0]), ("refused", "שלישית"))
        self.assertEqual(go({"redo": "קצר"}, lambda *a: None), [])                               # the AI is away: it waits
        go({})
        self.assertEqual((now()[0], "ed" in now()[1]), ("כותרת", False))                          # back to the first version
        self.assertIn("eq.op%2F1", go({"patch": {"lead": "x"}})[0][0])

    def test_alarms_open_once_and_close(self):
        st, got = MonitorStore(":memory:"), []
        send = lambda sub, m, p: got.append((sub, m["body"])) or 201  # noqa: E731
        rest = Rest(admin_alarms=[], push_subs=[{"user_id": "me", "sub": "me"}, {"user_id": "other", "sub": "other"}])
        go = lambda: A.alarms(CFG, st, rest, send, lambda *a: {"me"})  # noqa: E731

        def fail(at, ok=0):
            st.db.execute("INSERT OR REPLACE INTO job_runs (job, started, finished, ok, message) VALUES ('options', ?, ?, ?, '')", (at, at, ok))
        fail("1"); self.assertEqual((go(), go()), ([], []))                                       # the same failure seen twice is one failure
        fail("2"); self.assertEqual(go(), ["job:options"])
        self.assertEqual(len(got), 1); self.assertEqual(got[0][0], "me"); self.assertIn("אופציות", got[0][1])
        rest.t["admin_alarms"] = [{"id": 7, "key": "job:options", "text": ""}, {"id": 8, "key": "ai", "text": ""}]
        fail("3"); self.assertEqual(go(), []); self.assertEqual(len(got), 1)
        rest.sent.clear(); fail("4", 1); go()
        self.assertEqual([p for p, _ in rest.sent], ["admin_alarms?id=eq.7"])                     # no AI call in the run: its alarm stays
        A.silent(True); rest.t["admin_alarms"] = []
        self.assertEqual(go(), ["ai"]); self.assertIn("קרדיט", got[-1][1])
        A.spent("sonnet", {}); rest.t["admin_alarms"] = [{"id": 8, "key": "ai", "text": ""}]; rest.sent.clear(); go()
        self.assertEqual([p for p, _ in rest.sent], ["admin_alarms?id=eq.8"])

    def test_watchdog(self):
        got = []
        rest = Rest(admin_alarms=[], push_subs=[{"user_id": "me", "sub": "me"}])
        go = lambda m: A.watchdog(CFG, rest, lambda s, m, p: got.append(m["title"]) or 201, lambda *a: {"me"}, lambda c: NOW - timedelta(minutes=m), NOW)  # noqa: E731
        self.assertEqual((go(20), go(75), got), ("running", "stopped, told now", ["הבוט נעצר"]))
        rest.t["admin_alarms"] = [{"id": 1}]
        self.assertEqual((go(105), len(got)), ("stopped, already told", 1))

    def test_members_messages(self):
        got = []

        def rest(url, key, path, method="GET", data=None):
            if method != "GET":
                return None
            return [{"user_id": u, "sub": u} for u in ("me", "dana", "x")] if path.startswith("push_subs") else [{"id": 1, "kind": "cancel"}] if "eq.new" in path else [{"id": 2, "user_id": "dana", "answer": "טופל"}]
        self.assertEqual(A.mail(CFG, rest, lambda s, m, p: got.append((s, m["body"])) or 201, lambda *a: {"me"}), (1, 1))
        self.assertEqual(got, [("me", "מנוי ביקש לבטל את המנוי"), ("dana", "טופל")])

    def test_a_helper_does_not_get_the_money(self):
        st = MonitorStore(":memory:")
        self.art(st)
        p = A.panel(st, NOW)
        self.assertEqual((p["arts"][0]["x"]["facts"], p["titles"], p["desks"]["tech"]["n"]), (["המניה ירדה 5%."], {"op/1": "כותרת"}, 1))
        self.assertEqual(set(A.editor_panel(p)), {"at", "arts", "today", "briefs"})


if __name__ == "__main__":
    unittest.main()
