import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd

from quantbot.backtest import run_backtest
from quantbot.bot import Bot, LiveGateError, format_report
from quantbot.brokers import PaperBroker
from quantbot.data import CsvProvider, save_bars_csv
from quantbot.models import OrderResult, Snapshot
from quantbot.risk import RiskState
from quantbot.smartmoney import OverlayEngine
from quantbot.synthetic import make_bars

from .helpers import build_env

DAY = pd.Timedelta(days=1)


class FlakyBroker(PaperBroker):
    fail = False

    def submit(self, order):
        return OrderResult(False, "error", message="exchange said no") if self.fail else super().submit(order)


class SickBroker(PaperBroker):
    def snapshot(self):
        return Snapshot(self.name, 0.0, 0.0, {}, {}, False, "api down")


class RealMoney(PaperBroker):
    is_paper = False


class BotCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def env(self, **kw):
        self.cfg, self.bars, self.store, self.now = build_env(self.root, **kw)
        self.addCleanup(self.store.close)
        return self.cfg, self.store, self.now

    def positions(self, bot):
        return {v.name: dict(v.broker.snapshot().positions) for v in bot.venues}


class TestCycle(BotCase):
    def test_first_cycle_builds_a_long_short_book_split_over_two_venues(self):
        cfg, store, now = self.env()
        bot = Bot(cfg, store)
        rep = bot.run_cycle(now=now)
        self.assertGreater(len(rep["orders"]), 8)
        self.assertTrue(all(o["ok"] for o in rep["orders"]))
        pos = self.positions(bot)
        self.assertTrue(pos["broker_a"] and pos["broker_b"], "both venues must hold positions")
        self.assertTrue(any(q < 0 for q in pos["broker_a"].values()), "shorts live on the venue that allows them")
        self.assertFalse(any(q < 0 for q in pos["broker_b"].values()), "broker_b is long-only")
        universe = set(cfg.universe["equity"])
        self.assertTrue(all(s in universe for p in pos.values() for s in p))
        eq = {v.name: v.broker.snapshot().equity for v in bot.venues}
        px = {s: v for v_ in bot.venues for s, v in v_.broker.px.items()}
        gross = sum(abs(q) * px[s] for p in pos.values() for s, q in p.items()) / sum(eq.values())
        net = sum(q * px[s] for p in pos.values() for s, q in p.items()) / sum(eq.values())
        self.assertLessEqual(gross, cfg.portfolio.max_gross + 0.02)
        self.assertLessEqual(abs(net), cfg.portfolio.max_net + 0.02)
        self.assertGreater(sum(eq.values()), 200_000 * 0.995, "only trading costs may have been paid")
        long_a = sum(q * px[s] for s, q in pos["broker_a"].items() if q > 0) / eq["broker_a"]
        long_b = sum(q * px[s] for s, q in pos["broker_b"].items() if q > 0) / eq["broker_b"]
        self.assertAlmostEqual(long_a, long_b, delta=0.08, msg="longs are split in proportion to equity")
        self.assertEqual(store.db.execute("SELECT COUNT(*) FROM orders").fetchone()[0], len(rep["orders"]))
        self.assertIn("capital split", format_report(rep))

    def test_repeated_runs_do_not_double_trade(self):
        cfg, store, now = self.env()
        bot = Bot(cfg, store)
        bot.run_cycle(now=now)
        before = self.positions(bot)
        self.assertEqual(bot.run_cycle(now=now)["orders"], [])
        self.assertEqual(bot.run_cycle(now=now + DAY)["orders"], [], "no new bar -> nothing to do")
        self.assertEqual(self.positions(bot), before)
        # a fresh process (new Bot, same state files) behaves the same
        again = Bot(cfg, store)
        self.assertEqual(again.run_cycle(now=now + DAY)["orders"], [])
        self.assertEqual(self.positions(again), before)

    def test_dry_run_changes_nothing(self):
        cfg, store, now = self.env()
        bot = Bot(cfg, store)
        rep = bot.run_cycle(now=now, dry_run=True)
        self.assertTrue(rep["orders"] and all(o["status"] == "dry-run" for o in rep["orders"]))
        self.assertEqual(self.positions(bot), {"broker_a": {}, "broker_b": {}})
        self.assertIsNone(store.kv_get("risk_state"))
        self.assertIsNone(store.kv_get("strategy_state:equity"))
        self.assertEqual(store.db.execute("SELECT COUNT(*) FROM orders").fetchone()[0], 0)

    def test_a_still_forming_daily_bar_is_never_used(self):
        cfg, store, now = self.env()
        last = now.normalize() - DAY                                   # the last bar in the CSVs
        early = Bot(cfg, store).run_cycle(now=last + pd.Timedelta(hours=10), dry_run=True)
        late = Bot(cfg, store).run_cycle(now=last + pd.Timedelta(hours=22), dry_run=True)
        self.assertLess(pd.Timestamp(early["sleeves"]["equity"]["bar"]), last, "10:00 UTC: today's bar is still forming")
        self.assertEqual(pd.Timestamp(late["sleeves"]["equity"]["bar"]), last, "22:00 UTC: the bar is final")

    def test_stale_or_missing_data_skips_the_sleeve(self):
        cfg, store, now = self.env()
        rep = Bot(cfg, store).run_cycle(now=now + pd.Timedelta(days=30))
        self.assertEqual(rep["orders"], [])
        self.assertTrue(any("stale" in n or "skipped" in n for n in rep["notes"]))

    def test_unmanaged_positions_are_never_touched(self):
        cfg, store, now = self.env()
        bot = Bot(cfg, store)
        a = bot.venues[0].broker
        a.positions["OTHER"], a.px["OTHER"] = 10.0, 50.0
        bot.run_cycle(now=now)
        (Path(cfg.general.state_dir) / "KILL").write_text("stop")
        bot.run_cycle(now=now + DAY)
        self.assertEqual(self.positions(bot), {"broker_a": {"OTHER": 10.0}, "broker_b": {}})

    def test_capital_drift_suggests_manual_transfers_only(self):
        venues = [{"name": "broker_a", "kind": "paper", "asset_class": "equity", "weight": 0.6, "params": {"initial_cash": 90_000}},
                  {"name": "broker_b", "kind": "paper", "asset_class": "equity", "weight": 0.4, "params": {"initial_cash": 10_000}}]
        cfg, store, now = self.env(venues=venues)
        rep = Bot(cfg, store).run_cycle(now=now, dry_run=True)
        self.assertTrue(any("move 30,000 from broker_a to broker_b" in s and "manually" in s for s in rep["transfer_suggestions"]))
        self.assertIn("!", format_report(rep))

    def test_overlay_scores_are_logged(self):
        cfg, store, now = self.env(extra={"overlay": {"enabled": True}})
        rep = Bot(cfg, store, overlay=OverlayEngine(cfg, store)).run_cycle(now=now)
        self.assertGreater(len(rep["orders"]), 0)
        self.assertGreater(store.db.execute("SELECT COUNT(*) FROM overlay_daily").fetchone()[0], 0)

    def test_a_failing_overlay_does_not_stop_trading(self):
        class Boom:
            def scores(self, *a, **k):
                raise RuntimeError("vendor outage")
        cfg, store, now = self.env(extra={"overlay": {"enabled": True}})
        rep = Bot(cfg, store, overlay=Boom()).run_cycle(now=now)
        self.assertGreater(len(rep["orders"]), 0)
        self.assertTrue(any("overlay failed" in n for n in rep["notes"]))

    def test_unreadable_csv_is_reported_and_skipped(self):
        cfg, store, now = self.env()
        bad = Path(cfg.general.data_dir) / "equity" / "SYN002.csv"
        bad.write_text("x,y\n1,2\n")
        rep = Bot(cfg, store).run_cycle(now=now, dry_run=True)
        self.assertTrue(any("SYN002" in n and "stale/missing" in n for n in rep["notes"]))
        self.assertGreater(len(rep["orders"]), 0)


class TestSafety(BotCase):
    def test_trading_gates(self):
        cfg, store, now = self.env()
        real = lambda: {n: RealMoney(n, 100_000.0, cfg.costs) for n in ("broker_a", "broker_b")}   # noqa: E731
        with self.assertRaises(LiveGateError) as e:
            Bot(cfg, store, brokers=real())
        self.assertIn("REAL-MONEY", str(e.exception))
        cfg.general.mode = "live"
        with mock.patch.dict(os.environ, {"QUANTBOT_ALLOW_LIVE": "YES"}):
            with self.assertRaises(LiveGateError):
                Bot(cfg, store, brokers=real(), live_confirmed=True)             # live_enabled is still false
        cfg.general.live_enabled = True
        with mock.patch.dict(os.environ, {"QUANTBOT_ALLOW_LIVE": ""}):
            with self.assertRaises(LiveGateError):
                Bot(cfg, store, brokers=real(), live_confirmed=True)             # env gate missing
        with mock.patch.dict(os.environ, {"QUANTBOT_ALLOW_LIVE": "yes"}):
            with self.assertRaises(LiveGateError):
                Bot(cfg, store, brokers=real(), live_confirmed=True)             # must be exactly YES
        with mock.patch.dict(os.environ, {"QUANTBOT_ALLOW_LIVE": "YES"}):
            with self.assertRaises(LiveGateError):
                Bot(cfg, store, brokers=real(), live_confirmed=False)            # flag missing
            Bot(cfg, store, brokers=real(), live_confirmed=True)                 # all three gates -> allowed
        Bot(cfg, store)                                                          # live mode with paper venues: fine
        cfg.general.mode = "backtest"
        with self.assertRaises(LiveGateError):
            Bot(cfg, store)

    def test_kill_file_flattens_everything(self):
        cfg, store, now = self.env()
        bot = Bot(cfg, store)
        bot.run_cycle(now=now)
        self.assertTrue(any(self.positions(bot).values()))
        (Path(cfg.general.state_dir) / "KILL").write_text("now")
        rep = bot.run_cycle(now=now + DAY)
        self.assertEqual(self.positions(bot), {"broker_a": {}, "broker_b": {}})
        self.assertTrue(any("KILL" in n for n in rep["notes"]))
        self.assertTrue(rep["sleeves"]["equity"]["flatten"])
        again = bot.run_cycle(now=now + 2 * DAY, force_rebalance=True)
        self.assertEqual(again["orders"], [], "while the file exists nothing is opened")

    def test_kill_file_halt_mode_freezes_the_book(self):
        cfg, store, now = self.env()
        cfg.risk.kill_action = "halt"
        bot = Bot(cfg, store)
        bot.run_cycle(now=now)
        before = self.positions(bot)
        (Path(cfg.general.state_dir) / "KILL").write_text("now")
        self.assertEqual(bot.run_cycle(now=now + DAY, force_rebalance=True)["orders"], [])
        self.assertEqual(self.positions(bot), before)

    def test_hard_drawdown_flattens_stays_halted_and_needs_a_manual_resume(self):
        cfg, store, now = self.env()
        bot = Bot(cfg, store)
        bot.run_cycle(now=now)
        bot.venues[0].broker.cash -= 40_000                      # a 20% hole in total equity
        rep = bot.run_cycle(now=now + DAY, force_rebalance=True)
        self.assertGreaterEqual(rep["drawdown"], 0.12)
        self.assertTrue(any("hard drawdown" in n for n in rep["notes"]))
        self.assertEqual(self.positions(bot), {"broker_a": {}, "broker_b": {}})
        self.assertTrue(RiskState.from_json(store.kv_get("risk_state")).halted)
        for k in (2, 3, 30):                                      # even weeks later and with fresh signals: still flat
            r = bot.run_cycle(now=now + k * DAY, force_rebalance=True)
            self.assertEqual(r["orders"], [])
        self.assertTrue(Bot(cfg, store).rm.state.halted, "the halt survives a restart")
        bot.resume()
        rep = bot.run_cycle(now=now + 31 * DAY - 30 * DAY, force_rebalance=True)
        self.assertGreater(len(rep["orders"]), 0, "after an explicit resume the bot may trade again")

    def test_failed_orders_are_retried_without_advancing_state(self):
        cfg, store, now = self.env()
        flaky = FlakyBroker("broker_a", 120_000.0, cfg.costs, max_leverage=1.0, store=store)
        flaky.fail = True
        bot = Bot(cfg, store, brokers={"broker_a": flaky})
        rep = bot.run_cycle(now=now)
        self.assertTrue(any(not o["ok"] for o in rep["orders"]))
        self.assertTrue(any("order failed" in n for n in rep["notes"]))
        self.assertEqual(self.positions(bot)["broker_a"], {})
        self.assertGreater(len(self.positions(bot)["broker_b"]), 0)
        self.assertIsNone(store.kv_get("strategy_state:equity")["last_rebalance"], "state must not claim a rebalance happened")
        flaky.fail = False
        rep2 = bot.run_cycle(now=now)
        self.assertTrue(rep2["orders"] and {o["venue"] for o in rep2["orders"]} == {"broker_a"})
        self.assertGreater(len(self.positions(bot)["broker_a"]), 0)
        self.assertEqual(bot.run_cycle(now=now)["orders"], [])

    def test_unreachable_venue_means_no_new_risk_and_no_fake_drawdown(self):
        cfg, store, now = self.env()
        bot = Bot(cfg, store, brokers={"broker_b": SickBroker("broker_b", 80_000.0, cfg.costs)})
        rep = bot.run_cycle(now=now)
        self.assertEqual(rep["orders"], [], "no entries while a venue cannot be seen")
        self.assertTrue(any("unhealthy" in n for n in rep["notes"]))
        self.assertEqual(RiskState.from_json(store.kv_get("risk_state")).peak, 0.0,
                         "equity of the reachable venues alone must never feed the drawdown logic")

    def test_stop_day_closes_only_the_stopped_name(self):
        cfg, store, now = self.env()
        bot = Bot(cfg, store)
        rep1 = bot.run_cycle(now=now)
        victim = next(s for s, w in rep1["sleeves"]["equity"]["targets"].items() if w > 0)
        before = self.positions(bot)
        root = Path(cfg.general.data_dir) / "equity"
        df = CsvProvider(root).get_bars([victim])[victim]
        new_day = df.index[-1] + pd.offsets.BDay(1)
        row = df.iloc[[-1]].copy()
        row.index = [new_day]
        for c in ("open", "high", "low", "close"):
            row[c] = df["close"].iloc[-1] * 0.55                 # -45% gap
        out = pd.concat([df, row])
        out.index.name = "date"
        save_bars_csv({victim: out}, root)
        rep = bot.run_cycle(now=new_day + DAY)
        s = rep["sleeves"]["equity"]
        self.assertFalse(s["rebalance"])
        self.assertEqual(s["exits"], {victim: "stop"})
        self.assertTrue(rep["orders"] and all(o["symbol"] == victim and o["reduce_only"] for o in rep["orders"]))
        after = self.positions(bot)
        for name in before:
            self.assertNotIn(victim, after[name])
            self.assertEqual({k: v for k, v in before[name].items() if k != victim}, after[name])


class TestMultiAsset(BotCase):
    def test_equity_and_crypto_sleeves_use_their_own_venues(self):
        venues = [{"name": "stocks_a", "kind": "paper", "asset_class": "equity", "weight": 0.5},
                  {"name": "stocks_b", "kind": "paper", "asset_class": "equity", "weight": 0.2, "supports_short": False},
                  {"name": "perp", "kind": "paper", "asset_class": "crypto", "weight": 0.3, "max_leverage": 3.0}]
        cfg, store, now = self.env(venues=venues, extra={"strategy_crypto": {"min_adv_usd": 0.0}})
        last = self.bars[sorted(self.bars)[0]].index[-1]
        crypto = make_bars(n_symbols=10, n_days=900, seed=5, mode="trending", crypto=True,
                           start=str((last - pd.Timedelta(days=899)).date()))
        self.assertEqual(crypto[sorted(crypto)[0]].index[-1], last)
        save_bars_csv(crypto, Path(cfg.general.data_dir) / "crypto")
        cfg.universe["crypto"] = sorted(crypto)
        bot = Bot(cfg, store)
        rep = bot.run_cycle(now=now)
        self.assertEqual(set(rep["sleeves"]), {"equity", "crypto"})
        pos = self.positions(bot)
        eq_syms, cr_syms = set(self.bars), set(crypto)
        self.assertTrue(set(pos["perp"]) <= cr_syms and pos["perp"])
        self.assertTrue(all(set(pos[v]) <= eq_syms for v in ("stocks_a", "stocks_b")))
        self.assertFalse(any(q < 0 for q in pos["stocks_b"].values()))
        self.assertEqual(bot.run_cycle(now=now)["orders"], [])


class TestLiveBacktestParity(BotCase):
    """The same ``decide`` code runs in both, so a bar-by-bar replay of the runner must track the
    backtester (they differ only in fill price: next open vs. the decision bar's close)."""

    class Slice:
        def __init__(self, bars):
            self.bars, self.upto = bars, None

        def get_bars(self, symbols, start=None, end=None):
            return {s: self.bars[s].loc[:self.upto] for s in symbols if s in self.bars}

    def test_replay_tracks_the_backtest(self):
        cfg, store, now = self.env(n_symbols=20, n_days=1100, seed=21)
        cfg.venues = cfg.venues[:1]
        cfg.venues[0].weight, cfg.venues[0].max_share = 1.0, 1.0
        cfg.general.initial_equity = 100_000.0
        provider = self.Slice(self.bars)
        bot = Bot(cfg, store, providers={"equity": provider},
                  brokers={"broker_a": PaperBroker("broker_a", 100_000.0, cfg.costs, max_leverage=cfg.venues[0].max_leverage)})
        dates = list(self.bars[sorted(self.bars)[0]].index[-45:])
        live = []
        for d in dates:
            provider.upto = d
            rep = bot.run_cycle(now=d + DAY)
            live.append(rep["equity_total"])
        live = pd.Series(live, index=dates)
        bt = run_backtest(self.bars, cfg, start=dates[0], end=dates[-1], initial_equity=100_000.0).equity
        bt = bt.reindex(dates).ffill()
        r_live, r_bt = live.pct_change().dropna(), bt.pct_change().dropna()
        corr = float(np.corrcoef(r_live.values, r_bt.values)[0, 1])
        self.assertGreater(corr, 0.85, f"daily returns of runner and backtest must agree (corr={corr:.2f})")
        self.assertLess(abs(live.iloc[-1] / live.iloc[0] - bt.iloc[-1] / bt.iloc[0]), 0.04)


if __name__ == "__main__":
    unittest.main()
