import unittest

import numpy as np

from quantbot.brokers import PaperBroker
from quantbot.config import CostCfg, VenueCfg
from quantbot.models import Side, Snapshot
from quantbot.venues import VenueAllocator, VenueRuntime, make_orders, route_targets


def rt(name, equity, positions=None, pending=None, healthy=True, **kw):
    cfg = VenueCfg(name=name, **kw)
    snap = Snapshot(name, equity, equity, dict(positions or {}), dict(pending or {}))
    return VenueRuntime(cfg, PaperBroker(name, equity, CostCfg()), snap, healthy)


class TestAllocator(unittest.TestCase):
    def test_shares_follow_weights_and_sum_to_one(self):
        a = VenueAllocator([VenueCfg(name="a", weight=3), VenueCfg(name="b", weight=1)])
        s = a.shares()
        self.assertAlmostEqual(sum(s.values()), 1.0)
        self.assertAlmostEqual(s["a"], 0.75)

    def test_counterparty_cap_is_respected_and_redistributed(self):
        a = VenueAllocator([VenueCfg(name="a", weight=8, max_share=0.5), VenueCfg(name="b", weight=1),
                            VenueCfg(name="c", weight=1)])
        s = a.shares()
        self.assertAlmostEqual(sum(s.values()), 1.0)
        self.assertAlmostEqual(s["a"], 0.5)
        self.assertAlmostEqual(s["b"], 0.25)

    def test_min_share_floor(self):
        a = VenueAllocator([VenueCfg(name="a", weight=100), VenueCfg(name="b", weight=1, min_share=0.2)])
        s = a.shares()
        self.assertGreaterEqual(s["b"], 0.2 - 1e-12)
        self.assertAlmostEqual(sum(s.values()), 1.0)

    def test_unhealthy_and_disabled_venues_get_nothing(self):
        a = VenueAllocator([VenueCfg(name="a"), VenueCfg(name="b"), VenueCfg(name="c", enabled=False)])
        s = a.shares({"a": False})
        self.assertEqual(set(s), {"b"})
        self.assertAlmostEqual(s["b"], 1.0)
        self.assertEqual(VenueAllocator([VenueCfg(name="a")]).shares({"a": False}), {})

    def test_drift_suggests_transfers_but_never_moves_money(self):
        a = VenueAllocator([VenueCfg(name="a", weight=0.6), VenueCfg(name="b", weight=0.4)])
        rep = a.drift({"a": 90_000.0, "b": 10_000.0}, tolerance=0.05)
        self.assertAlmostEqual(rep.total, 100_000.0)
        self.assertEqual(len(rep.transfers), 1)
        t = rep.transfers[0]
        self.assertEqual((t.src, t.dst), ("a", "b"))
        self.assertAlmostEqual(t.amount, 30_000.0, places=2)
        self.assertEqual(a.drift({"a": 61_000.0, "b": 39_000.0}, tolerance=0.05).transfers, [])
        self.assertFalse(hasattr(a, "transfer"), "the allocator only reports; it has no way to move funds")


class TestRouting(unittest.TestCase):
    PX = {"AAA": 100.0, "BBB": 50.0, "SHORTME": 20.0, "LONGME": 25.0}

    def test_equal_split_by_equity(self):
        vs = [rt("a", 60_000), rt("b", 40_000)]
        out, notes = route_targets({"AAA": 0.10}, 100_000.0, vs, self.PX, "equity")
        self.assertEqual(notes, [])
        self.assertAlmostEqual(out["a"]["AAA"], 60.0)
        self.assertAlmostEqual(out["b"]["AAA"], 40.0)

    def test_shorts_only_go_to_venues_that_allow_them(self):
        vs = [rt("a", 50_000), rt("b", 50_000, supports_short=False)]
        out, _ = route_targets({"BBB": -0.10, "AAA": 0.10}, 100_000.0, vs, self.PX, "equity")
        self.assertAlmostEqual(out["a"]["BBB"], -10_000 / 50.0)
        self.assertNotIn("BBB", out["b"])
        self.assertAlmostEqual(out["a"]["AAA"] + out["b"]["AAA"], 100.0)

    def test_no_eligible_venue_is_reported(self):
        vs = [rt("b", 50_000, supports_short=False)]
        out, notes = route_targets({"BBB": -0.10}, 50_000.0, vs, self.PX, "equity")
        self.assertEqual(out["b"], {})
        self.assertTrue(any("no eligible venue" in n for n in notes))

    def test_per_venue_symbol_whitelist(self):
        vs = [rt("a", 50_000, symbols=["AAA"]), rt("b", 50_000)]
        out, _ = route_targets({"BBB": 0.2}, 100_000.0, vs, self.PX, "equity")
        self.assertNotIn("BBB", out["a"])
        self.assertAlmostEqual(out["b"]["BBB"], 20_000 / 50.0)

    def test_leverage_capacity_with_spillover_and_shortfall(self):
        # a: shorts allowed, b: long-only; both 50k at 1x. Targets: +40k LONGME, -40k SHORTME.
        vs = [rt("a", 50_000), rt("b", 50_000, supports_short=False)]
        out, notes = route_targets({"LONGME": 0.40, "SHORTME": -0.40}, 100_000.0, vs, self.PX, "equity")
        for name in ("a", "b"):
            gross = sum(abs(q) * self.PX[s] for s, q in out[name].items())
            self.assertLessEqual(gross, 50_000 * 1.0 + 30.0, f"{name} exceeds its leverage capacity")
        long_total = sum(out[n].get("LONGME", 0) * self.PX["LONGME"] for n in out)
        self.assertAlmostEqual(long_total, 40_000, delta=50)          # long overflow found room at b
        short_total = -sum(out[n].get("SHORTME", 0) * self.PX["SHORTME"] for n in out)
        self.assertLess(short_total, 40_000)                          # the short could not be fully placed
        self.assertTrue(any("capacity shortfall on SHORTME" in n for n in notes))

    def test_leverage_two_allows_more_gross(self):
        vs = [rt("a", 50_000, max_leverage=2.0), rt("b", 50_000, max_leverage=2.0)]
        out, notes = route_targets({"AAA": 0.8, "BBB": -0.8}, 100_000.0, vs, self.PX, "equity")
        self.assertEqual(notes, [])
        gross = sum(abs(q) * self.PX[s] for n in out for s, q in out[n].items())
        self.assertAlmostEqual(gross, 160_000, delta=100)

    def test_unhealthy_or_wrong_asset_class_venues_are_skipped(self):
        vs = [rt("a", 50_000, healthy=False), rt("c", 50_000, asset_class="crypto"), rt("b", 50_000)]
        out, _ = route_targets({"AAA": 0.1}, 50_000.0, vs, self.PX, "equity")
        self.assertEqual(set(out), {"b"})

    def test_whole_shares_when_not_fractional(self):
        vs = [rt("a", 50_000, fractional=False), rt("b", 50_000, fractional=True)]
        out, _ = route_targets({"AAA": 0.0777}, 100_000.0, vs, self.PX, "equity")
        self.assertEqual(out["a"]["AAA"], float(int(out["a"]["AAA"])))
        self.assertNotEqual(out["b"]["AAA"], float(int(out["b"]["AAA"])))

    def test_missing_price_is_reported_not_guessed(self):
        out, notes = route_targets({"ZZZ": 0.1}, 100_000.0, [rt("a", 100_000)], {}, "equity")
        self.assertEqual(out["a"], {})
        self.assertTrue(any("no price" in n for n in notes))


class TestMakeOrders(unittest.TestCase):
    PX = {"AAA": 100.0, "BBB": 50.0, "OTHER": 10.0}

    def orders(self, v, tq, managed=("AAA", "BBB"), band=0.01, **kw):
        return make_orders(v, tq, set(managed), self.PX, band, "2024-06-14", **kw)

    def test_buys_to_target_and_is_idempotent_with_pending(self):
        v = rt("a", 100_000, fractional=False)
        o, _ = self.orders(v, {"AAA": 50.0})
        self.assertEqual([(x.symbol, x.side, x.qty) for x in o], [("AAA", Side.BUY, 50.0)])
        v2 = rt("a", 100_000, pending={"AAA": 50.0}, fractional=False)       # the same order is already open
        self.assertEqual(self.orders(v2, {"AAA": 50.0})[0], [])
        v3 = rt("a", 100_000, positions={"AAA": 50.0}, fractional=False)     # or already filled
        self.assertEqual(self.orders(v3, {"AAA": 50.0})[0], [])

    def test_sign_flip_closes_first_with_reduce_only(self):
        v = rt("a", 100_000, positions={"AAA": 30.0})
        o, notes = self.orders(v, {"AAA": -20.0})
        self.assertEqual(len(o), 1)
        self.assertEqual((o[0].side, o[0].qty, o[0].reduce_only), (Side.SELL, 30.0, True))
        self.assertTrue(any("flips sign" in n for n in notes))

    def test_unmanaged_symbols_are_never_touched(self):
        v = rt("a", 100_000, positions={"OTHER": 500.0, "AAA": 10.0})
        o, _ = self.orders(v, {})
        self.assertEqual([x.symbol for x in o], ["AAA"])

    def test_band_prevents_churn_but_not_new_or_closing_trades(self):
        v = rt("a", 100_000, positions={"AAA": 100.0})                     # 10k position
        self.assertEqual(self.orders(v, {"AAA": 101.0}, band=0.01)[0], [])  # 100 USD diff < 1% of equity
        self.assertEqual(len(self.orders(v, {"AAA": 130.0}, band=0.01)[0]), 1)
        self.assertEqual(len(self.orders(v, {}, band=0.01)[0]), 1)           # closing always allowed

    def test_flatten_and_min_notional(self):
        v = rt("a", 100_000, positions={"AAA": 10.0, "BBB": 0.05})
        o, _ = self.orders(v, {"AAA": 10.0}, flatten=True)
        self.assertEqual({x.symbol for x in o}, {"AAA"})                    # BBB is 2.5 USD < min_notional 10
        self.assertTrue(all(x.side is Side.SELL and x.reduce_only for x in o))

    def test_client_ids_are_deterministic_and_short(self):
        v = rt("a", 100_000)
        a = self.orders(v, {"AAA": 5.0})[0][0].client_id
        b = self.orders(v, {"AAA": 5.0})[0][0].client_id
        self.assertEqual(a, b)
        self.assertLessEqual(len(a), 32)
        self.assertNotEqual(a, make_orders(v, {"AAA": 6.0}, {"AAA"}, self.PX, 0.01, "2024-06-14")[0][0].client_id)

    def test_no_price_means_no_order(self):
        v = rt("a", 100_000, positions={"ZZZ": 5.0})
        o, notes = make_orders(v, {}, {"ZZZ"}, {}, 0.01, "2024-06-14")
        self.assertEqual(o, [])
        self.assertTrue(any("no price" in n for n in notes))


if __name__ == "__main__":
    unittest.main()
