"""Synthetic market data for tests and the demo.

IMPORTANT: results on this data say NOTHING about real-world profitability. Its only uses are
(1) checking that the machinery is correct (accounting, no look-ahead, risk limits) and
(2) the null test: on pure random walks the strategy must NOT make money.
"""
from __future__ import annotations

import numpy as np
import pandas as pd


def make_bars(n_symbols: int = 30, n_days: int = 1500, seed: int = 0, mode: str = "trending",
              start: str = "2016-01-04", crypto: bool = False) -> dict[str, pd.DataFrame]:
    """Correlated fat-tailed prices with a two-state volatility regime.

    mode="trending": every asset has a slowly mean-reverting latent drift (a trend exists);
    mode="random":   zero drift everywhere (a null world: no strategy can have an edge).
    """
    if mode not in ("trending", "random"):
        raise ValueError("mode must be 'trending' or 'random'")
    rng = np.random.default_rng(seed)
    idx = (pd.date_range(start, periods=n_days, freq="D") if crypto
           else pd.bdate_range(start, periods=n_days))
    T = len(idx)

    state = np.zeros(T, dtype=int)
    for t in range(1, T):
        stay = 0.995 if state[t - 1] == 0 else 0.97
        state[t] = state[t - 1] if rng.random() < stay else 1 - state[t - 1]
    mkt_sigma = np.where(state == 0, 0.008, 0.02) * (1.6 if crypto else 1.0)
    mkt_drift = 0.0003 if mode == "trending" else 0.0
    mkt = rng.standard_t(6, T) / np.sqrt(6 / 4) * mkt_sigma + mkt_drift - (0.0006 * state if mode == "trending" else 0.0)

    out: dict[str, pd.DataFrame] = {}
    phi = 0.992
    for i in range(n_symbols):
        beta = rng.uniform(0.6, 1.4)
        idio = rng.uniform(0.010, 0.022) * (1.5 if crypto else 1.0)
        eps = rng.standard_t(5, T) / np.sqrt(5 / 3) * idio
        mu = np.zeros(T)
        if mode == "trending":
            sig_mu = 0.0008 * np.sqrt(1 - phi ** 2)          # stationary drift std ~ 20% p.a.
            shocks = rng.normal(0, sig_mu, T)
            for t in range(1, T):
                mu[t] = phi * mu[t - 1] + shocks[t]
        r = mu + beta * mkt + eps
        p0 = rng.uniform(20, 200)
        close = p0 * np.exp(np.cumsum(r))
        prev = np.r_[p0, close[:-1]]
        gap = rng.normal(0, 0.4 * idio, T)
        open_ = prev * np.exp(gap)
        high = np.maximum(open_, close) * np.exp(np.abs(rng.normal(0, 0.3 * idio, T)))
        low = np.minimum(open_, close) * np.exp(-np.abs(rng.normal(0, 0.3 * idio, T)))
        dollar_vol = rng.uniform(2e7, 2e8)
        volume = dollar_vol / close * rng.lognormal(0, 0.3, T)
        df = pd.DataFrame({"open": open_, "high": high, "low": low, "close": close, "volume": volume},
                          index=pd.DatetimeIndex(idx, name="date"))
        out[f"SYN{i + 1:03d}"] = df
    return out
