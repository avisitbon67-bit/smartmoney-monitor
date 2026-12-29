"""ה-AI קונה: the model portfolio, the screens and the analysts' rows."""
import unittest
from datetime import date, timedelta

from quantbot.monitor import ideas


def sc(total, **kw):
    return {"total": total, "insider": kw.get("insider", 0.5), "options": kw.get("options", 0.4),
            "institutional": None, "fundamental": None, "technical": kw.get("technical", 0.3)}


class TestPortfolio(unittest.TestCase):
    def setUp(self):
        self.scores = {f"S{i}": sc(0.9 - i * 0.03) for i in range(15)}
        self.tech = {s: {"close": 100.0} for s in self.scores}

    def test_first_week_buys_ten_equal(self):
        st, made = ideas.rebalance_pf(None, self.scores, self.tech, 500.0, date(2026, 12, 21))
        self.assertEqual(len(st["hold"]), 10)
        self.assertEqual({m["side"] for m in made}, {"buy"})
        self.assertAlmostEqual(st["cash"], 0.0, places=6)
        self.assertEqual(set(st["hold"]), {f"S{i}" for i in range(10)})
        self.assertTrue(all(m["why"] for m in made))
        self.assertEqual(st["nav"][-1][1], 100000.0)

    def test_no_second_rebalance_same_week_but_stop_runs(self):
        st, _ = ideas.rebalance_pf(None, self.scores, self.tech, 500.0, date(2026, 12, 21))
        tech = dict(self.tech, S0={"close": 80.0})                    # -20%: the stop
        st, made = ideas.rebalance_pf(st, self.scores, tech, 500.0, date(2026, 12, 22))
        self.assertEqual([(m["s"], m["side"]) for m in made], [("S0", "sell")])
        self.assertAlmostEqual(made[0]["ret"], -0.2)
        self.assertEqual(len(st["hold"]), 9)                         # no buys mid-week

    def test_next_week_sells_dropped_and_refills(self):
        st, _ = ideas.rebalance_pf(None, self.scores, self.tech, 500.0, date(2026, 12, 21))
        scores = dict(self.scores, S1=sc(-0.5))
        st, made = ideas.rebalance_pf(st, scores, self.tech, 500.0, date(2026, 12, 28))
        self.assertIn(("S1", "sell"), [(m["s"], m["side"]) for m in made])
        self.assertEqual(len(st["hold"]), 10)
        self.assertNotIn("S1", st["hold"])

    def test_needs_two_smart_money_sources(self):
        scores = {"X": {"total": 0.99, "insider": 0.9, "technical": 0.9}}   # one smart source only
        st, made = ideas.rebalance_pf(None, scores, {"X": {"close": 10.0}}, None, date(2026, 12, 21))
        self.assertEqual(made, [])

    def test_weekend_does_not_rebalance(self):
        st, made = ideas.rebalance_pf(None, self.scores, self.tech, None, date(2026, 12, 26))   # Saturday
        self.assertEqual(made, [])

    def test_block_and_lite(self):
        class Store:
            def __init__(s):
                s.kv = {}
            def kv_get(s, k, d=None):
                return s.kv.get(k, d)
            def rows(s, *a):
                return []
            def closes(s, symbols=None, since=""):
                import pandas as pd
                return {x: pd.DataFrame({"close": [100.0, 110.0, 200.0]}, index=pd.to_datetime(["2026-12-21", "2026-12-22", "2026-12-29"])) for x in symbols}
            class db:
                @staticmethod
                def executescript(x):
                    pass
        store = Store()
        st, _ = ideas.rebalance_pf(None, self.scores, self.tech, 500.0, date(2026, 12, 21))
        st, _ = ideas.rebalance_pf(st, self.scores, {s: {"close": 110.0} for s in self.tech}, 510.0, date(2026, 12, 22))
        store.kv["ai_pf"] = st
        core = {"tech": self.tech, "companies": {s: {"title": s} for s in self.scores}, "scores": self.scores,
                "insider_summary": {}, "options": [], "today": "2026-12-29", "earnings_cal": {"S3": "2026-12-31"}}
        full, lite = ideas.ai_block(core, store)
        self.assertAlmostEqual(full["pf"]["ret"], 0.10, places=6)
        self.assertAlmostEqual(full["pf"]["spy_ret"], 0.02, places=6)
        self.assertNotIn("hold", lite["pf"])                         # the holdings are pro only
        self.assertTrue(all(len(s["rows"]) <= 2 for s in lite["screens"]))
        self.assertEqual(lite["earn"][0]["s"], "S3")
        self.assertEqual(full["pf"]["hold"][0]["last"], 110.0)       # the price of that day, not today's
        young, _ = ideas.ai_block({**core, "today": "2026-12-27"}, store)
        self.assertEqual((young["pf"]["start"], young["pf"]["hold"], young["pf"]["trades"], young["pf"]["nav"]), (None, [], [], []))

    def test_nothing_newer_than_a_week_is_published(self):
        """Every past day comes back exactly as it was, whatever was bought and sold since."""
        import json, random
        rnd, st, days, states = random.Random(3), None, [date(2026, 11, 2) + timedelta(days=i) for i in range(50)], {}
        for d in days:
            tech = {s: {"close": 100.0 * rnd.uniform(0.8, 1.2)} for s in self.scores}
            st, _ = ideas.rebalance_pf(st, {s: sc(rnd.uniform(-0.5, 0.9)) for s in self.scores}, tech, 500.0, d)
            states[d.isoformat()] = json.loads(json.dumps(st))
        self.assertGreater(len([t for t in st["trades"] if t["side"] == "sell"]), 10)
        for day, was in states.items():
            got = ideas.as_of(st, day)
            self.assertAlmostEqual(got["cash"], was["cash"], places=4)
            self.assertEqual({s: (h["since"], round(h["entry"], 6), round(h["sh"], 6), h["why"]) for s, h in got["hold"].items()},
                             {s: (h["since"], round(h["entry"], 6), round(h["sh"], 6), h["why"]) for s, h in was["hold"].items()})
            self.assertEqual((got["trades"], got["nav"]), (was["trades"], was["nav"]))


class TestHelpers(unittest.TestCase):
    def test_the_explained_weights_are_the_real_ones(self):
        from pathlib import Path
        from quantbot.monitor.scoring import WEIGHTS
        page = Path(ideas.__file__).with_name("dashboard.html").read_text(encoding="utf-8")
        for k, he in {"insider": "בעלי עניין", "technical": "טכני", "fundamental": "פונדמנטלי", "options": "אופציות חריגות", "institutional": "קרנות"}.items():
            self.assertIn(f"<b>{he}, {WEIGHTS[k]:.0%}:</b>", page)

    def test_tags_side(self):
        p = {"insider": 0.6, "institutional": -0.5, "technical": 0.1}
        self.assertEqual(ideas.tags_of(p, "buy"), ["בעלי עניין קונים"])
        self.assertEqual(ideas.tags_of(p, "sell"), ["קרנות מקטינות"])

    def test_screens(self):
        core = {"tech": {"A": {"from_high": -0.01, "trend": "up", "ret_3m": 0.3, "ret_1m": -0.12},
                         "B": {"from_high": -0.2, "trend": "up", "ret_3m": 0.1, "ret_1m": 0.0}},
                "scores": {"A": {"total": 0.4, "institutional": 0.3}, "B": {"total": 0.1}},
                "insider_summary": {"B": {"buy": 5e5, "net": 4e5}},
                "options": [{"symbol": "A", "net_premium": 1e6, "flagged_premium": 2e6}]}
        s = {x["k"]: [r["s"] for r in x["rows"]] for x in ideas.screens(core)}
        self.assertEqual(s["ins"], ["B"]); self.assertEqual(s["hi"], ["A"]); self.assertEqual(s["calls"], ["A"])
        self.assertEqual(s["dip"], ["A"]); self.assertEqual(s["top"], ["A", "B"])


if __name__ == "__main__":
    unittest.main()
