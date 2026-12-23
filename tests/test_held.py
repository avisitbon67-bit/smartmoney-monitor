import unittest
from types import SimpleNamespace

from quantbot.monitor import held as H
from quantbot.monitor.db import MonitorStore
from quantbot.monitor.publish import BASE_KEYS

CFG = SimpleNamespace(url="u", service_key="k")


def user(*syms, **extra):
    return {"portfolio": {"h": {s: {"q": 2, "p": 10} for s in syms}, **extra}}


class TestHeld(unittest.TestCase):
    def test_nothing_until_there_are_enough_users(self):
        self.assertEqual(H.shares_of([user("NVDA")] * (H.MIN_USERS - 1)), {})
        self.assertEqual(H.shares_of([user("NVDA")] * H.MIN_USERS), {"NVDA": 100})

    def test_a_stock_few_people_hold_is_not_shown(self):
        rows = [user("NVDA")] * 60 + [user("RARE")] * (H.MIN_HOLDERS - 1) + [user("AMD")] * 16
        self.assertEqual(H.shares_of(rows), {"NVDA": 75, "AMD": 20})

    def test_only_real_holdings_count(self):
        demo = {"portfolio": {"h": {}, "demo": {"pos": {"TSLA": {"q": 5, "p": 1}}}}}
        broken = [{"portfolio": None}, {"portfolio": []}, {"portfolio": {"h": {"X": None, "Y": {"q": 0}}}}]
        self.assertEqual(H.shares_of([user("NVDA")] * 50 + [demo] * 50 + broken), {"NVDA": 100})

    def test_read_once_a_day_and_in_pages(self):
        store, asked, rows = MonitorStore(":memory:"), [], [user("NVDA")] * 1500

        def rest(url, key, path):
            asked.append(path)
            at = int(path.rsplit("=", 1)[1])
            return rows[at:at + H.PAGE]
        self.assertEqual(H.held(store, CFG, "2026-12-23", rest), {"NVDA": 100})
        self.assertEqual(H.held(store, CFG, "2026-12-23", rest), {"NVDA": 100})
        self.assertEqual(len(asked), 2)
        self.assertNotIn("user_id,", asked[0])
        H.held(store, CFG, "2026-12-24", rest)
        self.assertEqual(len(asked), 4)
        store.close()

    def test_every_plan_gets_it(self):
        self.assertIn("held", BASE_KEYS)


if __name__ == "__main__":
    unittest.main()
