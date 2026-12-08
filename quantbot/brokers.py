"""Broker adapters.

* ``PaperBroker``   - built-in simulator (fully tested). Default for every venue.
* ``AlpacaBroker``  - Alpaca Trading API v2 over REST (paper and live endpoints).
* ``CcxtBroker``    - any exchange supported by ccxt, aimed at USDT-margined perpetuals (long/short).

The Alpaca and ccxt adapters were written from the vendors' public documentation and could NOT be
exercised against the real services in the environment where this code was produced. Run
``quantbot doctor`` against paper/testnet accounts and compare the printed equity and positions
with the vendor's web UI before trusting them. Use API keys with trading rights only; never grant
withdrawal rights to a bot.
"""
from __future__ import annotations

import logging
import math
import os
import time
from abc import ABC, abstractmethod

from .config import CostCfg, GeneralCfg, VenueCfg
from .models import Order, OrderResult, Side, Snapshot
from .store import Store

log = logging.getLogger(__name__)


class Broker(ABC):
    name: str = ""
    is_paper: bool = True

    @abstractmethod
    def snapshot(self) -> Snapshot: ...

    @abstractmethod
    def submit(self, order: Order) -> OrderResult: ...

    def latest_prices(self, symbols: list[str]) -> dict[str, float]:
        return {}

    def cancel_all(self) -> int:
        return 0

    def diagnostics(self) -> list[str]:
        s = self.snapshot()
        return [f"{self.name}: equity={s.equity:,.2f} cash={s.cash:,.2f} positions={s.positions} ok={s.ok} {s.message}"]


# ----------------------------------------------------------------------------------
class PaperBroker(Broker):
    """Instant-fill simulator with commission and slippage. State survives restarts via the Store."""

    is_paper = True

    def __init__(self, name: str, initial_cash: float, costs: CostCfg, max_leverage: float = 1.0,
                 store: Store | None = None):
        self.name, self.costs, self.max_leverage, self.store = name, costs, max_leverage, store
        self.cash = float(initial_cash)
        self.positions: dict[str, float] = {}
        self.avg_px: dict[str, float] = {}
        self.px: dict[str, float] = {}
        self.fills = 0
        if store is not None:
            st = store.kv_get(f"paper:{name}")
            if st:
                self.cash, self.positions = st["cash"], st["positions"]
                self.avg_px, self.px = st.get("avg_px", {}), st.get("px", {})

    def set_prices(self, prices: dict[str, float]) -> None:
        self.px.update({s: p for s, p in prices.items() if p and math.isfinite(p)})

    def _mark(self, s: str) -> float:
        return self.px.get(s) or self.avg_px.get(s) or 0.0

    def snapshot(self) -> Snapshot:
        eq = self.cash + sum(q * self._mark(s) for s, q in self.positions.items())
        return Snapshot(self.name, eq, self.cash, dict(self.positions), {}, True, "paper")

    def save(self) -> None:
        if self.store is not None:
            self.store.kv_set(f"paper:{self.name}", {"cash": self.cash, "positions": self.positions,
                                                    "avg_px": self.avg_px, "px": self.px})

    def submit(self, order: Order) -> OrderResult:
        px = order.ref_price or self.px.get(order.symbol)
        if not px or px <= 0 or order.qty <= 0:
            return OrderResult(False, "rejected", message="no price / bad qty")
        sign = 1.0 if order.side == Side.BUY else -1.0
        fill = px * (1.0 + sign * self.costs.slippage_bps / 1e4)
        fee = order.qty * fill * self.costs.commission_bps / 1e4
        old = self.positions.get(order.symbol, 0.0)
        new = old + sign * order.qty
        if order.reduce_only and abs(new) > abs(old) + 1e-12:
            return OrderResult(False, "rejected", message="reduce_only would increase position")
        gross_after = sum(abs(q) * self._mark(s) for s, q in self.positions.items() if s != order.symbol) \
            + abs(new) * px
        eq = self.snapshot().equity
        if abs(new) > abs(old) and gross_after > eq * self.max_leverage + 1e-6:
            return OrderResult(False, "rejected", message="would exceed venue leverage")
        self.cash -= sign * order.qty * fill + fee
        if abs(new) < 1e-12:
            self.positions.pop(order.symbol, None)
            self.avg_px.pop(order.symbol, None)
        else:
            if abs(new) > abs(old) and old * new >= 0:
                self.avg_px[order.symbol] = (abs(old) * self.avg_px.get(order.symbol, fill) + order.qty * fill) / abs(new)
            elif old * new < 0:
                self.avg_px[order.symbol] = fill
            self.positions[order.symbol] = new
        self.px[order.symbol] = px
        self.fills += 1
        return OrderResult(True, "filled", f"paper-{self.fills}", order.qty, fill, fee)


# ----------------------------------------------------------------------------------
def _http(session, method: str, url: str, retries: int = 3, **kw):
    timeout = kw.pop("timeout", 20)
    last: Exception | None = None
    for i in range(retries):
        try:
            r = session.request(method, url, timeout=timeout, **kw)
        except Exception as exc:  # noqa: BLE001
            last = exc
            time.sleep(0.5 * 2 ** i)
            continue
        if r.status_code in (429, 500, 502, 503, 504):
            last = RuntimeError(f"HTTP {r.status_code}: {r.text[:200]}")
            time.sleep(0.5 * 2 ** i)
            continue
        return r
    raise RuntimeError(f"{method} {url} failed after {retries} tries: {last}")


class AlpacaBroker(Broker):
    """Alpaca Trading API v2. Shorting needs a margin account; orders use ``day`` time-in-force,
    so orders sent after the close queue for the next open."""

    def __init__(self, name: str, key: str, secret: str, paper: bool = True, symbol_map: dict | None = None,
                 data_feed: str = "iex", session=None):
        import requests  # lazy

        self.name, self.is_paper, self.feed = name, paper, data_feed
        self.base = "https://paper-api.alpaca.markets" if paper else "https://api.alpaca.markets"
        self.map = symbol_map or {}
        self.inv = {v: k for k, v in self.map.items()}
        self.s = session or requests.Session()
        self.s.headers.update({"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret})

    def _native(self, sym: str) -> str:
        return self.map.get(sym, sym)

    def _strat(self, sym: str) -> str:
        return self.inv.get(sym, sym)

    def _get(self, path: str, **kw):
        r = _http(self.s, "GET", self.base + path, **kw)
        r.raise_for_status()
        return r.json()

    def snapshot(self) -> Snapshot:
        try:
            acct = self._get("/v2/account")
            pos = self._get("/v2/positions")
            orders = self._get("/v2/orders", params={"status": "open", "limit": 500})
        except Exception as exc:  # noqa: BLE001
            return Snapshot(self.name, 0.0, 0.0, ok=False, message=f"snapshot failed: {exc}")
        positions = {}
        for p in pos:
            q = abs(float(p["qty"])) * (-1.0 if str(p.get("side", "long")).lower() == "short" else 1.0)
            positions[self._strat(p["symbol"])] = q
        pending: dict[str, float] = {}
        for o in orders:
            rem = float(o["qty"] or 0) - float(o.get("filled_qty") or 0)
            pending[self._strat(o["symbol"])] = pending.get(self._strat(o["symbol"]), 0.0) + (
                rem if o["side"] == "buy" else -rem)
        blocked = bool(acct.get("trading_blocked") or acct.get("account_blocked"))
        return Snapshot(self.name, float(acct["equity"]), float(acct["cash"]), positions, pending,
                        not blocked, "trading blocked" if blocked else str(acct.get("status", "")))

    def latest_prices(self, symbols: list[str]) -> dict[str, float]:
        out: dict[str, float] = {}
        try:
            native = [self._native(s) for s in symbols]
            r = _http(self.s, "GET", "https://data.alpaca.markets/v2/stocks/trades/latest",
                      params={"symbols": ",".join(native), "feed": self.feed})
            r.raise_for_status()
            for sym, t in (r.json().get("trades") or {}).items():
                out[self._strat(sym)] = float(t["p"])
        except Exception as exc:  # noqa: BLE001
            log.warning("alpaca latest_prices failed: %s", exc)
        return out

    def submit(self, order: Order) -> OrderResult:
        body = {"symbol": self._native(order.symbol), "qty": f"{order.qty:.6f}".rstrip("0").rstrip("."),
                "side": order.side.value, "type": order.order_type, "time_in_force": "day"}
        if order.client_id:
            body["client_order_id"] = order.client_id
        if order.order_type == "limit" and order.limit_price:
            body["limit_price"] = f"{order.limit_price:.2f}"
        try:
            r = _http(self.s, "POST", self.base + "/v2/orders", json=body, retries=1)
        except Exception as exc:  # noqa: BLE001
            return OrderResult(False, "error", message=str(exc))
        if r.status_code in (200, 201):
            j = r.json()
            return OrderResult(True, j.get("status", "accepted"), j.get("id", ""), float(j.get("filled_qty") or 0),
                               float(j.get("filled_avg_price") or 0))
        if r.status_code == 422 and "client_order_id" in r.text and order.client_id:
            return OrderResult(True, "duplicate_ignored", message="client_order_id already used today")
        return OrderResult(False, "rejected", message=f"HTTP {r.status_code}: {r.text[:300]}")

    def cancel_all(self) -> int:
        try:
            r = _http(self.s, "DELETE", self.base + "/v2/orders", retries=1)
            return len(r.json()) if r.status_code in (200, 207) else 0
        except Exception:  # noqa: BLE001
            return 0

    def diagnostics(self) -> list[str]:
        out = super().diagnostics()
        try:
            clock = self._get("/v2/clock")
            out.append(f"{self.name}: market_open={clock.get('is_open')} next_open={clock.get('next_open')}")
            acct = self._get("/v2/account")
            out.append(f"{self.name}: shorting_enabled={acct.get('shorting_enabled')} multiplier={acct.get('multiplier')} "
                       f"pattern_day_trader={acct.get('pattern_day_trader')}")
        except Exception as exc:  # noqa: BLE001
            out.append(f"{self.name}: diagnostics failed: {exc}")
        return out


class CcxtBroker(Broker):
    """USDT-margined perpetual futures through ccxt. Assumes ONE-WAY position mode."""

    def __init__(self, name: str, exchange_id: str, key: str, secret: str, password: str | None = None,
                 sandbox: bool = True, market_type: str = "swap", quote: str = "USDT",
                 symbol_map: dict | None = None, leverage: int = 1, margin_mode: str = "isolated",
                 add_unrealized: bool = False, exchange=None):
        self.name, self.is_paper, self.quote, self.add_upnl = name, bool(sandbox), quote, add_unrealized
        self.map = symbol_map or {}
        self.inv = {v: k for k, v in self.map.items()}
        self.leverage, self.margin_mode = leverage, margin_mode
        if exchange is not None:
            self.ex = exchange
        else:
            import ccxt  # lazy

            params = {"apiKey": key, "secret": secret, "enableRateLimit": True,
                      "options": {"defaultType": market_type}}
            if password:
                params["password"] = password
            self.ex = getattr(ccxt, exchange_id)(params)
            if sandbox:
                self.ex.set_sandbox_mode(True)
        self._prepared: set[str] = set()

    def _native(self, s: str) -> str:
        return self.map.get(s, s)

    def _strat(self, s: str) -> str:
        return self.inv.get(s, s)

    def _cs(self, native: str) -> float:
        try:
            return float(self.ex.market(native).get("contractSize") or 1.0)
        except Exception:  # noqa: BLE001
            return 1.0

    def snapshot(self) -> Snapshot:
        try:
            bal = self.ex.fetch_balance()
            total = float((bal.get("total") or {}).get(self.quote) or 0.0)
            free = float((bal.get("free") or {}).get(self.quote) or 0.0)
            positions, upnl = {}, 0.0
            for p in self.ex.fetch_positions() or []:
                contracts = float(p.get("contracts") or 0.0)
                if contracts == 0:
                    continue
                q = contracts * float(p.get("contractSize") or 1.0) * (-1.0 if p.get("side") == "short" else 1.0)
                positions[self._strat(p["symbol"])] = positions.get(self._strat(p["symbol"]), 0.0) + q
                upnl += float(p.get("unrealizedPnl") or 0.0)
            pending: dict[str, float] = {}
            for o in self.ex.fetch_open_orders() or []:
                rem = float(o.get("remaining") or 0.0) * self._cs(o["symbol"])
                sym = self._strat(o["symbol"])
                pending[sym] = pending.get(sym, 0.0) + (rem if o["side"] == "buy" else -rem)
            equity = total + (upnl if self.add_upnl else 0.0)
            return Snapshot(self.name, equity, free, positions, pending, True, f"upnl={upnl:.2f}")
        except Exception as exc:  # noqa: BLE001
            return Snapshot(self.name, 0.0, 0.0, ok=False, message=f"snapshot failed: {exc}")

    def latest_prices(self, symbols: list[str]) -> dict[str, float]:
        out: dict[str, float] = {}
        for s in symbols:
            try:
                out[s] = float(self.ex.fetch_ticker(self._native(s))["last"])
            except Exception as exc:  # noqa: BLE001
                log.warning("%s ticker %s failed: %s", self.name, s, exc)
        return out

    def _prepare(self, native: str) -> None:
        if native in self._prepared:
            return
        for fn, args in ((self.ex.set_margin_mode, (self.margin_mode, native)),
                         (self.ex.set_leverage, (self.leverage, native))):
            try:
                fn(*args)
            except Exception as exc:  # noqa: BLE001  (exchanges raise if the value is unchanged)
                log.debug("%s prepare %s: %s", self.name, native, exc)
        self._prepared.add(native)

    def submit(self, order: Order) -> OrderResult:
        native = self._native(order.symbol)
        try:
            self._prepare(native)
            amount = float(self.ex.amount_to_precision(native, order.qty / self._cs(native)))
            if amount <= 0:
                return OrderResult(False, "rejected", message="amount rounds to 0")
            params: dict = {"reduceOnly": True} if order.reduce_only else {}
            if order.client_id:
                params["clientOrderId"] = order.client_id
            res = self.ex.create_order(native, order.order_type, order.side.value, amount, order.limit_price, params)
            return OrderResult(True, str(res.get("status", "submitted")), str(res.get("id", "")),
                               float(res.get("filled") or 0.0), float(res.get("average") or 0.0))
        except Exception as exc:  # noqa: BLE001
            return OrderResult(False, "error", message=str(exc)[:300])

    def cancel_all(self) -> int:
        n = 0
        try:
            for o in self.ex.fetch_open_orders() or []:
                self.ex.cancel_order(o["id"], o["symbol"])
                n += 1
        except Exception as exc:  # noqa: BLE001
            log.warning("%s cancel_all failed: %s", self.name, exc)
        return n


# ----------------------------------------------------------------------------------
def _env(var: str | None, default_var: str) -> str:
    return os.environ.get(var or default_var, "")


def make_broker(v: VenueCfg, general: GeneralCfg, costs: CostCfg, store: Store | None = None) -> Broker:
    """Build the adapter for a venue. API credentials come ONLY from environment variables."""
    p = v.params
    if v.kind == "paper":
        return PaperBroker(v.name, float(p.get("initial_cash", general.initial_equity * v.weight)),
                           costs, v.max_leverage, store)
    pref = v.name.upper().replace("-", "_")
    key = _env(p.get("key_env"), f"{pref}_API_KEY")
    secret = _env(p.get("secret_env"), f"{pref}_API_SECRET")
    if not key or not secret:
        raise RuntimeError(f"venue {v.name}: set env vars {p.get('key_env', pref + '_API_KEY')} and "
                           f"{p.get('secret_env', pref + '_API_SECRET')}")
    if v.kind == "alpaca":
        return AlpacaBroker(v.name, key, secret, paper=bool(p.get("paper", True)), symbol_map=v.symbol_map,
                            data_feed=str(p.get("data_feed", "iex")))
    if v.kind == "ccxt":
        return CcxtBroker(v.name, str(p.get("exchange", "binance")), key, secret,
                          password=_env(p.get("password_env"), "") or None,
                          sandbox=bool(p.get("sandbox", True)), market_type=str(p.get("market_type", "swap")),
                          quote=str(p.get("quote", "USDT")), symbol_map=v.symbol_map,
                          leverage=int(p.get("leverage", 1)), margin_mode=str(p.get("margin_mode", "isolated")),
                          add_unrealized=bool(p.get("add_unrealized", False)))
    raise ValueError(f"unknown venue kind {v.kind}")
