"""Command line interface:  python -m quantbot <command> --help"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from .backtest import null_test, run_backtest, walk_forward
from .bot import Bot, LiveGateError, format_report
from .config import Config, load_config, validate
from .data import CsvProvider, make_provider, save_bars_csv
from .metrics import dsr, format_metrics
from .store import Store
from .synthetic import make_bars

DISCLAIMER = ("Not investment advice. Backtests do not predict live results; you can lose all of the money "
              "you put in. Start with paper trading and only risk what you can afford to lose.")


SYNTH_MARKER = "SYNTHETIC_DATA.txt"


def _synthetic_marker(cfg: Config) -> Path:
    return Path(cfg.general.data_dir) / SYNTH_MARKER


def _warn_if_synthetic(cfg: Config) -> None:
    if _synthetic_marker(cfg).exists():
        print(f"[WARNING] {cfg.general.data_dir} contains SYNTHETIC (made-up) prices written by `synth-data`: "
              "every number below says nothing about real markets.", file=sys.stderr)


def _setup_logging(level: str) -> None:
    logging.basicConfig(level=getattr(logging, level.upper(), logging.INFO),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def _load(args) -> Config:
    cfg = load_config(args.config)
    for w in validate(cfg):
        print(f"[config warning] {w}", file=sys.stderr)
    _setup_logging(cfg.general.log_level)
    if args.cmd not in ("synth-data", "fetch-data"):
        _warn_if_synthetic(cfg)
    return cfg


_OPEN_STORES: list[Store] = []


def _store(cfg: Config) -> Store:
    st = Store(Path(cfg.general.state_dir) / "quantbot.sqlite")
    _OPEN_STORES.append(st)
    return st


def _bars(cfg: Config, asset_class: str, data_dir: str | None):
    root = Path(data_dir or cfg.general.data_dir)
    root = root / asset_class if (root / asset_class).is_dir() else root
    syms = cfg.universe.get(asset_class) or sorted(p.stem for p in root.glob("*.csv"))
    bars = CsvProvider(root).get_bars(syms)
    if not bars:
        raise SystemExit(f"no CSV bars found in {root} (expected <SYMBOL>.csv with date,open,high,low,close,volume)")
    return bars


def _bench(cfg: Config, asset_class: str, data_dir: str | None):
    b = cfg.strategy_for(asset_class).benchmark
    if not b:
        return None
    root = Path(data_dir or cfg.general.data_dir)
    root = root / asset_class if (root / asset_class).is_dir() else root
    got = CsvProvider(root).get_bars([b])
    return got[b]["close"] if b in got else None


def _print_result(r) -> None:
    print(format_metrics(r.metrics))
    m = r.metrics
    print(f"avg gross {m['avg_gross']:.2f} | avg net {m['avg_net']:+.2f} | turnover {r.turnover_per_year:.1f}x/yr | "
          f"rebalances {r.n_rebalances} | trades {len(r.trades)}")
    print("costs paid: " + ", ".join(f"{k} {v:,.0f}" for k, v in r.costs.items()))
    eq = r.equity
    g = eq.groupby(eq.index.year)
    ends = g.last()
    yr = ends / ends.shift(1).fillna(g.first()) - 1.0
    print("yearly: " + "  ".join(f"{y}:{v:+.1%}" for y, v in yr.items()))
    for e in r.events[:10]:
        print("event:", e)


# ----------------------------------------------------------------------------------
def cmd_demo(args) -> int:
    print("== quantbot demo on SYNTHETIC data (validates the machinery; says nothing about real markets) ==")
    cfg = Config()
    cfg.general.initial_equity = 100_000.0
    for mode in ("trending", "random"):
        bars = make_bars(n_symbols=30, n_days=args.days, seed=args.seed, mode=mode)
        r = run_backtest(bars, cfg)
        label = "world WITH trends   " if mode == "trending" else "world WITHOUT edge  "
        print(f"[{label}] {format_metrics(r.metrics)}")
    bars = make_bars(n_symbols=30, n_days=args.days, seed=args.seed, mode="trending")
    nt = null_test(bars, cfg, n=args.null_n, seed=1)
    print(f"[null test on the trending world] real Sharpe {nt['real_sharpe']:.2f} vs shuffled-time mean "
          f"{nt['null_mean']:.2f} (max {nt['null_max']:.2f}, n={nt['n']}), p={nt['p_value']:.3f}")
    print("Expected: Sharpe clearly > 0 only where trends exist, ~0 where they do not.")
    print(DISCLAIMER)
    return 0


def cmd_backtest(args) -> int:
    cfg = _load(args)
    ac = args.asset_class
    bars = _bars(cfg, ac, args.data_dir)
    r = run_backtest(bars, cfg, asset_class=ac, bench_close=_bench(cfg, ac, args.data_dir), start=args.start,
                     end=args.end, cost_mult=args.cost_mult, initial_equity=args.equity)
    print(f"backtest {ac}: {len(bars)} symbols, {r.equity.index[0].date()} -> {r.equity.index[-1].date()}  "
          f"(cost x{args.cost_mult})")
    _print_result(r)
    if args.out:
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        r.equity.to_csv(out / "equity.csv", header=["equity"])
        r.trades.to_csv(out / "trades.csv", index=False)
        print(f"saved equity.csv and trades.csv to {out}")
    print("Reminder: this is an in-sample look at one history. Run `walkforward` and `nulltest` before believing it.")
    return 0


def cmd_walkforward(args) -> int:
    cfg = _load(args)
    ac = args.asset_class
    grid = json.loads(args.grid) if args.grid else {
        "strategy.mom_lookback": [126, 252], "strategy.entry_threshold": [0.25, 0.35, 0.45],
        "portfolio.target_vol": [0.08, 0.12]}
    bars = _bars(cfg, ac, args.data_dir)
    res = walk_forward(bars, cfg, grid, asset_class=ac, train_bars=int(args.train_years * 252),
                       test_bars=int(args.test_years * 252), bench_close=_bench(cfg, ac, args.data_dir),
                       cost_mult=args.cost_mult)
    for f in res["folds"]:
        print(f"train {f['train']}  test {f['test']}  IS Sharpe {f['is_sharpe']:+.2f}  OOS Sharpe {f['oos_sharpe']:+.2f}  "
              f"OOS ret {f['oos_return']:+.1%}  params {f['params']}")
    print(f"\ncombos tried: {res['n_combos']}   mean IS Sharpe {res['mean_is_sharpe']:+.2f}   "
          f"mean OOS Sharpe {res['mean_oos_sharpe']:+.2f}")
    print("OUT-OF-SAMPLE (stitched): " + format_metrics(res["oos_metrics"]))
    print(f"deflated Sharpe probability (OOS, {res['n_combos']} trials): {res['dsr_oos']:.2f}   (>0.95 is reassuring)")
    print("parameter stability (share of folds choosing the modal value): " +
          ", ".join(f"{k}={v:.0%}" for k, v in res["param_stability"].items()))
    return 0


def cmd_nulltest(args) -> int:
    cfg = _load(args)
    bars = _bars(cfg, args.asset_class, args.data_dir)
    res = null_test(bars, cfg, n=args.n, seed=args.seed, asset_class=args.asset_class, cost_mult=args.cost_mult)
    print(f"real Sharpe {res['real_sharpe']:.2f}  | shuffled-time Sharpe mean {res['null_mean']:.2f} "
          f"sd {res['null_std']:.2f} max {res['null_max']:.2f} (n={res['n']})  | p-value {res['p_value']:.3f}")
    print("A small p-value says the result relies on serial dependence in the data, not on luck of the draw. "
          "It does not prove the edge will persist.")
    return 0


def _run_once(bot: Bot, args) -> dict:
    rep = bot.run_cycle(dry_run=args.dry_run, force_rebalance=args.force_rebalance)
    print(format_report(rep))
    return rep


def cmd_run(args) -> int:
    cfg = _load(args)
    store = _store(cfg)
    from .smartmoney import CsvOptionsProvider, OverlayEngine, YFinanceOptionsProvider
    overlay = None
    if cfg.overlay.enabled:
        from .edgar import EdgarClient
        edgar = EdgarClient(cfg.general.sec_user_agent, Path(cfg.general.state_dir) / "edgar_cache") \
            if cfg.general.sec_user_agent else None
        oc = cfg.overlay.options
        opts = CsvOptionsProvider(oc.csv_path) if oc.provider == "csv" else \
            YFinanceOptionsProvider(oc.max_dte) if oc.provider == "yfinance" else None
        overlay = OverlayEngine(cfg, store, edgar, opts)
    try:
        bot = Bot(cfg, store, overlay=overlay, live_confirmed=args.i_accept_the_risk)
    except LiveGateError as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2
    if not args.loop:
        _run_once(bot, args)
        return 0
    errors = 0
    while True:
        try:
            _run_once(bot, args)
            errors = 0
        except Exception:  # noqa: BLE001
            logging.exception("cycle failed")
            errors += 1
            if errors >= 5:
                print("5 consecutive failures: stopping. Check the logs.", file=sys.stderr)
                return 1
        if args.daily_at:
            from zoneinfo import ZoneInfo
            tz = ZoneInfo(args.tz)
            now = datetime.now(tz)
            hh, mm = map(int, args.daily_at.split(":"))
            nxt = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
            if nxt <= now:
                nxt += timedelta(days=1)
            time.sleep(max((nxt - now).total_seconds(), 1))
        else:
            time.sleep(args.interval_minutes * 60)


def cmd_doctor(args) -> int:
    cfg = _load(args)
    ok = True

    def line(tag: str, msg: str) -> None:
        print(f"[{tag}] {msg}")

    line("info", f"mode={cfg.general.mode} live_enabled={cfg.general.live_enabled} "
                 f"QUANTBOT_ALLOW_LIVE={'YES' if os.environ.get('QUANTBOT_ALLOW_LIVE') == 'YES' else 'no'}")
    for mod in ("numpy", "pandas", "requests", "ccxt", "yfinance"):
        try:
            __import__(mod)
            line("ok", f"python package {mod}")
        except ImportError:
            line("warn" if mod in ("ccxt", "yfinance") else "FAIL", f"python package {mod} not installed")
            ok = ok and mod in ("ccxt", "yfinance")
    from .brokers import make_broker
    for v in cfg.venues:
        if not v.enabled:
            line("skip", f"venue {v.name} disabled")
            continue
        try:
            b = make_broker(v, cfg.general, cfg.costs, None)
            for d in b.diagnostics():
                line("ok", f"{d}  [{'PAPER' if b.is_paper else 'REAL MONEY'}]")
            if not b.is_paper and cfg.general.mode == "paper":
                line("FAIL", f"venue {v.name} is real-money but mode=paper: the bot will refuse to start")
                ok = False
        except Exception as exc:  # noqa: BLE001
            msg = str(exc)
            line("FAIL", msg if msg.startswith(f"venue {v.name}") else f"venue {v.name}: {msg}")
            ok = False
    for ac, syms in cfg.universe.items():
        try:
            from .data import make_provider
            kw = {}
            p = make_provider(cfg.general.data_source, cfg.general.data_dir, ac, **kw)
            got = p.get_bars(syms[:2], start=(date.today() - timedelta(days=30)).isoformat())
            if got:
                line("ok", f"data[{ac}]: fetched {list(got)} of {syms[:2]}, last bar "
                           f"{max(d.index[-1] for d in got.values()).date()}")
            else:
                any_bars = p.get_bars(syms[:2])
                if any_bars:
                    newest = max(d.index[-1] for d in any_bars.values()).date()
                    line("FAIL", f"data[{ac}]: newest bar is {newest} ({(date.today() - newest).days} days old): "
                                 "refresh your data before running")
                else:
                    line("FAIL", f"data[{ac}]: no bars at all for {syms[:2]} (data_dir={cfg.general.data_dir})")
                ok = False
        except Exception as exc:  # noqa: BLE001
            line("FAIL", f"data[{ac}]: {exc}")
            ok = False
    if cfg.overlay.enabled:
        line("ok" if "@" in cfg.general.sec_user_agent else "FAIL",
             f"EDGAR user agent: {cfg.general.sec_user_agent!r} (must contain a contact e-mail)")
    line("info", DISCLAIMER)
    return 0 if ok else 1


def cmd_fetch(args) -> int:
    """Download daily bars for the configured universe into <data_dir>/<asset_class>/<SYMBOL>.csv."""
    cfg = _load(args)
    src = args.source or (cfg.general.data_source if cfg.general.data_source != "csv" else "yfinance")
    code = 0
    for ac, syms in cfg.universe.items():
        kw = {}
        if src == "ccxt":
            v = next((v for v in cfg.venues if v.kind == "ccxt" and v.asset_class == ac), None)
            if v:
                kw = {"exchange_id": v.params.get("exchange", "binance"),
                      "market_type": v.params.get("market_type", "swap"), "symbol_map": v.symbol_map}
        bench = cfg.strategy_for(ac).benchmark
        want = list(dict.fromkeys(list(syms) + ([bench] if bench else [])))
        bars = make_provider(src, cfg.general.data_dir, ac, **kw).get_bars(want, start=args.start)
        out = Path(cfg.general.data_dir) / ac
        save_bars_csv(bars, out)
        missing = [x for x in want if x not in bars]
        print(f"{ac}: saved {len(bars)}/{len(want)} symbols from {src} to {out}"
              + (f"  | MISSING: {missing}" if missing else ""))
        if bars:
            last = max(d.index[-1] for d in bars.values()).date()
            print(f"   latest bar {last}; earliest {min(d.index[0] for d in bars.values()).date()}")
        code = 1 if (missing and len(missing) > 0.25 * len(want)) else code
    if code == 0:
        _synthetic_marker(cfg).unlink(missing_ok=True)
    print("Check a few symbols against another source before relying on the data (splits, delistings, gaps).")
    return code


def cmd_synth(args) -> int:
    """Write SYNTHETIC daily bars for the configured universe (rehearsal of the machinery, nothing else)."""
    cfg = _load(args)
    today = pd.Timestamp.today().normalize()
    for ac, syms in cfg.universe.items():
        crypto = ac == "crypto"
        bench = cfg.strategy_for(ac).benchmark
        names = list(syms) + ([bench] if bench and bench not in syms else [])
        raw = make_bars(n_symbols=len(names), n_days=args.days, seed=args.seed, mode=args.mode, crypto=crypto)
        idx = pd.date_range(end=today, periods=args.days, freq="D") if crypto else pd.bdate_range(end=today, periods=args.days)
        out = {}
        for name, (_, df) in zip(names, sorted(raw.items())):
            d = df.set_axis(idx)
            d.index.name = "date"
            out[name] = d
        save_bars_csv(out, Path(cfg.general.data_dir) / ac)
        print(f"{ac}: wrote {len(out)} SYNTHETIC series ({args.days} bars, mode={args.mode}) to {Path(cfg.general.data_dir) / ac}")
    _synthetic_marker(cfg).parent.mkdir(parents=True, exist_ok=True)
    _synthetic_marker(cfg).write_text("Made-up prices written by `quantbot synth-data`. Delete this file only after replacing "
                                      "them with real data (`quantbot fetch-data` does it for you).\n")
    print("These are made-up prices: good for rehearsing `run --dry-run`, useless as evidence about any market.")
    return 0


def cmd_status(args) -> int:
    cfg = _load(args)
    store = _store(cfg)
    print("risk state:", json.dumps(store.kv_get("risk_state"), indent=1))
    for ac in cfg.universe:
        st = store.kv_get(f"strategy_state:{ac}")
        if st:
            print(f"holdings[{ac}]:", {s: ("long" if h["d"] > 0 else "short") + f" since {h['t']}" for s, h in st["holdings"].items()})
    rows = store.db.execute("SELECT ts, venue, equity FROM equity ORDER BY ts DESC LIMIT 6").fetchall()
    for r in rows:
        print(f"{r['ts']}  {r['venue']:10s} {r['equity']:,.2f}")
    return 0


def cmd_resume(args) -> int:
    cfg = _load(args)
    store = _store(cfg)
    bot = Bot(cfg, store, live_confirmed=args.i_accept_the_risk)
    eq = bot.resume()
    print(f"halt cleared; drawdown reference reset to equity {eq:,.2f}")
    return 0


def cmd_kill(args) -> int:
    cfg = _load(args)
    p = Path(cfg.general.state_dir) / cfg.risk.kill_file
    if args.undo:
        p.unlink(missing_ok=True)
        print(f"removed {p}")
    else:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"killed at {datetime.now().isoformat()}\n")
        print(f"created {p}: the next cycle will {cfg.risk.kill_action}")
    return 0


def cmd_refresh(args) -> int:
    cfg = _load(args)
    store = _store(cfg)
    from .edgar import EdgarClient
    from .smartmoney import CsvOptionsProvider, OverlayEngine, YFinanceOptionsProvider
    edgar = EdgarClient(cfg.general.sec_user_agent, Path(cfg.general.state_dir) / "edgar_cache")
    oc = cfg.overlay.options
    opts = CsvOptionsProvider(oc.csv_path) if oc.provider == "csv" else \
        YFinanceOptionsProvider(oc.max_dte) if oc.provider == "yfinance" else None
    eng = OverlayEngine(cfg, store, edgar, opts)
    syms = [s for lst in cfg.universe.values() for s in lst]
    print("insider rows added:", eng.refresh_insiders(syms, since_days=args.days))
    if cfg.overlay.institution.tracked_ciks:
        print("13F rows added:", eng.refresh_institutions())
    if opts is not None:
        print("options rows added:", eng.refresh_options(syms, date.today()))
    sc = eng.scores(syms, date.today())
    top = sorted(sc.items(), key=lambda kv: -abs(kv[1].combined))[:10]
    for s, o in top:
        print(f"{s:8s} combined {o.combined:+.2f}  insider {o.insider:+.2f}  options {o.options:+.2f}  13F {o.institution:+.2f}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="quantbot", description="Paper-first long/short trading bot. " + DISCLAIMER)
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(name, fn, help_, config=True):
        sp = sub.add_parser(name, help=help_)
        if config:
            sp.add_argument("--config", required=True)
        sp.set_defaults(fn=fn)
        return sp

    sp = add("demo", cmd_demo, "synthetic-data demo (no files needed)", config=False)
    sp.add_argument("--seed", type=int, default=7)
    sp.add_argument("--days", type=int, default=1500)
    sp.add_argument("--null-n", type=int, default=8)

    for name, fn, h in (("backtest", cmd_backtest, "backtest on CSV bars"),
                        ("walkforward", cmd_walkforward, "rolling walk-forward (out-of-sample) evaluation"),
                        ("nulltest", cmd_nulltest, "compare with time-shuffled copies of the data")):
        sp = add(name, fn, h)
        sp.add_argument("--data-dir")
        sp.add_argument("--asset-class", default="equity", choices=["equity", "crypto"])
        sp.add_argument("--cost-mult", type=float, default=1.0, help="multiply all trading costs (try 2.0)")
        if name == "backtest":
            sp.add_argument("--start")
            sp.add_argument("--end")
            sp.add_argument("--equity", type=float)
            sp.add_argument("--out")
        if name == "walkforward":
            sp.add_argument("--grid", help='JSON, e.g. \'{"strategy.mom_lookback":[126,252]}\'')
            sp.add_argument("--train-years", type=float, default=3.0)
            sp.add_argument("--test-years", type=float, default=1.0)
        if name == "nulltest":
            sp.add_argument("--n", type=int, default=20)
            sp.add_argument("--seed", type=int, default=0)

    sp = add("run", cmd_run, "run a trading cycle (paper by default)")
    sp.add_argument("--dry-run", action="store_true", help="compute and print orders, send nothing")
    sp.add_argument("--force-rebalance", action="store_true")
    sp.add_argument("--loop", action="store_true")
    sp.add_argument("--interval-minutes", type=int, default=60)
    sp.add_argument("--daily-at", help="HH:MM local time of --tz, e.g. 17:45 (runs once a day)")
    sp.add_argument("--tz", default="America/New_York")
    sp.add_argument("--i-accept-the-risk", action="store_true", help="required (with env + config) for REAL money")
    sp = add("fetch-data", cmd_fetch, "download daily bars for the universe into CSV files")
    sp.add_argument("--source", choices=["yfinance", "alpaca", "ccxt"], help="default: yfinance (or general.data_source)")
    sp.add_argument("--start", default="2012-01-01")
    sp = add("synth-data", cmd_synth, "write SYNTHETIC bars for the universe (to rehearse the bot before real data)")
    sp.add_argument("--days", type=int, default=1100)
    sp.add_argument("--seed", type=int, default=1)
    sp.add_argument("--mode", choices=["trending", "random"], default="trending")
    add("doctor", cmd_doctor, "check configuration, credentials, data and venues")
    add("status", cmd_status, "show stored state")
    sp = add("resume", cmd_resume, "clear a hard-drawdown halt (after you have looked at why)")
    sp.add_argument("--i-accept-the-risk", action="store_true")
    sp = add("kill", cmd_kill, "create (or remove with --undo) the kill-switch file")
    sp.add_argument("--undo", action="store_true")
    sp = add("refresh-signals", cmd_refresh, "collect insider / 13F / options data into the database")
    sp.add_argument("--days", type=int, default=60, help="how many days of Form 4 filings to fetch")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.fn(args) or 0)
    except (ValueError, FileNotFoundError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        while _OPEN_STORES:
            _OPEN_STORES.pop().close()


if __name__ == "__main__":
    raise SystemExit(main())
