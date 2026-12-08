"""Market-data providers. Everything returns ``{symbol: DataFrame}`` with a tz-naive daily
DatetimeIndex and lowercase columns open/high/low/close/volume.

Only the CSV provider is exercised by the offline test-suite; the network providers
(yfinance / Alpaca / ccxt) are thin wrappers written from the vendors' public docs and must
be verified by you against a few symbols before you rely on them (``quantbot doctor``).
"""
from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Iterable

import numpy as np
import pandas as pd

log = logging.getLogger(__name__)
Bars = dict[str, pd.DataFrame]
COLS = ["open", "high", "low", "close", "volume"]


def normalize_bars(df: pd.DataFrame, use_adjusted: bool = True) -> pd.DataFrame:
    """Coerce a vendor DataFrame into the canonical layout (sorted, de-duplicated, positive)."""
    d = df.copy()
    d.columns = [str(c).strip().lower().replace(" ", "_") for c in d.columns]
    for cand in ("date", "datetime", "timestamp", "time", "t"):
        if cand in d.columns:
            d = d.set_index(cand)
            break
    else:                                   # a CSV written with an unnamed index column
        first = str(d.columns[0]) if len(d.columns) else ""
        if first.startswith("unnamed") or first == "index":
            d = d.set_index(d.columns[0])
    idx = pd.to_datetime(d.index, errors="coerce")
    if getattr(idx, "tz", None) is not None:
        idx = idx.tz_convert("UTC").tz_localize(None)
    d.index = pd.DatetimeIndex(idx).normalize()
    d = d[~d.index.isna()]
    d = d[~d.index.duplicated(keep="last")].sort_index()
    if len(d) and d.index.max() < pd.Timestamp("1971-01-01"):
        raise ValueError("no usable dates found: the file needs a 'date' column (or a date index)")
    for src, dst in (("o", "open"), ("h", "high"), ("l", "low"), ("c", "close"), ("v", "volume")):
        if dst not in d.columns and src in d.columns:
            d = d.rename(columns={src: dst})
    if "close" not in d.columns:
        raise ValueError("bars need a 'close' column")
    if use_adjusted and "adj_close" in d.columns:
        factor = (d["adj_close"] / d["close"]).replace([np.inf, -np.inf], np.nan).fillna(1.0)
        for c in ("open", "high", "low"):
            if c in d.columns:
                d[c] = d[c] * factor
        d["close"] = d["adj_close"]
    for c in ("open", "high", "low"):
        if c not in d.columns:
            d[c] = d["close"]
    if "volume" not in d.columns:
        d["volume"] = 0.0
    d = d[COLS].astype(float)
    d = d[(d["close"] > 0) & np.isfinite(d["close"])]
    d["open"] = d["open"].where(d["open"] > 0, d["close"])
    d["high"] = np.maximum(d["high"], np.maximum(d["open"], d["close"]))
    d["low"] = np.minimum(d["low"].where(d["low"] > 0, d["close"]), np.minimum(d["open"], d["close"]))
    d["volume"] = d["volume"].fillna(0.0).clip(lower=0.0)
    d.index.name = "date"
    return d


def _fname(symbol: str) -> str:
    return symbol.replace("/", "-").replace(":", "_").replace(" ", "")


class CsvProvider:
    """``<root>/<SYMBOL>.csv`` files (columns: date,open,high,low,close,volume[,adj close])."""

    def __init__(self, root: str | Path, use_adjusted: bool = True):
        self.root = Path(root)
        self.use_adjusted = use_adjusted

    def get_bars(self, symbols: Iterable[str], start: str | None = None, end: str | None = None) -> Bars:
        out: Bars = {}
        for s in symbols:
            p = self.root / f"{_fname(s)}.csv"
            if not p.exists():
                log.warning("no CSV for %s at %s", s, p)
                continue
            try:
                df = normalize_bars(pd.read_csv(p), self.use_adjusted)
            except (ValueError, KeyError, pd.errors.ParserError) as exc:
                log.warning("unreadable CSV for %s (%s): %s", s, p, exc)
                continue
            if start:
                df = df.loc[pd.Timestamp(start):]
            if end:
                df = df.loc[:pd.Timestamp(end)]
            if len(df):
                out[s] = df
        return out


def save_bars_csv(bars: Bars, root: str | Path) -> None:
    r = Path(root)
    r.mkdir(parents=True, exist_ok=True)
    for s, df in bars.items():
        df.to_csv(r / f"{_fname(s)}.csv")


class YFinanceProvider:
    """Unofficial Yahoo data via the ``yfinance`` package (pip install yfinance). Free, convenient,
    and unsuitable as the only source for real money: it can change or break without notice."""

    def get_bars(self, symbols: Iterable[str], start: str | None = None, end: str | None = None) -> Bars:
        import yfinance as yf  # lazy: optional dependency

        syms = list(symbols)
        raw = yf.download(syms, start=start, end=end, auto_adjust=True, progress=False,
                          group_by="ticker", threads=True)
        out: Bars = {}
        for s in syms:
            try:
                sub = raw[s] if len(syms) > 1 else raw
                df = normalize_bars(sub.dropna(how="all").reset_index())
                if len(df):
                    out[s] = df
            except Exception as exc:  # noqa: BLE001
                log.warning("yfinance: %s failed: %s", s, exc)
        return out


class AlpacaDataProvider:
    """Daily stock bars from Alpaca Market Data v2 (``GET /v2/stocks/bars``)."""

    def __init__(self, key: str | None = None, secret: str | None = None, feed: str = "iex",
                 adjustment: str = "all"):
        self.key = key or os.environ.get("ALPACA_KEY_ID", "")
        self.secret = secret or os.environ.get("ALPACA_SECRET_KEY", "")
        self.feed, self.adjustment = feed, adjustment

    def get_bars(self, symbols: Iterable[str], start: str | None = None, end: str | None = None) -> Bars:
        import requests  # lazy

        syms = list(symbols)
        headers = {"APCA-API-KEY-ID": self.key, "APCA-API-SECRET-KEY": self.secret}
        rows: dict[str, list[dict]] = {s: [] for s in syms}
        for i in range(0, len(syms), 50):
            chunk, token = syms[i:i + 50], None
            while True:
                params = {"symbols": ",".join(chunk), "timeframe": "1Day", "limit": 10000,
                          "adjustment": self.adjustment, "feed": self.feed,
                          "start": start or "2015-01-01"}
                if end:
                    params["end"] = end
                if token:
                    params["page_token"] = token
                r = requests.get("https://data.alpaca.markets/v2/stocks/bars", headers=headers,
                                 params=params, timeout=30)
                r.raise_for_status()
                js = r.json()
                for sym, bars in (js.get("bars") or {}).items():
                    rows.setdefault(sym, []).extend(bars)
                token = js.get("next_page_token")
                if not token:
                    break
        out: Bars = {}
        for s, bars in rows.items():
            if bars:
                df = pd.DataFrame(bars).rename(columns={"t": "date", "o": "open", "h": "high",
                                                        "l": "low", "c": "close", "v": "volume"})
                out[s] = normalize_bars(df, use_adjusted=False)
        return out


class CcxtDataProvider:
    """Daily OHLCV through ccxt (pip install ccxt). Public endpoints only; no keys needed."""

    def __init__(self, exchange_id: str = "binance", market_type: str = "swap",
                 symbol_map: dict[str, str] | None = None):
        self.exchange_id, self.market_type = exchange_id, market_type
        self.symbol_map = symbol_map or {}

    def get_bars(self, symbols: Iterable[str], start: str | None = None, end: str | None = None) -> Bars:
        import ccxt  # lazy

        ex = getattr(ccxt, self.exchange_id)({"enableRateLimit": True,
                                              "options": {"defaultType": self.market_type}})
        since = int(pd.Timestamp(start or "2019-01-01").timestamp() * 1000)
        end_ms = int(pd.Timestamp(end).timestamp() * 1000) if end else None
        out: Bars = {}
        for s in symbols:
            native, cursor, rows = self.symbol_map.get(s, s), since, []
            while True:
                batch = ex.fetch_ohlcv(native, timeframe="1d", since=cursor, limit=1000)
                if not batch:
                    break
                rows.extend(batch)
                nxt = batch[-1][0] + 86_400_000
                if nxt <= cursor or len(batch) < 2 or (end_ms and nxt > end_ms):
                    break
                cursor = nxt
            if rows:
                df = pd.DataFrame(rows, columns=["timestamp", "open", "high", "low", "close", "volume"])
                df["timestamp"] = pd.to_datetime(df["timestamp"], unit="ms")
                out[s] = normalize_bars(df)
        return out


def make_provider(source: str, data_dir: str | Path = "data", asset_class: str = "equity", **kw):
    if source == "csv":
        return CsvProvider(Path(data_dir) / asset_class)
    if source == "yfinance":
        return YFinanceProvider()
    if source == "alpaca":
        return AlpacaDataProvider(**kw)
    if source == "ccxt":
        return CcxtDataProvider(**kw)
    raise ValueError(f"unknown data source: {source}")


def stale_symbols(bars: Bars, now: pd.Timestamp, max_days: int) -> list[str]:
    """Symbols whose last bar is older than ``max_days`` calendar days."""
    cut = pd.Timestamp(now).normalize() - pd.Timedelta(days=max_days)
    return [s for s, df in bars.items() if len(df) == 0 or df.index[-1] < cut]
