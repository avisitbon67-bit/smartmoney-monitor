"""Splitting capital across exchanges / brokers.

Two separate questions are answered here:

1. VenueAllocator - where SHOULD the money sit?  Target share per venue from the configured
   weights, clipped by min/max shares (counterparty cap: never keep more than ``max_share`` of the
   capital at one venue) and re-normalised, healthy venues only. Actual cash moves between
   venues are manual (the bot must not hold withdrawal rights), so the allocator reports drift and
   suggests transfers instead of performing them.

2. route_targets / make_orders - given a target portfolio, which venue holds which position?
   Each position is split across the eligible venues in proportion to their equity, then each
   venue is capped at ``equity * max_leverage``; overflow moves to venues with spare capacity.
"""
from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass, field

import numpy as np

from .brokers import Broker
from .config import VenueCfg
from .models import Order, Side, Snapshot


@dataclass
class VenueRuntime:
    cfg: VenueCfg
    broker: Broker
    snapshot: Snapshot | None = None
    healthy: bool = True
    message: str = ""

    @property
    def name(self) -> str:
        return self.cfg.name


@dataclass
class Transfer:
    src: str
    dst: str
    amount: float


@dataclass
class DriftReport:
    total: float
    rows: dict[str, dict[str, float]] = field(default_factory=dict)
    transfers: list[Transfer] = field(default_factory=list)


class VenueAllocator:
    def __init__(self, venues: list[VenueCfg]):
        self.venues = [v for v in venues if v.enabled]

    def shares(self, healthy: dict[str, bool] | None = None) -> dict[str, float]:
        active = [v for v in self.venues if (healthy or {}).get(v.name, True)]
        if not active:
            return {}
        base = {v.name: max(v.weight, 0.0) for v in active}
        tot = sum(base.values())
        if tot <= 0:
            base = {k: 1.0 for k in base}
            tot = float(len(base))
        w = {k: x / tot for k, x in base.items()}
        lo = {v.name: v.min_share for v in active}
        hi = {v.name: v.max_share for v in active}
        for _ in range(100):
            w = {k: min(max(x, lo[k]), hi[k]) for k, x in w.items()}
            gap = 1.0 - sum(w.values())
            if abs(gap) < 1e-12:
                break
            movable = [k for k in w if (gap > 0 and w[k] < hi[k] - 1e-12) or (gap < 0 and w[k] > lo[k] + 1e-12)]
            if not movable:
                break
            bs = sum(base[k] for k in movable)
            for k in movable:
                w[k] += gap * (base[k] / bs if bs > 0 else 1.0 / len(movable))
        return w

    def drift(self, equities: dict[str, float], healthy: dict[str, bool] | None = None,
              tolerance: float = 0.05) -> DriftReport:
        ok = {k: v for k, v in equities.items() if (healthy or {}).get(k, True)}
        total = float(sum(ok.values()))
        rep = DriftReport(total=total)
        if total <= 0:
            return rep
        target = self.shares(healthy)
        surplus, deficit = {}, {}
        for k, eq in ok.items():
            t = target.get(k, 0.0) * total
            d = (eq - t) / total
            rep.rows[k] = {"equity": eq, "target": t, "share": eq / total, "target_share": target.get(k, 0.0), "drift": d}
            if d > tolerance:
                surplus[k] = eq - t
            elif d < -tolerance:
                deficit[k] = t - eq
        for s, sv in sorted(surplus.items(), key=lambda x: -x[1]):
            for d_, dv in sorted(deficit.items(), key=lambda x: -x[1]):
                amt = min(sv, dv)
                if amt > 0:
                    rep.transfers.append(Transfer(s, d_, round(amt, 2)))
                    sv -= amt
                    deficit[d_] -= amt
                if sv <= 1e-9:
                    break
        return rep


def _can_trade(v: VenueCfg, symbol: str) -> bool:
    return (not v.symbols) or symbol in v.symbols


def route_targets(targets: dict[str, float], sleeve_equity: float, venues: list[VenueRuntime],
                  prices: dict[str, float], asset_class: str) -> tuple[dict[str, dict[str, float]], list[str]]:
    """Return ({venue: {symbol: target signed qty}}, notes). ``targets`` are signed weights of sleeve equity."""
    notes: list[str] = []
    elig = [v for v in venues if v.cfg.asset_class == asset_class and v.cfg.enabled and v.healthy
            and v.snapshot is not None and v.snapshot.ok and v.snapshot.equity > 0]
    cap = {v.name: v.snapshot.equity * v.cfg.max_leverage for v in elig}
    alloc: dict[str, dict[str, float]] = {v.name: {} for v in elig}
    by_name = {v.name: v for v in elig}

    def eligible_for(sym: str, notional: float) -> list[VenueRuntime]:
        return [v for v in elig if _can_trade(v.cfg, sym) and (notional >= 0 or v.cfg.supports_short)]

    for sym, w in targets.items():
        notional = w * sleeve_equity
        ev = eligible_for(sym, notional)
        if not ev:
            notes.append(f"no eligible venue for {sym} ({'short' if notional < 0 else 'long'})")
            continue
        tot = sum(v.snapshot.equity for v in ev)
        for v in ev:
            alloc[v.name][sym] = notional * v.snapshot.equity / tot

    def gross(name: str) -> float:
        return sum(abs(x) for x in alloc[name].values())

    for _ in range(3):
        spill: dict[str, float] = {}
        for name in alloc:
            g = gross(name)
            if g > cap[name] * (1 + 1e-9):
                f = cap[name] / g
                for s, x in alloc[name].items():
                    spill[s] = spill.get(s, 0.0) + x * (1 - f)
                    alloc[name][s] = x * f
        if not spill:
            break
        for sym, cut in spill.items():
            ev = [v for v in eligible_for(sym, cut) if cap[v.name] - gross(v.name) > 1e-9]
            room = sum(cap[v.name] - gross(v.name) for v in ev)
            if room <= 0:
                notes.append(f"capacity shortfall on {sym}: {abs(cut):,.0f} not placed")
                continue
            if room < abs(cut) - 1e-6:
                notes.append(f"capacity shortfall on {sym}: {abs(cut) - room:,.0f} not placed")
            for v in ev:
                share = (cap[v.name] - gross(v.name)) / room
                alloc[v.name][sym] = alloc[v.name].get(sym, 0.0) + cut * min(share, 1.0) * min(1.0, room / max(abs(cut), 1e-9))

    out: dict[str, dict[str, float]] = {}
    for name, d in alloc.items():
        out[name] = {}
        frac = by_name[name].cfg.fractional
        for sym, notional in d.items():
            px = prices.get(sym)
            if not px or not math.isfinite(px) or px <= 0:
                notes.append(f"no price for {sym}")
                continue
            q = notional / px
            out[name][sym] = q if frac else float(np.trunc(q))
    return out, notes


def _client_id(day: str, venue: str, symbol: str, side: str, qty: float) -> str:
    h = hashlib.sha1(f"{venue}|{symbol}|{side}|{qty:.8f}".encode()).hexdigest()[:14]
    return f"qb{day.replace('-', '')}{h}"[:32]


def make_orders(v: VenueRuntime, target_qty: dict[str, float], managed: set[str], prices: dict[str, float],
                band: float, day: str, tag: str = "rebalance", flatten: bool = False) -> tuple[list[Order], list[str]]:
    """Orders that move the venue from its ACTUAL positions (plus open orders) to the target.

    Only symbols in ``managed`` are ever touched: anything else in the account is left alone.
    A sign flip is executed as close-first; the opposite leg is opened on the next cycle."""
    snap = v.snapshot
    assert snap is not None
    orders: list[Order] = []
    notes: list[str] = []
    syms = set(target_qty) | {s for s in snap.positions if s in managed}
    for s in sorted(syms):
        tq = 0.0 if flatten else target_qty.get(s, 0.0)
        pos = snap.positions.get(s, 0.0)
        pend = snap.pending.get(s, 0.0)
        px = prices.get(s)
        if not px or not math.isfinite(px) or px <= 0:
            if abs(pos) > 0:
                notes.append(f"{v.name}: no price for {s}, cannot rebalance")
            continue
        if pos != 0 and tq != 0 and np.sign(pos) != np.sign(tq):
            tq = 0.0
            notes.append(f"{v.name}: {s} flips sign; closing first")
        delta = tq - (pos + pend)
        if pos != 0 and tq != 0 and np.sign(pos) == np.sign(tq) and abs(delta) * px / max(snap.equity, 1e-9) < band:
            continue
        if abs(delta) * px < v.cfg.min_notional:
            continue
        qty = abs(delta) if v.cfg.fractional else float(math.floor(abs(delta) + 1e-9))
        if qty <= 0:
            continue
        side = Side.BUY if delta > 0 else Side.SELL
        reduce_only = pos != 0 and np.sign(delta) != np.sign(pos) and qty <= abs(pos) + 1e-9
        orders.append(Order(venue=v.name, symbol=s, side=side, qty=qty, reduce_only=bool(reduce_only),
                            client_id=_client_id(day, v.name, s, side.value, qty), tag=tag, ref_price=px))
    return orders, notes
