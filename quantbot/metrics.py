"""Performance statistics, including the Probabilistic and Deflated Sharpe Ratios
(Bailey & Lopez de Prado, 2012/2014), which correct a Sharpe ratio for sample length,
fat tails/skew and the number of strategy variants that were tried."""
from __future__ import annotations

import math
from statistics import NormalDist

import numpy as np
import pandas as pd

_N = NormalDist()
_EULER = 0.5772156649015329


def perf_metrics(equity: pd.Series, ann: int = 252, rf: float = 0.0) -> dict:
    eq = equity.dropna()
    if len(eq) < 3:
        return {"days": len(eq)}
    r = eq.pct_change().dropna()
    n = len(r)
    years = max((eq.index[-1] - eq.index[0]).days / 365.25, n / ann, 1e-9) if isinstance(eq.index, pd.DatetimeIndex) else n / ann
    cagr = (eq.iloc[-1] / eq.iloc[0]) ** (1.0 / years) - 1.0 if eq.iloc[0] > 0 and eq.iloc[-1] > 0 else -1.0
    vol = float(r.std(ddof=1) * math.sqrt(ann)) if n > 1 else 0.0
    ex = r - rf / ann
    sharpe = float(ex.mean() / r.std(ddof=1) * math.sqrt(ann)) if r.std(ddof=1) > 0 else 0.0
    dn = r[r < 0]
    dd_dev = math.sqrt(float((dn ** 2).sum() / n)) if n else 0.0
    sortino = float(ex.mean() / dd_dev * math.sqrt(ann)) if dd_dev > 0 else 0.0
    peak = eq.cummax()
    dd = eq / peak - 1.0
    maxdd = float(dd.min())
    underwater = (dd < 0).astype(int)
    longest = cur = 0
    for u in underwater.to_numpy():
        cur = cur + 1 if u else 0
        longest = max(longest, cur)
    return {
        "days": n, "years": round(years, 2), "total_return": float(eq.iloc[-1] / eq.iloc[0] - 1.0),
        "cagr": float(cagr), "vol": vol, "sharpe": sharpe, "sortino": sortino,
        "max_drawdown": maxdd, "calmar": float(cagr / abs(maxdd)) if maxdd < 0 else 0.0,
        "longest_underwater_days": int(longest), "best_day": float(r.max()), "worst_day": float(r.min()),
        "psr_vs_0": psr(r), "skew": float(r.skew()) if n > 2 else 0.0, "kurtosis": float(r.kurt() + 3.0) if n > 3 else 3.0,
    }


def psr(returns: pd.Series | np.ndarray, sr_benchmark: float = 0.0) -> float:
    """Probability that the true (per-period) Sharpe exceeds ``sr_benchmark``."""
    r = np.asarray(returns, dtype=float)
    r = r[np.isfinite(r)]
    n = len(r)
    if n < 10 or r.std(ddof=1) == 0:
        return 0.5
    sr = r.mean() / r.std(ddof=1)
    m = r - r.mean()
    s2 = (m ** 2).mean()
    skew = (m ** 3).mean() / s2 ** 1.5
    kurt = (m ** 4).mean() / s2 ** 2
    denom = 1.0 - skew * sr + (kurt - 1.0) / 4.0 * sr ** 2
    if denom <= 0:
        return 0.5
    z = (sr - sr_benchmark) * math.sqrt(n - 1) / math.sqrt(denom)
    return float(_N.cdf(z))


def expected_max_sharpe(n_trials: int, var_sr: float) -> float:
    """Expected maximum per-period Sharpe among ``n_trials`` skill-less strategies."""
    if n_trials <= 1:
        return 0.0
    return math.sqrt(var_sr) * ((1 - _EULER) * _N.inv_cdf(1 - 1.0 / n_trials)
                                + _EULER * _N.inv_cdf(1 - 1.0 / (n_trials * math.e)))


def dsr(returns: pd.Series | np.ndarray, n_trials: int, var_sr: float | None = None) -> float:
    """Deflated Sharpe ratio: PSR against the best Sharpe you would expect from luck after
    trying ``n_trials`` variants. Below ~0.95 you should not believe the backtest."""
    r = np.asarray(returns, dtype=float)
    r = r[np.isfinite(r)]
    n = max(len(r), 2)
    v = var_sr if var_sr is not None else 1.0 / n
    return psr(r, sr_benchmark=expected_max_sharpe(n_trials, v))


def format_metrics(m: dict) -> str:
    if "cagr" not in m:
        return "not enough data"
    return (f"CAGR {m['cagr']:+.1%} | vol {m['vol']:.1%} | Sharpe {m['sharpe']:.2f} | Sortino {m['sortino']:.2f} | "
            f"maxDD {m['max_drawdown']:.1%} | Calmar {m['calmar']:.2f} | PSR(>0) {m['psr_vs_0']:.2f} | "
            f"{m['years']}y")
