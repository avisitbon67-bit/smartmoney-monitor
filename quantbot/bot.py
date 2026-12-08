"""The runner: one ``run_cycle()`` = load data -> snapshot venues -> risk checks -> decide ->
route across venues -> pre-trade checks -> submit -> persist.

Safety interlocks (all enforced here, not in the CLI):
* mode "paper" refuses to start if ANY venue is a live (real-money) account;
* mode "live" additionally needs general.live_enabled = true, env QUANTBOT_ALLOW_LIVE=YES and the
  --i-accept-the-risk flag;
* the bot only ever touches symbols in its configured universe (the rest of the account is ignored);
* orders are always derived from ACTUAL positions + open orders, so restarts and repeated runs never
  double-trade, and failed orders are simply retried next cycle;
* if any venue is unreachable the drawdown logic is not updated (partial equity would fake a
  drawdown) and no new risk is taken.
"""
from __future__ import annotations

import logging
import os
from collections import defaultdict

import numpy as np
import pandas as pd

from .brokers import PaperBroker, make_broker
from .config import ASSET_CLASSES, Config
from .data import make_provider, stale_symbols
from .models import Order
from .portfolio import StrategyState, decide
from .risk import RiskManager, RiskState, RiskStatus, check_orders, kill_requested
from .signals import build_panel
from .store import Store
from .venues import VenueAllocator, VenueRuntime, make_orders, route_targets

log = logging.getLogger(__name__)


class LiveGateError(RuntimeError):
    pass


class Bot:
    def __init__(self, cfg: Config, store: Store, *, brokers: dict | None = None, providers: dict | None = None,
                 overlay=None, live_confirmed: bool = False):
        self.cfg, self.store, self.overlay = cfg, store, overlay
        self.providers = dict(providers or {})
        self.live_confirmed = live_confirmed
        brokers = brokers or {}
        self.venues: list[VenueRuntime] = []
        for vc in cfg.venues:
            if vc.enabled:
                self.venues.append(VenueRuntime(vc, brokers.get(vc.name) or make_broker(vc, cfg.general, cfg.costs, store)))
        self._interlocks()
        self.rm = RiskManager(cfg.risk, RiskState.from_json(store.kv_get("risk_state")), live=True)
        self.allocator = VenueAllocator(cfg.venues)

    # ------------------------------------------------------------------ safety
    def _interlocks(self) -> None:
        mode = self.cfg.general.mode
        real = [v.name for v in self.venues if not v.broker.is_paper]
        if mode == "backtest":
            raise LiveGateError("mode=backtest cannot be used with the runner; use `quantbot backtest`")
        if not self.venues:
            raise LiveGateError("no enabled venues configured")
        if mode == "paper" and real:
            raise LiveGateError(f"mode=paper but these venues are REAL-MONEY accounts: {real}. "
                                "Use paper/testnet credentials, or set mode=live deliberately.")
        if mode == "live" and real:
            if not self.cfg.general.live_enabled:
                raise LiveGateError("live trading blocked: set general.live_enabled = true")
            if os.environ.get("QUANTBOT_ALLOW_LIVE") != "YES":
                raise LiveGateError("live trading blocked: set environment variable QUANTBOT_ALLOW_LIVE=YES")
            if not self.live_confirmed:
                raise LiveGateError("live trading blocked: pass --i-accept-the-risk")

    # ------------------------------------------------------------------ data
    def _provider(self, ac: str):
        if ac not in self.providers:
            g, kw = self.cfg.general, {}
            if g.data_source == "ccxt":
                v = next((v for v in self.cfg.venues if v.kind == "ccxt" and v.asset_class == ac), None)
                if v:
                    kw = {"exchange_id": v.params.get("exchange", "binance"),
                          "market_type": v.params.get("market_type", "swap"), "symbol_map": v.symbol_map}
            self.providers[ac] = make_provider(g.data_source, g.data_dir, ac, **kw)
        return self.providers[ac]

    def _bar_forming(self, ac: str, now: pd.Timestamp) -> bool:
        """True while the daily bar dated ``now`` cannot be final yet: crypto trades 24/7 (the UTC day is
        open until it ends); equities are final only after the close (``general.bar_close_utc_hour``)."""
        if ac == "crypto":
            return True
        return now.hour < self.cfg.general.bar_close_utc_hour

    def _load_sleeve(self, ac: str, syms: list[str], now: pd.Timestamp, notes: list[str]) -> dict | None:
        scfg = self.cfg.strategy_for(ac)
        start = (now - pd.Timedelta(days=int(365 * 3.2))).strftime("%Y-%m-%d")
        provider = self._provider(ac)
        try:
            bars = provider.get_bars(syms, start=start)
        except Exception as exc:  # noqa: BLE001
            notes.append(f"{ac}: data error: {exc}")
            return None
        if self._bar_forming(ac, now):                       # decisions use COMPLETED daily bars only
            today = now.normalize()
            bars = {s: (d.iloc[:-1] if len(d) and d.index[-1] >= today else d) for s, d in bars.items()}
            bars = {s: d for s, d in bars.items() if len(d)}
        bad = set(stale_symbols(bars, now, self.cfg.general.max_stale_days)) | {s for s in syms if s not in bars}
        if bad:
            notes.append(f"{ac}: {len(bad)} symbol(s) stale/missing and skipped: {sorted(bad)[:10]}")
        bars = {s: d for s, d in bars.items() if s not in bad}
        if len(bars) < max(3, int(0.75 * len(syms))):
            notes.append(f"{ac}: too much missing/stale data ({len(bars)}/{len(syms)}): sleeve skipped")
            return None
        bench = None
        if scfg.benchmark:
            try:
                b = provider.get_bars([scfg.benchmark], start=start)
                bench = b[scfg.benchmark]["close"] if scfg.benchmark in b else None
            except Exception as exc:  # noqa: BLE001
                notes.append(f"{ac}: benchmark data error: {exc}")
        panel = build_panel(bars, scfg, bench)
        t = panel.n_bars - 1
        if t < panel.warmup(scfg):
            notes.append(f"{ac}: only {panel.n_bars} bars of history, need {panel.warmup(scfg)}")
            return None
        prices = {s: float(panel.close[t, j]) for j, s in enumerate(panel.symbols) if np.isfinite(panel.close[t, j])}
        adv = {s: float(panel.adv[t, j]) for j, s in enumerate(panel.symbols) if np.isfinite(panel.adv[t, j])}
        return {"panel": panel, "t": t, "prices": prices, "adv": adv, "scfg": scfg, "managed": set(syms)}

    # ------------------------------------------------------------------ cycle
    def run_cycle(self, *, dry_run: bool = False, now=None, force_rebalance: bool = False) -> dict:
        cfg, g = self.cfg, self.cfg.general
        now = pd.Timestamp(now) if now is not None else pd.Timestamp.now(tz="UTC").tz_localize(None)
        day, today = now.strftime("%Y-%m-%d"), now.normalize()
        rep: dict = {"asof": day, "dry_run": dry_run, "notes": [], "sleeves": {}, "orders": [], "rejected": [],
                     "venues": {}, "mode": g.mode}
        notes: list[str] = rep["notes"]

        sleeves: dict[str, dict | None] = {}
        for ac in ASSET_CLASSES:
            syms = list(cfg.universe.get(ac, []))
            if syms and any(v.cfg.asset_class == ac for v in self.venues):
                sleeves[ac] = self._load_sleeve(ac, syms, now, notes)

        for v in self.venues:
            sl = sleeves.get(v.cfg.asset_class)
            if sl and isinstance(v.broker, PaperBroker):
                v.broker.set_prices(sl["prices"])
            v.snapshot = v.broker.snapshot()
            v.healthy, v.message = v.snapshot.ok, v.snapshot.message
            rep["venues"][v.name] = {"equity": round(v.snapshot.equity, 2), "ok": v.healthy,
                                     "positions": len(v.snapshot.positions), "msg": v.message}

        kill = kill_requested(g.state_dir, cfg.risk)
        all_ok = all(v.healthy for v in self.venues)
        total_eq = float(sum(v.snapshot.equity for v in self.venues if v.healthy))
        if all_ok:
            status = self.rm.update(now, total_eq)
        else:
            bad = [v.name for v in self.venues if not v.healthy]
            notes.append(f"venue(s) unhealthy {bad}: risk state not updated, no new risk this cycle")
            status = RiskStatus(1.0, self.rm.state.halted, self.rm.state.halted, True, 0.0, "venue unhealthy")
        if status.reason:
            notes.append(f"risk: {status.reason}")
        flatten = status.flatten or (kill and cfg.risk.kill_action == "flatten")
        if kill:
            notes.append(f"KILL file present -> {cfg.risk.kill_action}")
        stop_all = kill and cfg.risk.kill_action == "halt"
        rep["equity_total"], rep["drawdown"] = round(total_eq, 2), round(status.drawdown, 4)

        all_orders: list[Order] = []
        prices_all: dict[str, float] = {}
        adv_all: dict[str, float] = {}
        sleeve_state: dict[str, StrategyState] = {}
        sleeve_prev: dict[str, StrategyState] = {}
        sleeve_of_order: dict[str, str] = {}
        vmap = {v.name: v for v in self.venues}

        for ac, sl in sleeves.items():
            if sl is None or stop_all:
                continue
            vs = [v for v in self.venues if v.cfg.asset_class == ac and v.healthy]
            sleeve_eq = float(sum(v.snapshot.equity for v in vs))
            if sleeve_eq <= 0:
                continue
            panel, t, prices, scfg = sl["panel"], sl["t"], sl["prices"], sl["scfg"]
            prices_all.update(prices)
            adv_all.update(sl["adv"])
            signed: dict[str, float] = defaultdict(float)
            for v in vs:
                for s, q in v.snapshot.positions.items():
                    if s in sl["managed"]:
                        signed[s] += q
            prev = StrategyState.from_json(self.store.kv_get(f"strategy_state:{ac}"))
            state = StrategyState.from_json(prev.to_json())
            notes += state.sync_positions(dict(signed), today, sl["managed"])
            sleeve_prev[ac] = prev

            if flatten:
                targets: dict[str, float] = {}
                dec = None
            else:
                last = state.last_rebalance
                rebalance = force_rebalance or last is None or \
                    (t - int(panel.index.searchsorted(last))) >= scfg.rebalance_every
                ov = None
                if cfg.overlay.enabled and self.overlay is not None:
                    try:
                        ov = self.overlay.scores(panel.symbols, now.date())
                    except Exception as exc:  # noqa: BLE001
                        notes.append(f"{ac}: overlay failed ({exc}); trading on core signal only")
                    else:
                        self.store.log_overlay(day, ov) if not dry_run else None
                cur_w = {s: q * prices[s] / sleeve_eq for s, q in signed.items() if s in prices and q != 0}
                dec = decide(panel, t, scfg, cfg.portfolio, state, overlay=ov, ocfg=cfg.overlay,
                             risk_scale=status.scale, rebalance=rebalance, allow_new=not status.no_new_risk,
                             current_weights=cur_w,
                             shortable=lambda s, vs=vs: any(x.cfg.supports_short and (not x.cfg.symbols or s in x.cfg.symbols) for x in vs))
                sleeve_state[ac] = dec.state
                targets = dec.targets
                rep["sleeves"][ac] = {
                    "bar": str(panel.index[t].date()), "rebalance": rebalance, "regime": dec.regime, "panic": dec.panic,
                    "entries": dec.entries, "exits": dec.exits, "gross": round(dec.gross, 3), "net": round(dec.net, 3),
                    "est_vol": round(dec.est_vol, 3), "targets": {k: round(v, 4) for k, v in sorted(dec.targets.items())},
                    "notes": dec.notes[:10]}
                if not dry_run and dec.changed:
                    self.store.log_signals(day, ac, dec.scores, dec.targets)
                if not rebalance and not dec.changed:
                    continue            # quiet day: no stop was hit, nothing to trade

            if flatten:
                rep["sleeves"][ac] = {"bar": str(panel.index[t].date()), "flatten": True}
                tq = {v.name: {} for v in vs}
            elif not rebalance:
                # exit-only day (a stop was hit): close those names where they sit, touch nothing else
                tq = {v.name: {s: (0.0 if s in dec.exits else q + v.snapshot.pending.get(s, 0.0))
                               for s, q in v.snapshot.positions.items() if s in sl["managed"]} for v in vs}
            else:
                tq, rnotes = route_targets(targets, sleeve_eq, vs, prices, ac)
                notes += rnotes
            for v in vs:
                orders, onotes = make_orders(v, tq.get(v.name, {}), sl["managed"], prices, cfg.portfolio.rebalance_band,
                                             day, tag="flatten" if flatten else "rebalance", flatten=flatten)
                notes += onotes
                all_orders += orders
                for o in orders:
                    sleeve_of_order[o.client_id] = ac

        approved, rejected = check_orders(
            all_orders, {v.name: v.snapshot for v in self.venues}, prices_all, adv_all, cfg.risk,
            {v.name: v.cfg for v in self.venues}, halted=False, no_new_risk=status.no_new_risk and not flatten)
        rep["rejected"] = [{"venue": o.venue, "symbol": o.symbol, "side": o.side.value, "qty": o.qty, "why": why}
                           for o, why in rejected]
        failed_sleeves: set[str] = set()
        for o in approved:
            row = {"venue": o.venue, "symbol": o.symbol, "side": o.side.value, "qty": round(o.qty, 6),
                   "reduce_only": o.reduce_only, "ref_price": o.ref_price}
            if dry_run:
                row["status"] = "dry-run"
            else:
                res = vmap[o.venue].broker.submit(o)
                self.store.log_order(now.isoformat(), o, res)
                row.update(status=res.status, ok=res.ok, msg=res.message)
                if not res.ok:
                    failed_sleeves.add(sleeve_of_order.get(o.client_id, ""))
                    notes.append(f"order failed {o.venue} {o.side.value} {o.qty:g} {o.symbol}: {res.message}")
            rep["orders"].append(row)

        if not dry_run:
            for ac, st in sleeve_state.items():
                # if anything failed, keep the previous state so the same decisions are retried next cycle
                self.store.kv_set(f"strategy_state:{ac}", (sleeve_prev[ac] if ac in failed_sleeves else st).to_json())
            self.store.kv_set("risk_state", self.rm.state.to_json())
            for v in self.venues:
                if isinstance(v.broker, PaperBroker):
                    v.broker.save()
                if v.snapshot and v.healthy:
                    self.store.log_equity(now.isoformat(), v.name, v.snapshot.equity, v.snapshot.cash)

        d = self.allocator.drift({v.name: v.snapshot.equity for v in self.venues if v.snapshot},
                                 {v.name: v.healthy for v in self.venues})
        rep["capital_split"] = {k: {"share": round(r["share"], 3), "target": round(r["target_share"], 3)} for k, r in d.rows.items()}
        rep["transfer_suggestions"] = [f"move {t.amount:,.0f} from {t.src} to {t.dst} (manually)" for t in d.transfers]
        return rep

    # ------------------------------------------------------------------ misc
    def resume(self) -> float:
        eq = float(sum(v.broker.snapshot().equity for v in self.venues))
        self.rm.resume(eq)
        self.store.kv_set("risk_state", self.rm.state.to_json())
        return eq


def format_report(rep: dict) -> str:
    L = [f"== cycle {rep['asof']}  mode={rep['mode']}{'  (DRY RUN)' if rep['dry_run'] else ''} =="]
    L.append(f"equity {rep.get('equity_total', 0):,.2f}   drawdown {rep.get('drawdown', 0):.1%}")
    for k, v in rep["venues"].items():
        L.append(f"  venue {k:12s} equity {v['equity']:>12,.2f}  positions {v['positions']:>3d}  {'OK' if v['ok'] else 'UNHEALTHY'} {v['msg']}")
    if rep.get("capital_split"):
        L.append("  capital split: " + ", ".join(f"{k} {v['share']:.0%} (target {v['target']:.0%})" for k, v in rep["capital_split"].items()))
    for s in rep.get("transfer_suggestions", []):
        L.append(f"  ! {s}")
    for ac, s in rep["sleeves"].items():
        if s.get("flatten"):
            L.append(f"  sleeve {ac}: FLATTEN")
            continue
        L.append(f"  sleeve {ac}: bar {s['bar']} regime {s['regime']:+d}{' PANIC' if s['panic'] else ''} "
                 f"rebalance={s['rebalance']} gross {s['gross']:.2f} net {s['net']:+.2f} est.vol {s['est_vol']:.1%}")
        if s["entries"]:
            L.append(f"    entries: {', '.join(s['entries'])}")
        if s["exits"]:
            L.append(f"    exits: {', '.join(f'{k}({v})' for k, v in s['exits'].items())}")
    L.append(f"  orders: {len(rep['orders'])}  rejected: {len(rep['rejected'])}")
    for o in rep["orders"]:
        L.append(f"    {o['venue']:10s} {o['side']:4s} {o['qty']:>12g} {o['symbol']:10s} {'(reduce)' if o['reduce_only'] else '':9s} {o.get('status', '')} {o.get('msg', '')}")
    for o in rep["rejected"]:
        L.append(f"    REJECTED {o['venue']} {o['side']} {o['qty']:g} {o['symbol']}: {o['why']}")
    for n in rep["notes"]:
        L.append(f"  note: {n}")
    return "\n".join(L)
