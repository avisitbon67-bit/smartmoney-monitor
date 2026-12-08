"""Daily backtest engine, walk-forward evaluation and a permutation null test.

Timeline for every bar t (no look-ahead):
  1. orders decided at the CLOSE of bar t-1 are filled at the OPEN of bar t (+slippage, +commission)
  2. positions are marked at the close of t; borrow fees and margin interest are charged
  3. the risk manager sees the new equity; ``decide()`` runs on data up to and including t and
     produces the orders for the open of bar t+1

``decide()`` is the same function the live bot calls, so backtest and live cannot diverge.
"""
from __future__ import annotations

import copy
import itertools
import math
from dataclasses import dataclass, field, replace
from typing import Callable

import numpy as np
import pandas as pd

from .config import Config, StrategyCfg
from .metrics import dsr, perf_metrics, psr
from .models import OverlayScore
from .portfolio import StrategyState, decide
from .risk import RiskManager
from .signals import Panel, build_panel

OverlayFn = Callable[[pd.Timestamp], dict[str, OverlayScore]]


@dataclass
class BacktestResult:
    equity: pd.Series
    gross: pd.Series
    net: pd.Series
    trades: pd.DataFrame
    events: list[str]
    metrics: dict
    costs: dict
    n_rebalances: int
    turnover_per_year: float
    panel: Panel | None = field(default=None, repr=False)


def apply_overrides(cfg: Config, overrides: dict) -> Config:
    """Return a deep copy of ``cfg`` with dotted-path overrides, e.g. {"strategy.mom_lookback": 126}."""
    new = copy.deepcopy(cfg)
    for path, val in overrides.items():
        obj = new
        parts = path.split(".")
        for p in parts[:-1]:
            obj = getattr(obj, p)
        cur = getattr(obj, parts[-1])
        if isinstance(cur, tuple) and isinstance(val, list):
            val = tuple(val)
        setattr(obj, parts[-1], val)
    return new


def run_backtest(bars: dict[str, pd.DataFrame], cfg: Config, *, asset_class: str = "equity",
                 bench_close: pd.Series | None = None, overlay_fn: OverlayFn | None = None,
                 start=None, end=None, initial_equity: float | None = None, cost_mult: float = 1.0,
                 panel: Panel | None = None, keep_panel: bool = False) -> BacktestResult:
    scfg, pcfg, rcfg, cc = cfg.strategy_for(asset_class), cfg.portfolio, cfg.risk, cfg.costs
    panel = panel or build_panel(bars, scfg, bench_close)
    T, N = panel.close.shape
    syms = panel.symbols
    ix = {s: j for j, s in enumerate(syms)}
    t0 = panel.warmup(scfg)
    if start is not None:
        t0 = max(t0, int(panel.index.searchsorted(pd.Timestamp(start))))
    t_end = T - 1 if end is None else min(T - 1, int(panel.index.searchsorted(pd.Timestamp(end), side="right")) - 1)
    if t_end - t0 < 10:
        raise ValueError(f"not enough data after warm-up ({t_end - t0} bars)")
    eq0 = float(initial_equity or cfg.general.initial_equity)
    slip, com = cc.slippage_bps * cost_mult / 1e4, cc.commission_bps * cost_mult / 1e4
    borrow, mrate, ann = cc.borrow_bps_annual * cost_mult / 1e4, cc.margin_rate_annual * cost_mult, panel.ann

    cash, qty = eq0, np.zeros(N)
    last_px = np.full(N, np.nan)
    state, rm = StrategyState(), RiskManager(rcfg, live=False)
    pend: np.ndarray | None = None
    eq = np.full(T, np.nan)
    gross_s = np.full(T, np.nan)
    net_s = np.full(T, np.nan)
    trades: list[tuple] = []
    events: list[str] = []
    costs = {"commission": 0.0, "slippage": 0.0, "borrow": 0.0, "margin": 0.0}
    traded_notional, n_reb = 0.0, 0

    for t in range(t0, t_end + 1):
        date = panel.index[t]
        prev_px = last_px.copy()
        px_c = panel.close[t]
        fin = np.isfinite(px_c)
        last_px[fin] = px_c[fin]

        if pend is not None:
            px_o = np.where(np.isfinite(panel.open[t]), panel.open[t], prev_px)
            delta = pend - qty
            delta[~np.isfinite(px_o)] = 0.0
            for j in np.nonzero(np.abs(delta) > 1e-12)[0]:
                side = 1.0 if delta[j] > 0 else -1.0
                fill = px_o[j] * (1.0 + side * slip)
                notional = abs(delta[j]) * fill
                fee = notional * com
                cash -= delta[j] * fill + fee
                costs["commission"] += fee
                costs["slippage"] += abs(delta[j]) * px_o[j] * slip
                traded_notional += notional
                qty[j] += delta[j]
                trades.append((date, syms[j], "buy" if side > 0 else "sell", abs(delta[j]), fill, fee))
            pend = None
            state.sync_positions({syms[j]: qty[j] for j in np.nonzero(qty)[0]}, date, set())

        mv = qty * np.where(np.isfinite(last_px), last_px, 0.0)
        long_mv, short_mv = float(mv[mv > 0].sum()), float(-mv[mv < 0].sum())
        eq_now = cash + float(mv.sum())
        bor = short_mv * borrow / ann
        mar = max(long_mv - max(eq_now, 0.0), 0.0) * mrate / ann
        cash -= bor + mar
        costs["borrow"] += bor
        costs["margin"] += mar
        eq_now = cash + float(mv.sum())
        eq[t] = eq_now
        gross_s[t] = (long_mv + short_mv) / eq_now if eq_now > 0 else np.nan
        net_s[t] = (long_mv - short_mv) / eq_now if eq_now > 0 else np.nan

        status = rm.update(date, eq_now, bar=t)
        if eq_now <= 0:
            events.append(f"{date.date()}: equity <= 0, ruin")
            break
        if t == t_end:
            break

        if status.halted:
            if np.any(qty != 0):
                events.append(f"{date.date()}: {status.reason} -> flatten")
                pend = np.zeros(N)
            state = StrategyState()
            continue

        cur_w = {syms[j]: float(qty[j] * last_px[j] / eq_now) for j in np.nonzero(qty)[0] if np.isfinite(last_px[j])}
        rebalance = ((t - t0) % scfg.rebalance_every == 0)
        overlay = overlay_fn(date) if (overlay_fn is not None and rebalance) else None
        dec = decide(panel, t, scfg, pcfg, state, overlay=overlay, ocfg=cfg.overlay,
                     risk_scale=status.scale, rebalance=rebalance,
                     allow_new=not status.no_new_risk, current_weights=cur_w)
        state = dec.state
        if not dec.changed:
            continue
        n_reb += 1 if rebalance else 0
        tq = np.zeros(N)
        for s, w in dec.targets.items():
            j = ix[s]
            if np.isfinite(last_px[j]) and last_px[j] > 0:
                tq[j] = w * eq_now / last_px[j]
        for j in np.nonzero((qty != 0) & (tq != 0) & (np.sign(qty) == np.sign(tq)))[0]:
            if abs(tq[j] - qty[j]) * last_px[j] / eq_now < pcfg.rebalance_band:
                tq[j] = qty[j]
        if not cc.fractional:
            tq = np.trunc(tq)
        pend = tq

    sl = slice(t0, t_end + 1)
    equity = pd.Series(eq[sl], index=panel.index[sl]).dropna()
    years = max((equity.index[-1] - equity.index[0]).days / 365.25, 1e-9)
    tdf = pd.DataFrame(trades, columns=["date", "symbol", "side", "qty", "price", "fee"])
    m = perf_metrics(equity, ann)
    m["avg_gross"] = float(np.nanmean(gross_s[sl]))
    m["avg_net"] = float(np.nanmean(net_s[sl]))
    return BacktestResult(
        equity=equity, gross=pd.Series(gross_s[sl], index=panel.index[sl]),
        net=pd.Series(net_s[sl], index=panel.index[sl]), trades=tdf, events=events, metrics=m,
        costs=costs, n_rebalances=n_reb,
        turnover_per_year=float(traded_notional / max(equity.mean(), 1.0) / years),
        panel=panel if keep_panel else None)


# ----------------------------------------------------------------------------------
# walk-forward
# ----------------------------------------------------------------------------------
def _objective(m: dict, name: str) -> float:
    v = m.get(name)
    return float(v) if v is not None and np.isfinite(v) else -1e9


def walk_forward(bars: dict[str, pd.DataFrame], cfg: Config, grid: dict[str, list], *,
                 asset_class: str = "equity", train_bars: int = 756, test_bars: int = 252,
                 step_bars: int | None = None, objective: str = "sharpe",
                 bench_close: pd.Series | None = None, overlay_fn: OverlayFn | None = None,
                 cost_mult: float = 1.0) -> dict:
    """Rolling walk-forward: pick parameters on the train window, trade them on the next test window.

    Only the out-of-sample segments are stitched into the headline result, so the reported
    OOS performance is not contaminated by the parameter search."""
    keys = list(grid)
    combos = [dict(zip(keys, vals)) for vals in itertools.product(*[grid[k] for k in keys])] or [{}]
    step = step_bars or test_bars
    panels: dict[str, Panel] = {}

    def panel_for(c: Config) -> Panel:
        key = repr(c.strategy_for(asset_class))
        if key not in panels:
            panels[key] = build_panel(bars, c.strategy_for(asset_class), bench_close)
        return panels[key]

    base_panel = panel_for(cfg)
    first = base_panel.warmup(cfg.strategy_for(asset_class))
    folds, oos_returns = [], []
    a = first
    while a + train_bars + test_bars <= base_panel.n_bars:
        tr0, tr1 = base_panel.index[a], base_panel.index[a + train_bars - 1]
        te0, te1 = base_panel.index[a + train_bars], base_panel.index[a + train_bars + test_bars - 1]
        scored = []
        for ov in combos:
            c = apply_overrides(cfg, ov)
            try:
                r = run_backtest(bars, c, asset_class=asset_class, bench_close=bench_close,
                                 overlay_fn=overlay_fn, start=tr0, end=tr1, cost_mult=cost_mult,
                                 panel=panel_for(c))
                scored.append((_objective(r.metrics, objective), ov, r.metrics))
            except ValueError:
                continue
        if not scored:
            break
        scored.sort(key=lambda x: x[0], reverse=True)
        best_score, best_ov, best_m = scored[0]
        c = apply_overrides(cfg, best_ov)
        r = run_backtest(bars, c, asset_class=asset_class, bench_close=bench_close, overlay_fn=overlay_fn,
                         start=te0, end=te1, cost_mult=cost_mult, panel=panel_for(c))
        oos_returns.append(r.equity.pct_change().dropna())
        folds.append({"train": f"{tr0.date()}..{tr1.date()}", "test": f"{te0.date()}..{te1.date()}",
                      "params": best_ov, "is_sharpe": best_m.get("sharpe", float("nan")),
                      "oos_sharpe": r.metrics.get("sharpe", float("nan")),
                      "oos_return": r.metrics.get("total_return", float("nan")),
                      "oos_maxdd": r.metrics.get("max_drawdown", float("nan"))})
        a += step
    if not folds:
        raise ValueError("data too short for the requested train/test windows")
    rets = pd.concat(oos_returns)
    eq = (1.0 + rets).cumprod() * cfg.general.initial_equity
    m = perf_metrics(eq, base_panel.ann)
    is_s = float(np.nanmean([f["is_sharpe"] for f in folds]))
    oos_s = float(np.nanmean([f["oos_sharpe"] for f in folds]))
    return {"folds": folds, "oos_equity": eq, "oos_metrics": m, "mean_is_sharpe": is_s,
            "mean_oos_sharpe": oos_s, "n_combos": len(combos),
            "dsr_oos": dsr(rets, n_trials=max(len(combos), 1)),
            "param_stability": _stability(folds)}


def _stability(folds: list[dict]) -> dict[str, float]:
    """Share of folds that picked the most common value of each parameter (1.0 = very stable)."""
    out: dict[str, float] = {}
    if not folds:
        return out
    for k in folds[0]["params"]:
        vals = [repr(f["params"][k]) for f in folds]
        out[k] = max(vals.count(v) for v in set(vals)) / len(vals)
    return out


# ----------------------------------------------------------------------------------
# null test
# ----------------------------------------------------------------------------------
def permute_bars(bars: dict[str, pd.DataFrame], rng: np.random.Generator) -> dict[str, pd.DataFrame]:
    """Shuffle time (same permutation for every symbol): keeps each asset's return distribution and
    the cross-asset correlation, destroys all serial dependence (trends, momentum, vol clustering)."""
    syms = sorted(bars)
    idx = bars[syms[0]].index
    for s in syms:
        idx = idx.intersection(bars[s].index)
    T = len(idx)
    perm = rng.permutation(T - 1) + 1
    out = {}
    for s in syms:
        d = bars[s].reindex(idx)
        c, o = d["close"].to_numpy(), d["open"].to_numpy()
        gap = np.r_[0.0, np.log(o[1:] / c[:-1])]
        intra = np.log(c / o)
        order = np.r_[0, perm]
        g2, i2 = gap[order], intra[order]
        close = c[0] * np.exp(np.cumsum(np.r_[0.0, (g2[1:] + i2[1:])]))
        prev = np.r_[c[0], close[:-1]]
        open_ = prev * np.exp(g2)
        open_[0] = o[0]
        high = np.maximum(open_, close) * 1.0005
        low = np.minimum(open_, close) * 0.9995
        out[s] = pd.DataFrame({"open": open_, "high": high, "low": low, "close": close,
                               "volume": d["volume"].to_numpy()[order]}, index=idx)
    return out


def null_test(bars: dict[str, pd.DataFrame], cfg: Config, n: int = 20, seed: int = 0, *,
              asset_class: str = "equity", start=None, end=None, cost_mult: float = 1.0) -> dict:
    """Compare the real Sharpe with the Sharpe on ``n`` time-shuffled copies of the same data.
    If the real number is not clearly above the shuffled ones, there is no evidence that the
    strategy exploits genuine serial dependence."""
    real = run_backtest(bars, cfg, asset_class=asset_class, start=start, end=end, cost_mult=cost_mult)
    rng = np.random.default_rng(seed)
    nulls = []
    for _ in range(n):
        pb = permute_bars(bars, rng)
        try:
            nulls.append(run_backtest(pb, cfg, asset_class=asset_class, start=start, end=end,
                                      cost_mult=cost_mult).metrics.get("sharpe", 0.0))
        except ValueError:
            continue
    nulls_a = np.array(nulls)
    rs = real.metrics.get("sharpe", 0.0)
    p = float((1 + (nulls_a >= rs).sum()) / (len(nulls_a) + 1)) if len(nulls_a) else float("nan")
    return {"real_sharpe": rs, "null_mean": float(nulls_a.mean()) if len(nulls_a) else float("nan"),
            "null_std": float(nulls_a.std(ddof=1)) if len(nulls_a) > 1 else float("nan"),
            "null_max": float(nulls_a.max()) if len(nulls_a) else float("nan"),
            "p_value": p, "n": len(nulls_a)}
