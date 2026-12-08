"""Core price signals. Everything here is strictly causal: the value at row ``t`` uses data from
rows ``<= t`` only (rolling windows and positive shifts). ``tests/test_core.py`` proves this by
rebuilding the panel on truncated data and comparing.

Signal = trend (distance of price from several moving averages, in volatility units)
       + momentum (12-1 month risk-adjusted return, time-series and cross-sectional blend).
Both are well documented effects (Hurst/Ooi/Pedersen 2017; Jegadeesh-Titman 1993;
Moskowitz/Ooi/Pedersen 2012). Nothing here is tuned to a particular dataset.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from .config import StrategyCfg


@dataclass
class Panel:
    symbols: list[str]
    index: pd.DatetimeIndex
    open: np.ndarray        # T x N
    close: np.ndarray
    sigma_d: np.ndarray     # blended daily volatility
    vol: np.ndarray         # annualised
    trend: np.ndarray
    mom: np.ndarray
    core: np.ndarray        # combined score in about [-1, 1]
    adv: np.ndarray         # 20-bar average dollar volume
    logret: np.ndarray
    regime: np.ndarray      # T : +1 bull, -1 bear, 0 unknown
    panic: np.ndarray       # T : bool, bear regime + high benchmark volatility
    ann: int

    @property
    def n_bars(self) -> int:
        return len(self.index)

    def warmup(self, scfg: StrategyCfg) -> int:
        return max(max(scfg.trend_windows), scfg.mom_lookback, scfg.vol_long_window) + 1


def build_panel(bars: dict[str, pd.DataFrame], scfg: StrategyCfg,
                bench_close: pd.Series | None = None) -> Panel:
    syms = sorted(bars)
    if not syms:
        raise ValueError("no bars supplied")
    close = pd.DataFrame({s: bars[s]["close"] for s in syms}).sort_index()
    idx = close.index
    open_ = pd.DataFrame({s: bars[s]["open"] for s in syms}).reindex(idx)
    volume = pd.DataFrame({s: bars[s]["volume"] for s in syms}).reindex(idx)
    close = close.ffill(limit=3)
    open_ = open_.where(open_.notna(), close)
    ann = scfg.ann_factor

    lr = np.log(close).diff()
    s_short = lr.rolling(scfg.vol_window, min_periods=scfg.vol_window).std()
    s_long = lr.rolling(scfg.vol_long_window, min_periods=scfg.vol_long_window).std()
    sigma_d = np.sqrt(0.5 * s_short ** 2 + 0.5 * s_long ** 2)
    vol = sigma_d * np.sqrt(ann)

    comps = []
    for w in scfg.trend_windows:
        sma = close.rolling(w, min_periods=w).mean()
        x = (close / sma - 1.0) / (vol * np.sqrt(w / ann))
        comps.append(np.tanh(scfg.trend_sensitivity * x))
    trend = sum(comps) / len(comps)

    lb, sk = scfg.mom_lookback, scfg.mom_skip
    past = np.log(close.shift(sk) / close.shift(lb))
    mom_ra = past / (vol * np.sqrt((lb - sk) / ann))
    ts = np.tanh(mom_ra / 2.0)
    xs = 2.0 * mom_ra.rank(axis=1, pct=True) - 1.0
    enough = (mom_ra.notna().sum(axis=1) >= scfg.min_xs_names).to_numpy()[:, None]
    xs = xs.where(np.repeat(enough, len(syms), axis=1), ts * 0.0)
    mom = 0.5 * ts + 0.5 * xs

    core = (scfg.w_trend * trend + scfg.w_mom * mom) / (scfg.w_trend + scfg.w_mom)

    if bench_close is not None and len(bench_close):
        bench = bench_close.reindex(idx).ffill()
    else:
        bench = np.exp(lr.mean(axis=1, skipna=True).fillna(0.0).cumsum())
    bsma = bench.rolling(scfg.regime_window, min_periods=scfg.regime_window).mean()
    regime = np.where(bsma.isna() | bench.isna(), 0, np.where(bench > bsma, 1, -1))
    bvol = np.log(bench).diff().rolling(20, min_periods=20).std() * np.sqrt(ann)
    thr = bvol.rolling(2 * ann, min_periods=ann // 2).quantile(scfg.panic_vol_pctile)
    panic = ((regime < 0) & (bvol > thr).to_numpy() & thr.notna().to_numpy())

    adv = (close * volume).rolling(20, min_periods=10).mean()

    return Panel(symbols=syms, index=idx,
                 open=open_.to_numpy(float), close=close.to_numpy(float),
                 sigma_d=sigma_d.to_numpy(float), vol=vol.to_numpy(float),
                 trend=trend.to_numpy(float), mom=mom.to_numpy(float), core=core.to_numpy(float),
                 adv=adv.to_numpy(float), logret=lr.to_numpy(float),
                 regime=regime.astype(int), panic=np.asarray(panic, dtype=bool), ann=ann)
