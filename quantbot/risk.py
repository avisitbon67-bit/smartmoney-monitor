"""Risk controls that sit around the strategy: drawdown circuit breaker, daily loss limit,
kill switch and pre-trade order checks. These are deliberately simple and independent of the
signal code: if the strategy is wrong, these are what limits the damage."""
from __future__ import annotations

import dataclasses
import math
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from .config import RiskCfg, VenueCfg
from .models import Order, Side, Snapshot


@dataclass
class RiskStatus:
    scale: float          # multiplier applied to the volatility target
    halted: bool
    flatten: bool         # close everything
    no_new_risk: bool     # only reduce-only orders allowed
    drawdown: float
    reason: str = ""


@dataclass
class RiskState:
    peak: float = 0.0
    halted: bool = False
    halted_bar: int = -1
    soft: bool = False
    last_equity: float | None = None
    day: str = ""
    day_start: float | None = None

    def to_json(self) -> dict:
        return dataclasses.asdict(self)

    @classmethod
    def from_json(cls, d: dict | None) -> "RiskState":
        return cls(**d) if d else cls()


class RiskManager:
    def __init__(self, cfg: RiskCfg, state: RiskState | None = None, live: bool = False):
        self.cfg = cfg
        self.state = state or RiskState()
        self.live = live

    def resume(self, equity: float) -> None:
        self.state.halted = False
        self.state.soft = False
        self.state.peak = equity
        self.state.halted_bar = -1

    def update(self, ts, equity: float, bar: int | None = None) -> RiskStatus:
        c, s = self.cfg, self.state
        if not math.isfinite(equity) or equity <= 0:
            s.halted = True
            return RiskStatus(0.0, True, True, True, 1.0, "non-positive equity")
        s.peak = max(s.peak, equity) if s.peak > 0 else equity
        dd = 1.0 - equity / s.peak
        day = pd.Timestamp(ts).strftime("%Y-%m-%d")
        if day != s.day:
            s.day = day
            s.day_start = s.last_equity if s.last_equity else equity
        s.last_equity = equity
        day_ret = equity / s.day_start - 1.0 if s.day_start else 0.0
        no_new = day_ret <= -c.daily_loss_limit

        if s.halted:
            can_auto = (not self.live) or c.auto_resume_live
            if can_auto and c.halt_cooloff_days > 0 and bar is not None and s.halted_bar >= 0 \
                    and bar - s.halted_bar >= c.halt_cooloff_days:
                self.resume(equity)
                dd = 0.0
            else:
                return RiskStatus(0.0, True, True, True, dd, "halted after hard drawdown stop")
        if dd >= c.dd_hard:
            s.halted = True
            s.halted_bar = bar if bar is not None else -1
            return RiskStatus(0.0, True, True, True, dd, f"hard drawdown stop at {dd:.1%}")
        if dd >= c.dd_soft:
            s.soft = True
        elif dd <= c.dd_recover:
            s.soft = False
        scale = c.dd_soft_scale if s.soft else 1.0
        reason = ("soft drawdown: risk scaled" if s.soft else "") + (" | daily loss limit" if no_new else "")
        return RiskStatus(scale, False, False, no_new, dd, reason.strip(" |"))


def kill_requested(state_dir: str | Path, cfg: RiskCfg) -> bool:
    return (Path(state_dir) / cfg.kill_file).exists()


def check_orders(orders: list[Order], snapshots: dict[str, Snapshot], prices: dict[str, float],
                 adv: dict[str, float], cfg: RiskCfg, venues: dict[str, VenueCfg], *,
                 halted: bool = False, no_new_risk: bool = False
                 ) -> tuple[list[Order], list[tuple[Order, str]]]:
    """Pre-trade checks. Oversized orders are clipped (the remainder trades next cycle because the
    bot always re-derives orders from actual positions); malformed or forbidden ones are rejected."""
    approved: list[Order] = []
    rejected: list[tuple[Order, str]] = []
    for o in sorted(orders, key=lambda o: (not o.reduce_only, o.venue, o.symbol)):
        v = venues.get(o.venue)
        snap = snapshots.get(o.venue)
        px = o.ref_price or prices.get(o.symbol)
        if v is None or snap is None or not snap.ok:
            rejected.append((o, "venue unavailable"))
            continue
        if not (math.isfinite(o.qty) and o.qty > 0) or not px or not math.isfinite(px) or px <= 0:
            rejected.append((o, "invalid quantity or price"))
            continue
        if (halted or no_new_risk) and not o.reduce_only:
            rejected.append((o, "halted / no new risk"))
            continue
        if o.side == Side.SELL and not o.reduce_only and not v.supports_short:
            pos = snap.positions.get(o.symbol, 0.0)
            if pos - o.qty < -1e-12:
                rejected.append((o, "venue does not allow shorting"))
                continue
        if o.limit_price and abs(o.limit_price / px - 1.0) > cfg.price_sanity_pct:
            rejected.append((o, f"limit {o.limit_price} is >{cfg.price_sanity_pct:.0%} from last price {px}"))
            continue
        qty = o.qty
        if not o.reduce_only:
            cap = cfg.max_order_pct_equity * snap.equity / px
            if qty > cap:
                qty = cap
            a = adv.get(o.symbol)
            if a and a > 0 and cfg.max_adv_pct > 0:
                qty = min(qty, cfg.max_adv_pct * a / px)
        if not v.fractional:
            qty = math.floor(qty + 1e-9)
        if qty * px < max(cfg.min_notional, v.min_notional) - 1e-9 or qty <= 0:
            if o.reduce_only and o.qty * px >= 1e-9 and qty <= 0:
                qty = o.qty
            else:
                rejected.append((o, "below minimum notional after clipping"))
                continue
        approved.append(dataclasses.replace(o, qty=qty) if qty != o.qty else o)
    if len(approved) > cfg.max_orders_per_cycle:
        for o in approved[cfg.max_orders_per_cycle:]:
            rejected.append((o, "max_orders_per_cycle exceeded"))
        approved = approved[:cfg.max_orders_per_cycle]
    return approved, rejected
