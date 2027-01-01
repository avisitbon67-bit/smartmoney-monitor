"""Daily prices, technical context per company and the market regime (pure functions + one job).

Everything here is computed from COMPLETED daily bars (split/dividend adjusted), so a value never
depends on the bar that is still forming.
"""
from __future__ import annotations

import logging
import math
from datetime import date, timedelta

import numpy as np
import pandas as pd

log = logging.getLogger(__name__)

SECTOR_ETF = {"technology": "XLK", "communication": "XLC", "consumer_discretionary": "XLY",
              "consumer_staples": "XLP", "energy": "XLE", "financials": "XLF", "health_care": "XLV",
              "industrials": "XLI", "materials": "XLB", "real_estate": "XLRE", "utilities": "XLU"}
MARKET = ["SPY", "^VIX", "QQQ", "TLT", "HYG", "LQD"]   # TLT/HYG/LQD: the fear & greed gauge (bonds)
COLS = ["symbol", "date", "open", "high", "low", "close", "volume"]


# ----------------------------------------------------------------------------------
# provider
# ----------------------------------------------------------------------------------
class YFinancePrices:
    """Batch daily bars from Yahoo (unofficial). fetch() -> {symbol: DataFrame[open,high,low,close,volume]}."""

    def fetch(self, symbols: list[str], period: str) -> dict[str, pd.DataFrame]:
        import yfinance as yf  # lazy, optional

        out: dict[str, pd.DataFrame] = {}
        for i in range(0, len(symbols), 60):
            chunk = symbols[i:i + 60]
            df = yf.download(chunk, period=period, interval="1d", auto_adjust=True, group_by="ticker",
                             threads=True, progress=False)
            for s in chunk:
                try:
                    d = df[s] if isinstance(df.columns, pd.MultiIndex) else df
                except KeyError:
                    continue
                d = d.rename(columns=str.lower)[["open", "high", "low", "close", "volume"]].dropna(subset=["close"])
                if len(d):
                    out[s] = d
        return out

    def last_two(self, symbols: list[str]) -> dict[str, tuple[float, float | None, str]]:
        """Last close, the close before it and the date, per symbol (for the light scan of every stock)."""
        import yfinance as yf  # lazy

        out: dict[str, tuple[float, float | None, str]] = {}
        # one request for the whole batch (Yahoo's batch download runs the symbols in parallel threads)
        df = yf.download(symbols, period="5d", interval="1d", auto_adjust=True, group_by="ticker", threads=16, progress=False)
        for s in symbols:
            try:
                d = df[s] if isinstance(df.columns, pd.MultiIndex) else df
            except KeyError:
                continue
            c = d.rename(columns=str.lower)["close"].dropna()
            if len(c):
                out[s] = (float(c.iloc[-1]), float(c.iloc[-2]) if len(c) > 1 else None, str(pd.Timestamp(c.index[-1]).date()))
        return out

    def quotes(self, symbols: list[str]) -> dict[str, tuple[float, str]]:
        """Latest intraday price per symbol (Yahoo, ~15 min delayed): {symbol: (price, iso time)}."""
        import yfinance as yf  # lazy

        out: dict[str, tuple[float, str]] = {}
        for i in range(0, len(symbols), 60):
            chunk = symbols[i:i + 60]
            df = yf.download(chunk, period="1d", interval="5m", group_by="ticker", threads=True, progress=False,
                             prepost=False, auto_adjust=False)
            for s in chunk:
                try:
                    d = df[s] if isinstance(df.columns, pd.MultiIndex) else df
                    c = d["Close"].dropna()
                except KeyError:
                    continue
                if len(c):
                    out[s] = (float(c.iloc[-1]), pd.Timestamp(c.index[-1]).isoformat())
        return out

    def list_quotes(self, symbols: list[str]) -> dict[str, tuple[float, float, str]]:
        """Last price, previous close and the New York day of that price for a long list (Yahoo's list quotes, ~15 min delayed).
        500 symbols in one request, so every listed stock takes a few seconds."""
        from yfinance.data import YfData  # lazy

        out: dict[str, tuple[float, float, str]] = {}
        failed = 0
        for i in range(0, len(symbols), 500):
            try:
                js = YfData().get_raw_json("https://query1.finance.yahoo.com/v7/finance/quote", timeout=30, params={
                    "symbols": ",".join(symbols[i:i + 500]), "fields": "regularMarketPrice,regularMarketPreviousClose,regularMarketTime"})
                rows = js["quoteResponse"]["result"]
                failed = 0
            except Exception as exc:  # noqa: BLE001  (one batch that fails leaves its stocks on their last price)
                code = getattr(getattr(exc, "response", None), "status_code", None)
                log.warning("list quotes %d: %s %s", i, type(exc).__name__, code or "")
                failed += 1
                if code == 429 or failed == 2:           # Yahoo asks to slow down, or does not answer: stop, the next run tries again
                    break
                continue
            for q in rows:
                px, pc, at = q.get("regularMarketPrice"), q.get("regularMarketPreviousClose"), q.get("regularMarketTime")
                if px and pc and at:
                    out[q["symbol"]] = (float(px), float(pc), pd.Timestamp(at, unit="s", tz="UTC").tz_convert("America/New_York").date().isoformat())
        return out

    def day_quote(self, symbols: list[str]) -> dict[str, tuple]:
        """Yahoo's own last price and previous close per symbol (the chart's meta for today's range), the numbers its
        quote page shows. A futures contract's previous close is its last settlement, which a batch of daily bars can
        miss (a roll to the next contract, a missing Friday bar), and then the day change came out several % off.
        Third value: the New York day of that price, or None."""
        import yfinance as yf  # lazy
        from concurrent.futures import ThreadPoolExecutor

        def one(s):
            try:
                t = yf.Ticker(s)
                t.history(period="1d", interval="5m", prepost=True)
                m = t.get_history_metadata() or {}
                px, pc = m.get("regularMarketPrice"), m.get("chartPreviousClose") or m.get("previousClose")
                if px and pc:
                    at = m.get("regularMarketTime")
                    day = pd.Timestamp(at, unit="s", tz="UTC") if isinstance(at, (int, float)) else pd.Timestamp(at) if at else None
                    return s, (float(px), float(pc), day.tz_convert("America/New_York").date().isoformat() if day is not None and day.tzinfo else None)
            except Exception:  # noqa: BLE001
                pass
            return s, None

        with ThreadPoolExecutor(8) as ex:
            return {s: v for s, v in ex.map(one, symbols) if v}

    def last_settlement(self, symbols: list[str]) -> dict[str, float]:
        """The futures' last settlement when Yahoo's own previous close got stuck a day behind (31.12.2026: no bars for
        any future, and its quote page counted the day before twice). The two-day chart still had the right one."""
        import yfinance as yf  # lazy

        out: dict[str, float] = {}
        for s in symbols:
            try:
                t = yf.Ticker(s)
                bars = t.history(period="2d", interval="1h", prepost=True)
                pc = (t.get_history_metadata() or {}).get("chartPreviousClose")
                # with bars, the two-day chart's previous close is the one before both days, so the daily bars decide
                if pc and not len(bars):
                    out[s] = float(pc)
            except Exception:  # noqa: BLE001
                pass
        return out

    def put_call(self, symbol: str = "SPY", expiries: int = 4) -> float | None:
        """Today's put volume / call volume over the nearest option expiries (the fear & greed put/call indicator)."""
        import yfinance as yf  # lazy

        t = yf.Ticker(symbol)
        puts = calls = 0.0
        for e in list(t.options or [])[:expiries]:
            ch = t.option_chain(e)
            puts += float(ch.puts["volume"].fillna(0).sum())
            calls += float(ch.calls["volume"].fillna(0).sum())
        return round(puts / calls, 4) if calls > 0 else None

    def intraday(self, symbols: list[str], points: int = 48) -> dict[str, list[float]]:
        """The latest session's 15-minute closes per symbol, thinned to at most ``points`` values (mini charts on the home screen)."""
        import yfinance as yf  # lazy

        out: dict[str, list[float]] = {}
        df = yf.download(symbols, period="5d", interval="15m", group_by="ticker", threads=True, progress=False,
                         prepost=False, auto_adjust=False)
        for s in symbols:
            try:
                d = df[s] if isinstance(df.columns, pd.MultiIndex) else df
                c = d["Close"].dropna()
            except KeyError:
                continue
            if not len(c):
                continue
            day = pd.Timestamp(c.index[-1]).date()
            last = c[[pd.Timestamp(i).date() == day for i in c.index]]
            if len(last) < 6:                         # a session that just opened: the last few hours instead
                last = c.iloc[-32:]
            vals = [float(v) for v in last]
            if len(vals) > points:
                step = (len(vals) - 1) / (points - 1)
                vals = [vals[round(i * step)] for i in range(points)]
            out[s] = [float(f"{v:.5g}") for v in vals]
        return out

    def calendar(self, symbol: str) -> str | None:
        """Next earnings date (YYYY-MM-DD) or None."""
        import yfinance as yf  # lazy

        cal = yf.Ticker(symbol).calendar
        dates = (cal or {}).get("Earnings Date") if isinstance(cal, dict) else None
        if dates:
            return str(pd.Timestamp(dates[0]).date())
        return None


def frames_to_rows(frames: dict[str, pd.DataFrame], last_complete: date) -> list[dict]:
    rows = []
    for sym, d in frames.items():
        for ts, r in d.iterrows():
            day = pd.Timestamp(ts).date()
            if day > last_complete or not math.isfinite(float(r["close"])):
                continue
            rows.append({"symbol": sym, "date": day.isoformat(), "open": _num(r["open"]), "high": _num(r["high"]),
                         "low": _num(r["low"]), "close": float(r["close"]), "volume": _num(r["volume"])})
    return rows


def _num(x) -> float:
    try:
        v = float(x)
        return v if math.isfinite(v) else 0.0
    except (TypeError, ValueError):
        return 0.0


def last_complete_session(now_ny) -> date:
    """US session date whose bar is final: today from half an hour after the close (16:00 in New York, 13:00 on short days), otherwise the previous day."""
    from .community import NYSE_HALF, trading_day
    d = now_ny.date()
    if now_ny.hour * 60 + now_ny.minute < (13 if d.isoformat() in NYSE_HALF else 16) * 60 + 30:
        d -= timedelta(days=1)
    while not trading_day(d):
        d -= timedelta(days=1)
    return d


# ----------------------------------------------------------------------------------
# technicals (pure)
# ----------------------------------------------------------------------------------
def _ret(s: pd.Series, n: int) -> float | None:
    if len(s) <= n or s.iloc[-n - 1] <= 0:
        return None
    return float(s.iloc[-1] / s.iloc[-n - 1] - 1.0)


def rsi(close: pd.Series, n: int = 14) -> float | None:
    if len(close) <= n:
        return None
    d = close.diff().dropna()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean().iloc[-1]
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean().iloc[-1]
    if dn == 0:
        return 100.0
    return float(100 - 100 / (1 + up / dn))


def technicals(bars: pd.DataFrame, sector: pd.Series | None = None, market: pd.Series | None = None) -> dict:
    """bars: date-indexed open/high/low/close/volume (oldest first). Returns a flat dict of indicators."""
    c = bars["close"].astype(float)
    if len(c) < 30:
        return {}
    last = float(c.iloc[-1])
    sma50 = float(c.rolling(50).mean().iloc[-1]) if len(c) >= 50 else None
    sma200 = float(c.rolling(200).mean().iloc[-1]) if len(c) >= 200 else None
    win = c.iloc[-252:]
    hi, lo = float(win.max()), float(win.min())
    tr = pd.concat([bars["high"] - bars["low"], (bars["high"] - c.shift()).abs(), (bars["low"] - c.shift()).abs()], axis=1).max(axis=1)
    atr = float(tr.rolling(14).mean().iloc[-1]) if len(c) > 15 else None
    vol = bars["volume"].astype(float)
    vol_ratio = float(vol.iloc[-5:].mean() / vol.iloc[-55:-5].mean()) if len(vol) >= 60 and vol.iloc[-55:-5].mean() > 0 else None
    rv = float(np.log(c).diff().iloc[-20:].std() * math.sqrt(252)) if len(c) > 21 else None

    if sma50 and sma200:
        trend = "up" if last > sma50 > sma200 else "down" if last < sma50 < sma200 else "mixed"
    elif sma50:
        trend = "up" if last > sma50 else "down"
    else:
        trend = "mixed"

    def rel(bench: pd.Series | None, n: int) -> float | None:
        if bench is None:
            return None
        b = bench.reindex(c.index).ffill()
        r1, r2 = _ret(c, n), _ret(b.dropna(), n)
        return None if r1 is None or r2 is None else r1 - r2

    return {"close": last, "date": str(pd.Timestamp(c.index[-1]).date()), "sma50": sma50, "sma200": sma200,
            "trend": trend, "above200": (last > sma200) if sma200 else None,
            "ret_1d": _ret(c, 1), "ret_1m": _ret(c, 21), "ret_3m": _ret(c, 63), "ret_6m": _ret(c, 126), "ret_12m": _ret(c, 252),
            "from_high": last / hi - 1.0, "from_low": last / lo - 1.0, "rsi": rsi(c), "atr_pct": (atr / last) if atr else None,
            "vol_ratio": vol_ratio, "rv20": rv,
            "rs_sector_3m": rel(sector, 63), "rs_market_3m": rel(market, 63), "rs_market_6m": rel(market, 126)}


def tech_score(t: dict) -> float:
    """[-1, 1]: trend structure + relative strength. A display aid, not a tested trading rule."""
    if not t:
        return 0.0
    s = {"up": 0.5, "mixed": 0.0, "down": -0.5}[t["trend"]]
    rs = t.get("rs_sector_3m")
    if rs is not None:
        s += 0.5 * math.tanh(rs / 0.10)
    return max(-1.0, min(1.0, s))


def market_regime(closes: dict[str, pd.Series], universe_tech: dict[str, dict], sector_tech: dict[str, dict]) -> dict:
    spy, vix = closes.get("SPY"), closes.get("^VIX")
    out: dict = {}
    if spy is not None and len(spy) >= 200:
        s = float(spy.iloc[-1])
        m200 = float(spy.rolling(200).mean().iloc[-1])
        out.update({"spy": s, "spy_vs_200": s / m200 - 1.0, "spy_ret_1d": _ret(spy, 1), "spy_ret_1m": _ret(spy, 21),
                    "spy_from_high": s / float(spy.iloc[-252:].max()) - 1.0, "spy_date": str(pd.Timestamp(spy.index[-1]).date())})
    ndx = closes.get("QQQ")
    if ndx is not None and len(ndx):
        out.update({"nasdaq": float(ndx.iloc[-1]), "nasdaq_ret_1d": _ret(ndx, 1), "nasdaq_ret_1m": _ret(ndx, 21),
                    "nasdaq_date": str(pd.Timestamp(ndx.index[-1]).date())})
    if vix is not None and len(vix):
        out["vix"] = float(vix.iloc[-1])
        out["vix_chg_1d"] = float(vix.iloc[-1] - vix.iloc[-2]) if len(vix) > 1 else None
        out["vix_pctile"] = float((vix.iloc[-252:] <= vix.iloc[-1]).mean())
    flags = [t["above200"] for t in universe_tech.values() if t.get("above200") is not None]
    if flags:
        out["breadth_200"] = sum(flags) / len(flags)
    out["sectors"] = sorted(({"sector": k, "etf": SECTOR_ETF.get(k, ""), "close": v.get("close"), "date": v.get("date"),
                              "ret_1d": v.get("ret_1d"), "ret_1m": v.get("ret_1m"), "ret_3m": v.get("ret_3m"),
                              "rs_3m": v.get("rs_market_3m"), "trend": v.get("trend")} for k, v in sector_tech.items()),
                            key=lambda x: -(x["rs_3m"] if x["rs_3m"] is not None else -9))
    up = out.get("spy_vs_200", 0) > 0
    calm = out.get("vix", 20) < 22
    broad = out.get("breadth_200", 0.5) >= 0.5
    out["label"] = ("risk_on" if up and calm and broad else "risk_off" if (not up and not calm) else "neutral")
    return out
