import unittest

import numpy as np
import pandas as pd

from quantbot.backtest import apply_overrides, null_test, permute_bars, run_backtest, walk_forward
from quantbot.config import Config
from quantbot.synthetic import make_bars


def cfg0():
    c = Config()
    c.strategy.min_adv_usd = 0.0
    return c


class TestAccounting(unittest.TestCase):
    def test_equity_equals_cash_flows_plus_position_value(self):
        cfg = cfg0()
        bars = make_bars(n_symbols=16, n_days=900, seed=4, mode="trending")
        r = run_backtest(bars, cfg, keep_panel=True)
        self.assertGreater(len(r.trades), 20)
        sign = np.where(r.trades["side"] == "buy", 1.0, -1.0)
        cash_flow = -(sign * r.trades["qty"] * r.trades["price"]).sum() - r.trades["fee"].sum()
        pos = (pd.Series(sign * r.trades["qty"].values, index=r.trades["symbol"].values).groupby(level=0).sum())
        panel = r.panel
        last = {s: panel.close[panel.index.get_loc(r.equity.index[-1]), j] for j, s in enumerate(panel.symbols)}
        pv = sum(q * last[s] for s, q in pos.items())
        c = r.costs
        expected = cfg.general.initial_equity + cash_flow - c["borrow"] - c["margin"] + pv
        self.assertAlmostEqual(r.equity.iloc[-1], expected, delta=0.5, msg="the backtest created or destroyed money")
        self.assertGreater(c["commission"], 0)
        self.assertGreater(c["slippage"], 0)
        self.assertGreater(c["borrow"], 0, "the book contained shorts")

    def test_costs_only_ever_hurt(self):
        bars = make_bars(n_symbols=16, n_days=900, seed=4, mode="trending")
        cfg = cfg0()
        e0, e1, e3 = (run_backtest(bars, cfg, cost_mult=m).equity.iloc[-1] for m in (0.0, 1.0, 3.0))
        self.assertGreater(e0, e1)
        self.assertGreater(e1, e3)

    def test_deterministic(self):
        bars = make_bars(n_symbols=14, n_days=800, seed=9)
        a, b = run_backtest(bars, cfg0()), run_backtest(bars, cfg0())
        pd.testing.assert_series_equal(a.equity, b.equity)

    def test_no_look_ahead_in_the_full_pipeline(self):
        """Dropping the future must not change a single historical equity value."""
        bars = make_bars(n_symbols=14, n_days=900, seed=13, mode="trending")
        full = run_backtest(bars, cfg0())
        cut = full.equity.index[-150]
        part = run_backtest({s: d.loc[:cut] for s, d in bars.items()}, cfg0())
        np.testing.assert_allclose(full.equity.loc[:cut].values, part.equity.values, rtol=1e-12, atol=1e-6)

    def test_future_shock_cannot_leak_backwards(self):
        bars = make_bars(n_symbols=14, n_days=900, seed=13, mode="trending")
        base = run_backtest(bars, cfg0())
        t_shock = base.equity.index[-60]
        shocked = {}
        for s, d in bars.items():
            d = d.copy()
            d.loc[d.index > t_shock, ["open", "high", "low", "close"]] *= 3.0   # a violent change in the future
            shocked[s] = d
        alt = run_backtest(shocked, cfg0())
        before = base.equity.index[base.equity.index <= t_shock]
        np.testing.assert_allclose(base.equity.loc[before].values, alt.equity.loc[before].values, rtol=1e-9)

    def test_hard_drawdown_flattens_and_stays_flat_for_the_cooloff(self):
        cfg = cfg0()
        cfg.risk.dd_soft, cfg.risk.dd_hard, cfg.risk.dd_recover = 0.01, 0.03, 0.005
        bars = make_bars(n_symbols=16, n_days=900, seed=2, mode="random")
        r = run_backtest(bars, cfg)
        flat_events = [e for e in r.events if "flatten" in e]
        self.assertTrue(flat_events, "a 3% hard stop must trigger in a noisy world")
        d0 = pd.Timestamp(flat_events[0][:10])
        i0 = r.gross.index.get_loc(d0)
        window = r.gross.iloc[i0 + 2: i0 + cfg.risk.halt_cooloff_days - 2]
        self.assertTrue(len(window) > 5 and (window.abs() < 1e-9).all(), "no positions while halted")

    def test_limits_respected_through_the_run(self):
        cfg = cfg0()
        r = run_backtest(make_bars(n_symbols=24, n_days=1000, seed=6, mode="trending"), cfg)
        self.assertLessEqual(r.gross.max(), cfg.portfolio.max_gross * 1.25, "drift between rebalances only")
        self.assertLess(abs(r.net).max(), cfg.portfolio.max_net * 1.6)


class TestStatistics(unittest.TestCase):
    """The machinery must find nothing where nothing exists and something where trends exist."""

    def sharpes(self, mode, seeds):
        return np.array([run_backtest(make_bars(n_symbols=24, n_days=1250, seed=s, mode=mode), cfg0()).metrics["sharpe"]
                         for s in seeds])

    def test_no_edge_in_a_random_world_and_an_edge_in_a_trending_one(self):
        seeds = range(100, 108)
        rnd, trend = self.sharpes("random", seeds), self.sharpes("trending", seeds)
        self.assertLess(abs(rnd.mean()), 0.45, f"random world mean Sharpe {rnd.mean():.2f}")
        self.assertGreater(trend.mean(), 0.4, f"trending world mean Sharpe {trend.mean():.2f}")
        self.assertGreater(trend.mean() - rnd.mean(), 0.5)


class TestValidationTools(unittest.TestCase):
    def test_permutation_keeps_return_distribution_but_destroys_serial_dependence(self):
        bars = make_bars(n_symbols=12, n_days=1500, seed=3, mode="trending")
        perm = permute_bars(bars, np.random.default_rng(0))
        for s in list(bars)[:3]:
            a = np.log(bars[s]["close"]).diff().dropna().values
            b = np.log(perm[s]["close"]).diff().dropna().values
            np.testing.assert_allclose(np.sort(a), np.sort(b), atol=1e-9)
            self.assertTrue(((perm[s]["high"] >= perm[s]["low"]) & (perm[s]["close"] > 0)).all())
        def mom_autocorr(b):
            x = np.array([np.log(d["close"]).diff().rolling(60).sum().shift(1) for d in b.values()])
            y = np.array([np.log(d["close"]).diff() for d in b.values()])
            m = np.isfinite(x) & np.isfinite(y)
            return float(np.corrcoef(x[m], y[m])[0, 1])
        perms = [mom_autocorr(permute_bars(bars, np.random.default_rng(k))) for k in range(6)]
        self.assertGreater(mom_autocorr(bars), 0.02, "the trending world has serial dependence")
        self.assertLess(abs(float(np.mean(perms))), 0.012, "shuffling in time removes it")
        # the same permutation is applied to every symbol: cross-sectional structure is kept
        ra = np.corrcoef([np.log(d["close"]).diff().dropna().values for d in bars.values()])
        rb = np.corrcoef([np.log(d["close"]).diff().dropna().values for d in perm.values()])
        np.testing.assert_allclose(ra, rb, atol=1e-9)

    def test_walk_forward_structure_and_no_overlap(self):
        bars = make_bars(n_symbols=14, n_days=1600, seed=8, mode="trending")
        grid = {"strategy.entry_threshold": [0.25, 0.45], "portfolio.target_vol": [0.08, 0.12]}
        res = walk_forward(bars, cfg0(), grid, train_bars=504, test_bars=252)
        self.assertEqual(res["n_combos"], 4)
        self.assertGreaterEqual(len(res["folds"]), 2)
        prev_end = None
        for f in res["folds"]:
            tr0, tr1 = [pd.Timestamp(x) for x in f["train"].split("..")]
            te0, te1 = [pd.Timestamp(x) for x in f["test"].split("..")]
            self.assertLess(tr1, te0, "the test window must start after training ended")
            if prev_end is not None:
                self.assertGreater(te0, prev_end, "test windows must not overlap")
            prev_end = te1
            self.assertIn(f["params"]["strategy.entry_threshold"], [0.25, 0.45])
        self.assertTrue(0.0 <= res["dsr_oos"] <= 1.0)
        self.assertTrue(all(0.0 <= v <= 1.0 for v in res["param_stability"].values()))

    def test_null_test_reports_a_sane_p_value(self):
        bars = make_bars(n_symbols=14, n_days=1100, seed=8, mode="trending")
        res = null_test(bars, cfg0(), n=6, seed=1)
        self.assertEqual(res["n"], 6)
        self.assertTrue(0.0 < res["p_value"] <= 1.0)
        self.assertLessEqual(res["null_mean"], res["null_max"])

    def test_apply_overrides_is_a_deep_copy(self):
        c = Config()
        n = apply_overrides(c, {"strategy.mom_lookback": 126, "strategy.trend_windows": [20, 60]})
        self.assertEqual((n.strategy.mom_lookback, n.strategy.trend_windows), (126, (20, 60)))
        self.assertEqual(c.strategy.mom_lookback, 252)


if __name__ == "__main__":
    unittest.main()
