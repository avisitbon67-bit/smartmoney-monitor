import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

from quantbot.config import Config, OverlayCfg, RiskCfg, VenueCfg, from_dict, validate
from quantbot.metrics import dsr, perf_metrics, psr
from quantbot.models import Order, OverlayScore, Side, Snapshot
from quantbot.portfolio import Holding, StrategyState, avg_corr, decide, port_vol
from quantbot.risk import RiskManager, check_orders, kill_requested
from quantbot.signals import build_panel
from quantbot.synthetic import make_bars

from .helpers import writable_panel


def _panel(seed=5, n=700, k=20):
    cfg = Config()
    bars = make_bars(n_symbols=k, n_days=n, seed=seed)
    p = writable_panel(build_panel(bars, cfg.strategy))
    return cfg, bars, p


class TestConfig(unittest.TestCase):
    def test_defaults_validate(self):
        self.assertEqual(validate(Config()), [])

    def test_unknown_key_rejected(self):
        with self.assertRaises(ValueError):
            from_dict({"portfolio": {"max_gros": 1.5}})

    def test_wrong_type_rejected(self):
        with self.assertRaises(ValueError):
            from_dict({"portfolio": {"max_gross": "1.5"}})
        with self.assertRaises(ValueError):
            from_dict({"general": {"live_enabled": "yes"}})

    def test_dangerous_values_rejected(self):
        cfg = Config()
        cfg.portfolio.max_gross = 5.0
        with self.assertRaises(ValueError):
            validate(cfg)
        cfg = Config()
        cfg.risk.dd_soft, cfg.risk.dd_hard = 0.2, 0.1
        with self.assertRaises(ValueError):
            validate(cfg)
        cfg = Config()
        cfg.venues = [VenueCfg(name="a"), VenueCfg(name="a")]
        with self.assertRaises(ValueError):
            validate(cfg)

    def test_int_float_coercion_and_nested(self):
        cfg = from_dict({"portfolio": {"target_vol": 1 / 10}, "strategy": {"trend_windows": [20, 60]},
                         "overlay": {"enabled": True, "insider": {"lookback_days": 30}}})
        self.assertEqual(cfg.strategy.trend_windows, (20, 60))
        self.assertEqual(cfg.overlay.insider.lookback_days, 30)

    def test_crypto_strategy_defaults(self):
        self.assertEqual(Config().strategy_for("crypto").ann_factor, 365)
        self.assertEqual(Config().strategy_for("equity").ann_factor, 252)


class TestSignals(unittest.TestCase):
    def test_panel_is_causal(self):
        cfg = Config()
        bars = make_bars(n_symbols=12, n_days=800, seed=11)
        full = build_panel(bars, cfg.strategy)
        cut = 600
        part = build_panel({s: d.iloc[:cut] for s, d in bars.items()}, cfg.strategy)
        for name in ("core", "trend", "mom", "vol", "sigma_d", "adv", "regime", "panic"):
            a, b = getattr(full, name)[:cut], getattr(part, name)
            np.testing.assert_allclose(a.astype(float), b.astype(float), equal_nan=True, err_msg=name)

    def test_trending_asset_scores_high_and_falling_asset_low(self):
        idx = pd.bdate_range("2020-01-01", periods=500)
        rng = np.random.default_rng(0)
        bars = {}
        for name, drift in (("UP", 0.0015), ("DN", -0.0015), ("F1", 0.0), ("F2", 0.0), ("F3", 0.0),
                            ("F4", 0.0), ("F5", 0.0), ("F6", 0.0)):
            c = 100 * np.exp(np.cumsum(drift + rng.normal(0, 0.01, 500)))
            bars[name] = pd.DataFrame({"open": c, "high": c, "low": c, "close": c, "volume": 1e6}, index=idx)
        p = build_panel(bars, Config().strategy)
        j = {s: i for i, s in enumerate(p.symbols)}
        recent = p.core[-150:]
        up, dn = np.nanmean(recent[:, j["UP"]]), np.nanmean(recent[:, j["DN"]])
        flat = np.nanmean(np.abs(recent[:, [j[s] for s in p.symbols if s.startswith("F")]]))
        self.assertGreater(up, Config().strategy.entry_threshold)
        self.assertLess(dn, -Config().strategy.entry_threshold)
        self.assertGreater(up, flat)
        self.assertGreater(flat, 0.0)
        self.assertTrue(np.nanmax(np.abs(p.core)) <= 1.0 + 1e-9)
        self.assertFalse(p.core.flags.writeable, "panel arrays are read-only so strategy code cannot mutate history")


class TestDecide(unittest.TestCase):
    def setUp(self):
        self.cfg, self.bars, self.p = _panel()
        self.t = self.p.n_bars - 1
        self.p.panic[self.t] = False

    def run_decide(self, state=None, **kw):
        return decide(self.p, self.t, self.cfg.strategy, self.cfg.portfolio, state or StrategyState(), **kw)

    def test_limits_hold(self):
        pc = self.cfg.portfolio
        for core in (0.9, -0.9):
            self.p.core[self.t, :] = core
            self.p.regime[self.t] = 0
            d = self.run_decide()
            self.assertGreaterEqual(len(d.targets), 5, "test must exercise real positions, not an empty book")
            self.assertLessEqual(d.gross, pc.max_gross + 1e-9)
            self.assertLessEqual(abs(d.net), pc.max_net + 1e-9)
            self.assertTrue(all(abs(w) <= pc.max_weight + 1e-12 for w in d.targets.values()))
            self.assertLessEqual(sum(1 for w in d.targets.values() if w > 0), self.cfg.strategy.max_longs)
            self.assertLessEqual(sum(1 for w in d.targets.values() if w < 0), self.cfg.strategy.max_shorts)

    def test_vol_target_not_exceeded(self):
        self.p.regime[self.t] = 0
        self.p.core[self.t, :] = np.linspace(-0.9, 0.9, self.p.core.shape[1])
        d = self.run_decide()
        self.assertGreaterEqual(len(d.targets), 5)
        self.assertLessEqual(d.est_vol, self.cfg.portfolio.target_vol * 1.02)

    def test_risk_scale_zero_means_flat(self):
        d = self.run_decide(risk_scale=0.0)
        self.assertEqual(d.targets, {})

    def test_hysteresis_keeps_and_drops(self):
        sc = self.cfg.strategy
        j = 0
        sym = self.p.symbols[j]
        self.p.regime[self.t] = 0
        self.p.core[self.t, :] = 0.0
        state = StrategyState(holdings={sym: Holding(1, self.p.index[self.t - 3])})
        self.p.core[self.t, j] = (sc.exit_threshold + sc.entry_threshold) / 2   # between exit and entry
        d = self.run_decide(state)
        self.assertGreater(d.targets.get(sym, 0.0), 0.0, "held long inside the hysteresis band must stay")
        self.p.core[self.t, j] = sc.exit_threshold / 2
        d = self.run_decide(state)
        self.assertNotIn(sym, d.targets)
        self.assertEqual(d.exits[sym], "signal")
        # a flat symbol with the same in-between score must NOT be entered
        d = self.run_decide(StrategyState(), allow_new=True)
        self.p.core[self.t, j] = (sc.exit_threshold + sc.entry_threshold) / 2
        d = self.run_decide(StrategyState())
        self.assertNotIn(sym, d.targets)

    def test_stop_triggers_and_cooldown_blocks_reentry(self):
        sc = self.cfg.strategy
        j = 1
        sym = self.p.symbols[j]
        self.p.regime[self.t] = 0
        self.p.core[self.t, j] = 0.9
        e = self.t - 15
        state = StrategyState(holdings={sym: Holding(1, self.p.index[e])})
        peak = np.nanmax(self.p.close[e:self.t + 1, j])
        dist = sc.stop_sigma_mult * self.p.sigma_d[self.t - 1, j] * np.sqrt(sc.stop_horizon)
        self.p.close[self.t, j] = peak * np.exp(-dist * 0.5)           # inside the stop distance
        d = self.run_decide(state)
        self.assertGreater(d.targets.get(sym, 0.0), 0.0)
        self.p.close[self.t, j] = peak * np.exp(-dist - 0.02)          # beyond the stop
        d = self.run_decide(state, rebalance=False, current_weights={sym: 0.03})
        self.assertEqual(d.exits.get(sym), "stop")
        self.assertNotIn(sym, d.targets)
        self.assertIn(sym, d.state.stopped)
        # cooldown: stopped 3 bars ago -> blocked even with a strong score; 12 bars ago -> allowed
        self.p.close[self.t, j] = peak
        blocked = StrategyState(stopped={sym: self.p.index[self.t - 3]})
        self.assertNotIn(sym, self.run_decide(blocked).targets)
        allowed = StrategyState(stopped={sym: self.p.index[self.t - 12]})
        self.assertIn(sym, self.run_decide(allowed).targets)

    def test_gap_shock_cannot_widen_its_own_stop(self):
        """A one-day crash inflates the rolling sigma; the stop must still be measured with yesterday's sigma."""
        sc = self.cfg.strategy
        j = 2
        sym = self.p.symbols[j]
        self.p.regime[self.t] = 0
        self.p.core[self.t, j] = 0.9
        e = self.t - 10
        state = StrategyState(holdings={sym: Holding(1, self.p.index[e])})
        peak = np.nanmax(self.p.close[e:self.t, j])
        self.p.close[self.t, j] = peak * 0.70                                  # -30% gap
        self.p.sigma_d[self.t, j] = 0.10                                       # what the rolling std does after it
        d = self.run_decide(state, rebalance=False, current_weights={sym: 0.03})
        self.assertEqual(d.exits.get(sym), "stop")

    def test_quiet_day_changes_nothing(self):
        d = self.run_decide(StrategyState(), rebalance=False)
        self.assertFalse(d.changed)

    def test_overlay_vetoes_and_boost(self):
        syms = self.p.symbols
        a, b = syms[0], syms[1]
        self.p.regime[self.t] = 0
        self.p.core[self.t, :] = 0.0
        self.p.core[self.t, 0] = -0.9     # short candidate
        self.p.core[self.t, 1] = 0.9      # long candidate
        oc = OverlayCfg(enabled=True)
        base = self.run_decide(overlay={}, ocfg=oc)
        self.assertLess(base.targets.get(a, 0), 0)
        self.assertGreater(base.targets.get(b, 0), 0)
        ov = {a: OverlayScore(0.3, insider=0.8), b: OverlayScore(-0.3, options=-0.9)}
        d = self.run_decide(overlay=ov, ocfg=oc)
        self.assertNotIn(a, d.targets, "insider cluster buying must veto a NEW short")
        self.assertNotIn(b, d.targets, "very bearish options flow must veto a NEW long")
        # overlay cannot create a trade from nothing: core 0 + max overlay stays below entry threshold
        self.p.core[self.t, 2] = 0.0
        d = self.run_decide(overlay={syms[2]: OverlayScore(1.0, insider=1.0, options=1.0, institution=1.0)}, ocfg=oc)
        self.assertNotIn(syms[2], d.targets)

    def test_panic_blocks_new_shorts_and_allow_new_blocks_entries(self):
        self.p.regime[self.t] = -1
        self.p.core[self.t, :] = -0.95
        self.p.panic[self.t] = True
        d = self.run_decide()
        self.assertFalse([w for w in d.targets.values() if w < 0])
        self.p.panic[self.t] = False
        self.p.regime[self.t] = 0
        d = self.run_decide(allow_new=False)
        self.assertEqual(d.targets, {})

    def test_state_sync(self):
        st = StrategyState(holdings={"A": Holding(1, pd.Timestamp("2024-01-02")),
                                     "B": Holding(-1, pd.Timestamp("2024-01-02"))})
        notes = st.sync_positions({"A": 10.0, "C": -5.0}, pd.Timestamp("2024-02-01"), {"A", "B", "C"})
        self.assertIn("A", st.holdings)
        self.assertNotIn("B", st.holdings)
        self.assertEqual(st.holdings["C"].direction, -1)
        self.assertEqual(len(notes), 2)
        rt = StrategyState.from_json(st.to_json())
        self.assertEqual(rt.holdings["C"].direction, -1)

    def test_port_vol_math(self):
        w, v = np.array([0.1, 0.1]), np.array([0.2, 0.2])
        self.assertAlmostEqual(port_vol(w, v, 1.0), 0.04, places=9)     # perfectly correlated
        self.assertAlmostEqual(port_vol(w, v, 0.0), 0.02 * np.sqrt(2), places=9)
        self.assertAlmostEqual(port_vol(np.array([0.1, -0.1]), v, 1.0), 0.0, places=9)   # perfect hedge
        self.assertTrue(0.05 <= avg_corr(self.p, self.t, list(range(10)), 90, 0.35) <= 0.9)


class TestRisk(unittest.TestCase):
    def test_drawdown_ladder_and_resume(self):
        rm = RiskManager(RiskCfg(), live=False)
        d0 = pd.Timestamp("2024-01-01")
        s = rm.update(d0, 100.0, bar=0)
        self.assertEqual((s.scale, s.halted), (1.0, False))
        s = rm.update(d0 + pd.Timedelta(days=1), 91.0, bar=1)               # -9% >= soft 8%
        self.assertEqual(s.scale, 0.5)
        s = rm.update(d0 + pd.Timedelta(days=2), 97.0, bar=2)               # dd 3% <= recover 4%
        self.assertEqual(s.scale, 1.0)
        s = rm.update(d0 + pd.Timedelta(days=3), 86.0, bar=3)               # dd 14% >= hard 12%
        self.assertTrue(s.halted and s.flatten)
        s = rm.update(d0 + pd.Timedelta(days=4), 95.0, bar=4)
        self.assertTrue(s.halted, "stays halted until cool-off")
        s = rm.update(d0 + pd.Timedelta(days=30), 95.0, bar=3 + 20)         # cool-off elapsed (backtest mode)
        self.assertFalse(s.halted)
        live = RiskManager(RiskCfg(), live=True)
        live.update(d0, 100.0, bar=0)
        live.update(d0 + pd.Timedelta(days=1), 80.0, bar=1)
        s = live.update(d0 + pd.Timedelta(days=90), 95.0, bar=100)
        self.assertTrue(s.halted, "live bot never auto-resumes unless configured")
        live.resume(95.0)
        self.assertFalse(live.update(d0 + pd.Timedelta(days=91), 95.0, bar=101).halted)

    def test_daily_loss_limit_and_bad_equity(self):
        rm = RiskManager(RiskCfg(), live=False)
        rm.update(pd.Timestamp("2024-01-01"), 100.0)
        s = rm.update(pd.Timestamp("2024-01-02"), 96.0)
        self.assertTrue(s.no_new_risk)
        self.assertTrue(RiskManager(RiskCfg()).update(pd.Timestamp("2024-01-01"), float("nan")).halted)

    def test_kill_file(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertFalse(kill_requested(d, RiskCfg()))
            (Path(d) / "KILL").write_text("x")
            self.assertTrue(kill_requested(d, RiskCfg()))

    def test_check_orders(self):
        cfg = RiskCfg()
        v_long = VenueCfg(name="L", supports_short=False, fractional=False, min_notional=10)
        v_ok = VenueCfg(name="S", supports_short=True, fractional=True, min_notional=10)
        snaps = {"L": Snapshot("L", 100_000.0, 100_000.0, {"AAA": 50.0}),
                 "S": Snapshot("S", 100_000.0, 100_000.0)}
        venues = {"L": v_long, "S": v_ok}
        px = {"AAA": 100.0, "BBB": 50.0, "CCC": 50.0, "DDD": 50.0, "EEE": 50.0}
        big = Order("S", "BBB", Side.BUY, 1e6, ref_price=50.0)
        short_blocked = Order("L", "CCC", Side.SELL, 10, ref_price=50.0)
        closing = Order("L", "AAA", Side.SELL, 50, reduce_only=True, ref_price=100.0)
        tiny = Order("S", "DDD", Side.BUY, 0.01, ref_price=50.0)
        frac = Order("L", "BBB", Side.BUY, 10.7, ref_price=50.0)
        badlimit = Order("S", "EEE", Side.BUY, 10, order_type="limit", limit_price=80.0, ref_price=50.0)
        ok, rej = check_orders([big, short_blocked, closing, tiny, frac, badlimit], snaps, px,
                               {"BBB": 1e7, "CCC": 1e7, "DDD": 1e7, "EEE": 1e7}, cfg, venues)
        by = {(o.venue, o.symbol, o.side): o for o in ok}
        clipped = by[("S", "BBB", Side.BUY)]
        self.assertLessEqual(clipped.qty * 50.0, cfg.max_order_pct_equity * 100_000.0 + 1e-6)
        self.assertLessEqual(clipped.qty * 50.0, cfg.max_adv_pct * 1e7 + 1e-6)
        self.assertIn(("L", "AAA", Side.SELL), by)
        self.assertEqual(by[("L", "BBB", Side.BUY)].qty, 10.0, "whole shares only on non-fractional venue")
        reasons = {(o.venue, o.symbol): why for o, why in rej}
        self.assertIn("shorting", reasons[("L", "CCC")])
        self.assertIn("minimum", reasons[("S", "DDD")])
        self.assertIn("limit", reasons[("S", "EEE")])
        # halted: only reduce-only survives
        ok2, _ = check_orders([big, closing], snaps, px, {}, cfg, venues, halted=True)
        self.assertEqual([o.symbol for o in ok2], ["AAA"])
        # order cap
        many = [Order("S", f"S{i}", Side.BUY, 1, ref_price=100.0) for i in range(200)]
        ok3, rej3 = check_orders(many, snaps, {f"S{i}": 100.0 for i in range(200)}, {}, cfg, venues)
        self.assertEqual(len(ok3), cfg.max_orders_per_cycle)


class TestMetrics(unittest.TestCase):
    def test_known_values(self):
        idx = pd.bdate_range("2020-01-01", periods=253)
        eq = pd.Series(100 * 1.001 ** np.arange(253), index=idx)
        m = perf_metrics(eq)
        self.assertAlmostEqual(m["max_drawdown"], 0.0)
        self.assertGreater(m["cagr"], 0.2)
        eq2 = pd.Series([100, 110, 99, 105, 120, 90, 95.0], index=pd.bdate_range("2020-01-01", periods=7))
        self.assertAlmostEqual(perf_metrics(eq2)["max_drawdown"], 90 / 120 - 1, places=9)

    def test_psr_and_dsr(self):
        rng = np.random.default_rng(0)
        good = rng.normal(0.001, 0.01, 1000)
        noise = rng.normal(0.0, 0.01, 1000)
        self.assertGreater(psr(good), 0.95)
        self.assertLess(psr(noise), 0.95)
        self.assertLessEqual(dsr(good, n_trials=50), psr(good) + 1e-12)
        self.assertLess(dsr(good, n_trials=1000), dsr(good, n_trials=2))


if __name__ == "__main__":
    unittest.main()
