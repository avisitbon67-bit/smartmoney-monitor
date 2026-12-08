import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pandas as pd

from quantbot.cli import main
from quantbot.config import load_config, validate
from quantbot.data import save_bars_csv
from quantbot.synthetic import make_bars

ROOT = Path(__file__).resolve().parents[1]


class CliCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def data(self, fresh=True, n_symbols=16, n_days=1300, seed=3):
        bars = make_bars(n_symbols=n_symbols, n_days=n_days, seed=seed, mode="trending", start="2018-01-02")
        if fresh:      # re-date the history so that it ends on the latest business day
            idx = pd.bdate_range(end=pd.Timestamp.today().normalize(), periods=n_days)
            bars = {s: d.set_axis(idx) for s, d in bars.items()}
            for d in bars.values():
                d.index.name = "date"
        save_bars_csv(bars, self.dir / "data" / "equity")
        self.syms = sorted(bars)
        return bars

    def config(self, mode="paper", venues=None, extra=""):
        venues = venues or """
[[venues]]
name = "paper-a"
kind = "paper"
weight = 0.6
max_leverage = 2.0
[[venues]]
name = "paper-b"
kind = "paper"
weight = 0.4
supports_short = false
"""
        text = f"""
[general]
mode = "{mode}"
state_dir = "{self.dir / 'state'}"
data_dir = "{self.dir / 'data'}"
initial_equity = 200000.0
[universe]
equity = {json.dumps(self.syms)}
[strategy]
min_adv_usd = 0.0
{extra}
{venues}
"""
        p = self.dir / "config.toml"
        p.write_text(text)
        return str(p)

    def cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = main([str(a) for a in argv])
            except SystemExit as e:
                code = e.code if isinstance(e.code, int) else 1
        return code, out.getvalue(), err.getvalue()


class TestCli(CliCase):
    def test_example_config_is_valid_and_defaults_to_paper(self):
        cfg = load_config(ROOT / "config.example.toml")
        self.assertEqual(validate(cfg), [])
        self.assertEqual(cfg.general.mode, "paper")
        self.assertFalse(cfg.general.live_enabled)
        self.assertFalse(cfg.overlay.enabled)
        self.assertTrue(all(v.kind == "paper" for v in cfg.venues))

    def test_demo(self):
        code, out, _ = self.cli("demo", "--days", 700, "--null-n", 2)
        self.assertEqual(code, 0)
        self.assertIn("SYNTHETIC", out)
        self.assertIn("world WITH trends", out)
        self.assertIn("Not investment advice", out)

    def test_backtest_and_outputs(self):
        self.data(fresh=False)
        out_dir = self.dir / "bt"
        code, out, _ = self.cli("backtest", "--config", self.config(), "--out", out_dir)
        self.assertEqual(code, 0, out)
        self.assertIn("Sharpe", out)
        self.assertIn("costs paid", out)
        self.assertIn("in-sample", out)
        self.assertTrue((out_dir / "equity.csv").exists() and (out_dir / "trades.csv").exists())
        code, out2, _ = self.cli("backtest", "--config", self.config(), "--cost-mult", 3)
        self.assertEqual(code, 0)

    def test_walkforward_and_nulltest(self):
        self.data(fresh=False, n_days=1500)
        grid = json.dumps({"strategy.entry_threshold": [0.3, 0.45]})
        code, out, _ = self.cli("walkforward", "--config", self.config(), "--grid", grid,
                                "--train-years", 2, "--test-years", 1)
        self.assertEqual(code, 0, out)
        self.assertIn("OUT-OF-SAMPLE", out)
        self.assertIn("deflated Sharpe", out)
        code, out, _ = self.cli("nulltest", "--config", self.config(), "--n", 3)
        self.assertEqual(code, 0, out)
        self.assertIn("p-value", out)

    def test_run_status_kill_resume(self):
        self.data()
        cfg = self.config()
        code, out, _ = self.cli("run", "--config", cfg, "--dry-run")
        self.assertEqual(code, 0, out)
        self.assertIn("DRY RUN", out)
        self.assertFalse((self.dir / "state" / "quantbot.sqlite").exists() and
                         "paper:paper-a" in (self.dir / "state" / "quantbot.sqlite").read_bytes().decode("latin1"))
        code, out, _ = self.cli("run", "--config", cfg)
        self.assertEqual(code, 0, out)
        self.assertIn("filled", out)
        code, out, _ = self.cli("run", "--config", cfg)
        self.assertIn("orders: 0", out, "second run on the same bar must not trade again")
        code, out, _ = self.cli("status", "--config", cfg)
        self.assertEqual(code, 0)
        self.assertIn("risk state", out)
        self.assertIn("holdings[equity]", out)
        code, out, _ = self.cli("kill", "--config", cfg)
        self.assertTrue((self.dir / "state" / "KILL").exists())
        code, out, _ = self.cli("run", "--config", cfg)
        self.assertIn("FLATTEN", out)
        code, out, _ = self.cli("kill", "--config", cfg, "--undo")
        self.assertFalse((self.dir / "state" / "KILL").exists())
        code, out, _ = self.cli("resume", "--config", cfg)
        self.assertEqual(code, 0)
        self.assertIn("halt cleared", out)

    def test_run_refuses_real_money_in_paper_mode(self):
        self.data()
        venues = """
[[venues]]
name = "my-alpaca"
kind = "alpaca"
weight = 1.0
params = { paper = false }
"""
        with mock.patch.dict(os.environ, {"MY_ALPACA_API_KEY": "k", "MY_ALPACA_API_SECRET": "s"}):
            code, out, err = self.cli("run", "--config", self.config(venues=venues))
        self.assertEqual(code, 2)
        self.assertIn("REFUSED", err)
        self.assertIn("REAL-MONEY", err)

    def test_live_mode_is_blocked_without_all_three_interlocks(self):
        self.data()
        venues = """
[[venues]]
name = "my-alpaca"
kind = "alpaca"
weight = 1.0
params = { paper = false }
"""
        cfg = self.config(mode="live", venues=venues)
        env = {"MY_ALPACA_API_KEY": "k", "MY_ALPACA_API_SECRET": "s", "QUANTBOT_ALLOW_LIVE": "YES"}
        with mock.patch.dict(os.environ, env):
            code, _, err = self.cli("run", "--config", cfg, "--i-accept-the-risk")
            self.assertEqual(code, 2)
            self.assertIn("live_enabled", err)

    def test_doctor_reports_stale_data_and_passes_with_fresh_data(self):
        self.data(fresh=False)
        code, out, _ = self.cli("doctor", "--config", self.config())
        self.assertEqual(code, 1)
        self.assertIn("days old", out)
        self.data(fresh=True)
        code, out, _ = self.cli("doctor", "--config", self.config())
        self.assertEqual(code, 0, out)
        self.assertIn("[ok] data[equity]", out)
        self.assertIn("PAPER", out)

    def test_fetch_data_writes_csvs_and_flags_missing_symbols(self):
        bars = self.data(fresh=False, n_symbols=8)
        cfg = self.config()
        for f in (self.dir / "data" / "equity").glob("*.csv"):
            f.unlink()

        class Fake:
            def get_bars(self, symbols, start=None, end=None):
                return {s: bars[s] for s in symbols if s in bars and s != "SYN003"}
        with mock.patch("quantbot.cli.make_provider", return_value=Fake()):
            code, out, _ = self.cli("fetch-data", "--config", cfg, "--source", "yfinance")
        self.assertEqual(code, 0, out)
        self.assertIn("MISSING: ['SYN003']", out)
        self.assertEqual(len(list((self.dir / "data" / "equity").glob("*.csv"))), 7)
        code, out, _ = self.cli("backtest", "--config", cfg)       # what was downloaded is usable as is
        self.assertEqual(code, 0, out)

    def test_synth_data_lets_a_fresh_user_rehearse_end_to_end(self):
        self.syms = ["BTC", "ETH", "SOL", "BNB", "XRP", "ADA", "DOGE", "LINK"]
        venues = """
[[venues]]
name = "binance-sim"
kind = "paper"
asset_class = "crypto"
weight = 0.6
max_leverage = 3.0
fractional = true
[[venues]]
name = "bybit-sim"
kind = "paper"
asset_class = "crypto"
weight = 0.4
max_leverage = 3.0
fractional = true
"""
        text = Path(self.config(venues=venues)).read_text().replace('\nequity = ', '\ncrypto = ')
        cfg = self.dir / "crypto.toml"
        cfg.write_text(text)
        code, out, _ = self.cli("synth-data", "--config", cfg, "--days", 800)
        self.assertEqual(code, 0, out)
        self.assertIn("SYNTHETIC", out)
        self.assertTrue((self.dir / "data" / "crypto" / "BTC.csv").exists())
        code, out, err = self.cli("run", "--config", cfg)
        self.assertEqual(code, 0, out)
        self.assertIn("binance-sim", out)
        self.assertIn("filled", out)
        self.assertIn("SYNTHETIC", err, "every later command must warn that the data is made up")
        code, out, err = self.cli("backtest", "--config", cfg, "--asset-class", "crypto")
        self.assertEqual(code, 0, out + err)
        self.assertIn("SYNTHETIC", err)
        # real data replaces it: the warning disappears
        bars = make_bars(n_symbols=8, n_days=300, seed=2, crypto=True)
        class Fake:
            def get_bars(self, symbols, start=None, end=None):
                return {s: d for s, d in zip(symbols, [bars[k] for k in sorted(bars)])}
        with mock.patch("quantbot.cli.make_provider", return_value=Fake()):
            self.cli("fetch-data", "--config", cfg, "--source", "yfinance")
        code, out, err = self.cli("status", "--config", cfg)
        self.assertNotIn("SYNTHETIC", err)

    def test_errors_are_readable(self):
        self.data(fresh=False)
        code, _, err = self.cli("run", "--config", self.dir / "missing.toml")
        self.assertEqual(code, 1)
        self.assertIn("error", err)
        bad = self.dir / "bad.toml"
        bad.write_text('[portfolio]\nmax_gros = 1.0\n')
        code, _, err = self.cli("backtest", "--config", bad)
        self.assertEqual(code, 1)
        self.assertIn("max_gros", err)
        code, _, err = self.cli("refresh-signals", "--config", self.config())
        self.assertEqual(code, 1)
        self.assertIn("User-Agent", err)


if __name__ == "__main__":
    unittest.main()
