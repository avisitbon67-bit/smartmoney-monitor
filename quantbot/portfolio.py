"""Turn scores into target weights. ``decide()`` is the ONLY place where trading decisions are
made; the backtest engine and the live bot both call it, so they cannot drift apart.

Sizing recipe (all standard, none optimised):
  1. direction from score with hysteresis (enter at +-entry, leave at +-exit), vol-based trailing stop;
  2. inverse-volatility weights, mildly tilted by conviction;
  3. scale the whole book to a volatility target using a one-factor correlation model;
  4. regime / panic haircuts (momentum crashes come from shorting losers in a rebound);
  5. hard caps: per name, gross, net.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Callable

import numpy as np
import pandas as pd

from .config import OverlayCfg, PortfolioCfg, StrategyCfg
from .models import OverlayScore
from .signals import Panel


@dataclass
class Holding:
    direction: int
    entry_date: pd.Timestamp


@dataclass
class StrategyState:
    holdings: dict[str, Holding] = field(default_factory=dict)
    stopped: dict[str, pd.Timestamp] = field(default_factory=dict)
    last_rebalance: pd.Timestamp | None = None

    def to_json(self) -> dict:
        return {
            "holdings": {s: {"d": h.direction, "t": str(h.entry_date.date())} for s, h in self.holdings.items()},
            "stopped": {s: str(t.date()) for s, t in self.stopped.items()},
            "last_rebalance": str(self.last_rebalance.date()) if self.last_rebalance is not None else None,
        }

    @classmethod
    def from_json(cls, d: dict | None) -> "StrategyState":
        if not d:
            return cls()
        return cls(
            holdings={s: Holding(int(v["d"]), pd.Timestamp(v["t"])) for s, v in d.get("holdings", {}).items()},
            stopped={s: pd.Timestamp(t) for s, t in d.get("stopped", {}).items()},
            last_rebalance=pd.Timestamp(d["last_rebalance"]) if d.get("last_rebalance") else None,
        )

    def sync_positions(self, signed_qty: dict[str, float], today: pd.Timestamp, managed: set[str]) -> list[str]:
        """Make the state agree with what the venues really hold (orders can fail or part-fill)."""
        notes = []
        for s in list(self.holdings):
            q = signed_qty.get(s, 0.0)
            if abs(q) < 1e-12 or np.sign(q) != self.holdings[s].direction:
                notes.append(f"state: dropped {s} (venue position {q:+g})")
                del self.holdings[s]
        for s in managed:
            q = signed_qty.get(s, 0.0)
            if abs(q) > 1e-12 and s not in self.holdings:
                self.holdings[s] = Holding(int(np.sign(q)), today)
                notes.append(f"state: adopted {s} ({q:+g})")
        return notes


@dataclass
class Decision:
    targets: dict[str, float] = field(default_factory=dict)      # symbol -> signed weight of sleeve equity
    changed: bool = False
    scores: dict[str, float] = field(default_factory=dict)
    exits: dict[str, str] = field(default_factory=dict)
    entries: list[str] = field(default_factory=list)
    est_vol: float = 0.0
    gross: float = 0.0
    net: float = 0.0
    regime: int = 0
    panic: bool = False
    notes: list[str] = field(default_factory=list)
    state: StrategyState = field(default_factory=StrategyState)


def avg_corr(panel: Panel, t: int, cols: list[int], window: int, prior: float) -> float:
    """Shrunk average pairwise correlation of the given columns over the trailing window."""
    if len(cols) < 3:
        return prior
    lo = max(1, t - window + 1)
    R = panel.logret[lo:t + 1][:, cols]
    ok = np.isfinite(R).all(axis=0)
    R = R[:, ok]
    if R.shape[1] < 3 or R.shape[0] < 20:
        return prior
    C = np.corrcoef(R, rowvar=False)
    n = C.shape[0]
    est = float((C.sum() - np.trace(C)) / (n * (n - 1)))
    return float(min(max(0.5 * est + 0.5 * prior, 0.05), 0.90))


def port_vol(w: np.ndarray, vol: np.ndarray, rho: float) -> float:
    """Annualised volatility under a one-factor model: every pair has correlation ``rho``."""
    a = w * vol
    return math.sqrt(max(0.0, (1.0 - rho) * float(np.sum(a * a)) + rho * float(np.sum(a)) ** 2))


def decide(panel: Panel, t: int, scfg: StrategyCfg, pcfg: PortfolioCfg, state: StrategyState, *,
           overlay: dict[str, OverlayScore] | None = None, ocfg: OverlayCfg | None = None,
           risk_scale: float = 1.0, rebalance: bool = True, allow_new: bool = True,
           current_weights: dict[str, float] | None = None,
           shortable: Callable[[str], bool] | None = None) -> Decision:
    syms = panel.symbols
    N = len(syms)
    ix = {s: j for j, s in enumerate(syms)}
    today = panel.index[t]
    close, vol, sig, core, adv = panel.close[t], panel.vol[t], panel.sigma_d[t], panel.core[t], panel.adv[t]
    reg, panic = int(panel.regime[t]), bool(panel.panic[t])
    cur = current_weights or {}
    use_ov = bool(ocfg and ocfg.enabled and overlay)
    notes: list[str] = []

    ov = np.zeros(N)
    if use_ov:
        for s, o in overlay.items():
            if s in ix:
                ov[ix[s]] = o.combined
    score = core + (ocfg.weight * ov if use_ov else 0.0)
    adv_ok = (adv >= scfg.min_adv_usd) if scfg.min_adv_usd > 0 else np.ones(N, dtype=bool)
    valid = np.isfinite(score) & np.isfinite(vol) & (vol > 0) & np.isfinite(close) & adv_ok

    new_state = StrategyState(holdings=dict(state.holdings), stopped=dict(state.stopped),
                              last_rebalance=state.last_rebalance)
    exits: dict[str, str] = {}
    keep: dict[str, int] = {}
    carry: dict[str, float] = {}

    # ---- 1) protective stops (checked on every bar) and carried positions without usable data
    for s, h in state.holdings.items():
        j = ix.get(s)
        if j is None or not valid[j]:
            keep[s] = h.direction
            carry[s] = cur.get(s, 0.0)
            notes.append(f"no usable data for held {s}: position carried unchanged")
            continue
        ep = min(max(int(panel.index.searchsorted(h.entry_date)), 0), t)
        seg = panel.close[ep:t + 1, j]
        seg = seg[np.isfinite(seg)]
        # The distance uses the volatility known BEFORE today's bar. With today's sigma a gap shock would
        # inflate the 20-day std in the same breath and widen the very stop that is supposed to catch it.
        sg = panel.sigma_d[t - 1, j] if t > 0 else sig[j]
        if not (np.isfinite(sg) and sg > 0):
            sg = sig[j]
        dist = scfg.stop_sigma_mult * sg * math.sqrt(scfg.stop_horizon)
        hit = False
        if seg.size:
            hit = (math.log(close[j] / seg.max()) < -dist) if h.direction > 0 else (math.log(close[j] / seg.min()) > dist)
        if hit:
            exits[s] = "stop"
            new_state.stopped[s] = today
            new_state.holdings.pop(s, None)
        else:
            keep[s] = h.direction

    d = Decision(scores={syms[j]: float(score[j]) for j in range(N) if np.isfinite(score[j])},
                 regime=reg, panic=panic, notes=notes)

    if not rebalance:
        if not exits:
            d.state = new_state
            return d
        d.targets = {s: w for s, w in cur.items() if s not in exits and abs(w) > 0}
        d.exits, d.changed, d.state = exits, True, new_state
        d.gross = sum(abs(w) for w in d.targets.values())
        d.net = sum(d.targets.values())
        return d

    # ---- 2) signal exits (hysteresis)
    for s in list(keep):
        j = ix.get(s)
        if s in carry or j is None:
            continue
        sc, dirn = score[j], keep[s]
        if not ((dirn > 0 and sc > scfg.exit_threshold) or (dirn < 0 and sc < -scfg.exit_threshold)):
            exits[s] = "signal"
            del keep[s]

    # ---- 3) entries
    long_thr = scfg.entry_threshold + (scfg.regime_extra if reg < 0 else 0.0)
    short_thr = scfg.entry_threshold + (scfg.regime_extra if reg > 0 else 0.0)

    def cooled(s: str) -> bool:
        st = state.stopped.get(s)
        return st is None or (t - int(panel.index.searchsorted(st))) >= scfg.cooldown_bars

    cand_long: list[tuple[float, str]] = []
    cand_short: list[tuple[float, str]] = []
    if allow_new:
        for j, s in enumerate(syms):
            if not valid[j] or s in keep or exits.get(s) == "stop" or not cooled(s):
                continue
            sc, o = score[j], (overlay or {}).get(s) if use_ov else None
            if sc >= long_thr:
                if use_ov and ocfg.veto_long_options < 0 and o is not None and o.options <= ocfg.veto_long_options:
                    notes.append(f"veto long {s}: bearish options flow")
                    continue
                cand_long.append((sc, s))
            elif scfg.allow_short and sc <= -short_thr and not panic and (shortable is None or shortable(s)):
                if use_ov and ocfg.veto_short_insider > 0 and o is not None and o.insider >= ocfg.veto_short_insider:
                    notes.append(f"veto short {s}: insider buying cluster")
                    continue
                cand_short.append((-sc, s))
    cand_long.sort(reverse=True)
    cand_short.sort(reverse=True)

    longs = [s for s, dr in keep.items() if dr > 0]
    shorts = [s for s, dr in keep.items() if dr < 0]
    for lst, cap, sign in ((longs, scfg.max_longs, 1), (shorts, scfg.max_shorts, -1)):
        if len(lst) > cap:
            lst.sort(key=lambda s: sign * score[ix[s]] if s in ix and np.isfinite(score[ix[s]]) else -9)
            for s in lst[:len(lst) - cap]:
                exits[s] = "max_positions"
                keep.pop(s, None)
            del lst[:len(lst) - cap]
    entries: list[str] = []
    for _, s in cand_long[:max(0, scfg.max_longs - len(longs))]:
        longs.append(s)
        entries.append(s)
    for _, s in cand_short[:max(0, scfg.max_shorts - len(shorts))]:
        shorts.append(s)
        entries.append(s)

    # ---- 4) sizing
    sel = {s: 1 for s in longs}
    sel.update({s: -1 for s in shorts})
    live = [s for s in sel if s in ix and valid[ix[s]] and s not in carry]
    idx = [ix[s] for s in live]
    w = np.zeros(0)
    rho = pcfg.corr_prior
    if idx:
        dirs = np.array([sel[s] for s in live], dtype=float)
        v = np.maximum(vol[idx], pcfg.vol_floor)
        conv = pcfg.conviction_floor + 0.5 * np.minimum(np.abs(score[idx]), 1.0)
        raw = dirs * conv / v
        rho = avg_corr(panel, t, idx, pcfg.corr_window, pcfg.corr_prior)
        pv = port_vol(raw, v, rho)
        k = pcfg.target_vol * max(risk_scale, 0.0) / pv if pv > 0 else 0.0
        w = k * raw
        if reg < 0:
            w[dirs > 0] *= scfg.long_scale_bear
        if reg > 0:
            w[dirs < 0] *= scfg.short_scale_bull
        if panic:
            w[dirs < 0] *= scfg.panic_short_scale
        w = np.clip(w, -pcfg.max_weight, pcfg.max_weight)
        carry_gross = sum(abs(x) for x in carry.values())
        gross = np.abs(w).sum() + carry_gross
        if gross > pcfg.max_gross and gross > 0:
            w = w * max(pcfg.max_gross - carry_gross, 0.0) / max(np.abs(w).sum(), 1e-12)
        net = w.sum() + sum(carry.values())
        L, S = w[w > 0].sum(), -w[w < 0].sum()
        if net > pcfg.max_net and L > 0:
            w[w > 0] *= max((S + pcfg.max_net - sum(carry.values())) / L, 0.0)
        elif net < -pcfg.max_net and S > 0:
            w[w < 0] *= max((L + pcfg.max_net + sum(carry.values())) / S, 0.0)
        w[np.abs(w) < pcfg.min_weight] = 0.0

    targets: dict[str, float] = {s: float(x) for s, x in zip(live, w) if x != 0.0}
    targets.update({s: x for s, x in carry.items() if x != 0.0})
    for s in live:
        if s not in targets and s in state.holdings:
            exits.setdefault(s, "tiny")
    entries = [s for s in entries if s in targets]

    for s in list(new_state.holdings):
        if s not in targets:
            new_state.holdings.pop(s)
    for s, x in targets.items():
        dr = 1 if x > 0 else -1
        prev = new_state.holdings.get(s)
        if prev is None or prev.direction != dr:
            new_state.holdings[s] = Holding(dr, today)
    new_state.last_rebalance = today

    arr_w = np.array([targets.get(s, 0.0) for s in live]) if live else np.zeros(0)
    d.targets, d.changed, d.exits, d.entries, d.state = targets, True, exits, entries, new_state
    d.est_vol = port_vol(arr_w, np.maximum(vol[idx], pcfg.vol_floor), rho) if idx else 0.0
    d.gross = float(sum(abs(x) for x in targets.values()))
    d.net = float(sum(targets.values()))
    return d
