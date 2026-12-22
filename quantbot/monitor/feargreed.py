"""Fear & greed gauge (0 = extreme fear, 100 = extreme greed), built on the seven indicators CNN publishes for its
Fear & Greed Index, from public market data the bot collects itself (no CNN data is used).

Each indicator is scored 0-100 by where today's reading sits in its own last year (percentile rank), and the gauge is
their equal-weight average, as CNN describes it.

1. momentum    S&P 500 against its 125-day average
2. strength    net 52-week highs vs lows (CNN: NYSE; here: the stocks we track)
3. breadth     McClellan volume summation (up-volume minus down-volume; CNN: NYSE; here: the stocks we track)
4. put/call    5-day average put/call volume ratio (CNN: CBOE; here: SPY options, collected daily by the bot)
5. junk bonds  high yield vs investment grade bonds (CNN: yield spread; here: HYG vs LQD price, 20 days)
6. volatility  VIX against its 50-day average
7. safe haven  stocks vs Treasuries over 20 trading days (SPY vs TLT)
"""
from __future__ import annotations

import logging

log = logging.getLogger(__name__)

FG_SYMBOLS = ["SPY", "^VIX", "TLT", "HYG", "LQD"]
NAMES = {"momentum": "מומנטום השוק", "strength": "חוזק מחירים", "breadth": "רוחב השוק", "putcall": "אופציות Put/Call",
         "junk": "ביקוש לאג\"ח זבל", "volatility": "תנודתיות השוק", "safe_haven": "ביקוש למקלט בטוח"}
HINT = {"momentum": "S&P 500 מול הממוצע של 125 יום", "strength": "שיאים שנתיים מול שפלים שנתיים",
        "breadth": "נפח במניות שעלו מול נפח במניות שירדו (מקללן)", "putcall": "יחס Put/Call ממוצע של 5 ימים",
        "junk": "אג\"ח בסיכון גבוה מול אג\"ח בדירוג השקעה", "volatility": "VIX מול הממוצע של 50 יום",
        "safe_haven": "תשואת מניות מול אג\"ח ממשלתי, 20 יום"}
ORDER = ["momentum", "strength", "breadth", "putcall", "junk", "volatility", "safe_haven"]


def label(score: float | None) -> str:
    if score is None:
        return ""
    return ("פחד קיצוני" if score < 25 else "פחד" if score < 45 else "ניטרלי" if score <= 55
            else "חמדנות" if score <= 75 else "חמדנות קיצונית")


def _pct_rank(series, window: int = 252, min_periods: int = 60):
    """Each day's value as a 0-100 percentile of its own last `window` days."""
    return series.rolling(window, min_periods=min_periods).apply(
        lambda w: (w[:-1] < w[-1]).mean() * 100 + (w[:-1] == w[-1]).mean() * 50, raw=True)


def _putcall_score(pcr):
    """Put/call: a high ratio (many puts) = fear. With a year of history: percentile; before that, the usual range
    of an index-options put/call ratio (about 0.8 = greed .. 2.0 = fear) on a straight line."""
    avg = pcr.rolling(5, min_periods=1).mean()
    if pcr.notna().sum() >= 60:
        return 100 - _pct_rank(avg)
    return ((2.0 - avg) / (2.0 - 0.8) * 100).clip(0, 100)


def fear_greed(store, optflow: dict | None = None, company_syms: list[str] | None = None) -> dict:
    import pandas as pd

    px = store.closes(FG_SYMBOLS)
    c = {s: d["close"] for s, d in px.items() if len(d) > 130}
    parts = {}
    if "SPY" in c:
        spy = c["SPY"]
        parts["momentum"] = _pct_rank(spy / spy.rolling(125).mean() - 1)
    if "^VIX" in c:
        vix = c["^VIX"]
        parts["volatility"] = 100 - _pct_rank(vix / vix.rolling(50).mean() - 1)
    if "SPY" in c and "TLT" in c:
        d = pd.concat([c["SPY"].pct_change(20), c["TLT"].pct_change(20)], axis=1).dropna()
        parts["safe_haven"] = _pct_rank(d.iloc[:, 0] - d.iloc[:, 1])
    if "HYG" in c and "LQD" in c:
        d = pd.concat([c["HYG"].pct_change(20), c["LQD"].pct_change(20)], axis=1).dropna()
        parts["junk"] = _pct_rank(d.iloc[:, 0] - d.iloc[:, 1])
    if company_syms:
        try:
            cp = store.closes(company_syms)
            hi, lo, upv, dnv = {}, {}, {}, {}
            for s, d in cp.items():
                x, v = d["close"], d["volume"].fillna(0)
                if len(x) < 260:
                    continue
                h, l = x.rolling(252).max(), x.rolling(252).min()
                hi[s] = (x >= h * 0.98).astype(float)
                lo[s] = (x <= l * 1.02).astype(float)
                ch = x.diff()
                upv[s], dnv[s] = v.where(ch > 0, 0.0), v.where(ch < 0, 0.0)
            if hi:
                H, L = pd.DataFrame(hi).sum(axis=1), pd.DataFrame(lo).sum(axis=1)
                parts["strength"] = _pct_rank((H - L) / len(hi))
                U, Dn = pd.DataFrame(upv).sum(axis=1), pd.DataFrame(dnv).sum(axis=1)
                net = ((U - Dn) / (U + Dn).replace(0, float("nan"))).fillna(0) * 1000
                osc = net.ewm(span=19, adjust=False).mean() - net.ewm(span=39, adjust=False).mean()
                parts["breadth"] = _pct_rank(osc.cumsum())
        except Exception as exc:  # noqa: BLE001
            log.info("fear&greed strength/breadth: %s", exc)
    pcr = store.kv_get("pcr", {}) if hasattr(store, "kv_get") else {}
    if pcr:
        s = pd.Series({pd.Timestamp(k): v for k, v in pcr.items() if v}).sort_index()
        if len(s):
            parts["putcall"] = _putcall_score(s)

    hist = pd.DataFrame({k: v for k, v in parts.items()}).sort_index()
    out_parts = []
    for k in ORDER:
        s = parts.get(k)
        s = s.dropna() if s is not None else None
        if s is not None and len(s):
            out_parts.append({"k": k, "name": NAMES[k], "hint": HINT[k], "score": round(float(s.iloc[-1]), 1)})
    if not out_parts:
        return {}
    score = round(sum(p["score"] for p in out_parts) / len(out_parts))
    total = hist.ffill(limit=5).mean(axis=1).dropna()

    def ago(n):
        return round(float(total.iloc[-1 - n])) if len(total) > n else None

    return {"score": score, "label": label(score), "parts": out_parts, "n": len(out_parts),
            "prev": ago(1), "week": ago(5), "month": ago(21), "year": ago(252),
            "asof": total.index[-1].date().isoformat() if len(total) else None,
            "hist": [round(float(v)) for v in total.iloc[-60:]]}


# ---- trial (logged only, not shown in the app): the scoring CNN describes - how far each indicator is from its
# average, against how far it usually strays (a z-score over a year, turned into 0-100), and the junk-bond spread as a
# level, not a 20-day change. Compared with CNN's page for a few days before it replaces the gauge above.
def _z_score(series, window: int = 252, min_periods: int = 60):
    import math
    m = series.rolling(window, min_periods=min_periods).mean()
    s = series.rolling(window, min_periods=min_periods).std()
    z = (series - m) / s
    return z.apply(lambda v: 50 * (1 + math.erf(v / math.sqrt(2))) if v == v else v)


def fear_greed_trial(store, company_syms: list[str] | None = None) -> dict:
    import pandas as pd

    px = store.closes(FG_SYMBOLS)
    c = {s: d["close"] for s, d in px.items() if len(d) > 130}
    parts = {}
    if "SPY" in c:
        spy = c["SPY"]
        parts["momentum"] = _z_score(spy / spy.rolling(125).mean() - 1)
    if "^VIX" in c:
        vix = c["^VIX"]
        parts["volatility"] = 100 - _z_score(vix / vix.rolling(50).mean() - 1)
    if "SPY" in c and "TLT" in c:
        d = pd.concat([c["SPY"].pct_change(20), c["TLT"].pct_change(20)], axis=1).dropna()
        parts["safe_haven"] = _z_score(d.iloc[:, 0] - d.iloc[:, 1])
    if "HYG" in c and "LQD" in c:
        d = pd.concat([c["HYG"], c["LQD"]], axis=1).dropna()
        parts["junk"] = _z_score(d.iloc[:, 0] / d.iloc[:, 1])          # the level: junk cheap vs grade = wide spread
    if company_syms:
        try:
            cp = store.closes(company_syms)
            hi, lo, upv, dnv = {}, {}, {}, {}
            for s, d in cp.items():
                x, v = d["close"], d["volume"].fillna(0)
                if len(x) < 260:
                    continue
                h, l = x.rolling(252).max(), x.rolling(252).min()
                hi[s], lo[s] = (x >= h * 0.98).astype(float), (x <= l * 1.02).astype(float)
                ch = x.diff()
                upv[s], dnv[s] = v.where(ch > 0, 0.0), v.where(ch < 0, 0.0)
            if hi:
                H, L = pd.DataFrame(hi).sum(axis=1), pd.DataFrame(lo).sum(axis=1)
                parts["strength"] = _z_score((H - L) / len(hi))
                U, Dn = pd.DataFrame(upv).sum(axis=1), pd.DataFrame(dnv).sum(axis=1)
                net = ((U - Dn) / (U + Dn).replace(0, float("nan"))).fillna(0) * 1000
                osc = net.ewm(span=19, adjust=False).mean() - net.ewm(span=39, adjust=False).mean()
                parts["breadth"] = _z_score(osc.rolling(10).sum())
        except Exception as exc:  # noqa: BLE001
            log.info("fear&greed trial strength/breadth: %s", exc)
    pcr = store.kv_get("pcr", {}) if hasattr(store, "kv_get") else {}
    if pcr:
        s = pd.Series({pd.Timestamp(k): v for k, v in pcr.items() if v}).sort_index()
        if len(s):
            parts["putcall"] = _putcall_score(s)
    out = {}
    for k in ORDER:
        s = parts.get(k)
        s = s.dropna() if s is not None else None
        if s is not None and len(s):
            out[k] = round(float(s.iloc[-1]), 1)
    if not out:
        return {}
    score = round(sum(out.values()) / len(out))
    return {"score": score, "label": label(score), "parts": out}


# the junk-bond spread CNN uses: high-yield minus investment-grade effective yield (ICE BofA, via FRED)
FRED_SERIES = {"hy": "BAMLH0A0HYM2EY", "ig": "BAMLC0A0CMEY"}


def refresh_fred(store, key: str, get=None) -> int:
    """Yields of both series into kv "fred_spread" {date: hy - ig}, at most every 6 hours."""
    import requests
    from datetime import datetime, timezone
    get = get or requests.get
    last = store.kv_get("fred_at", "")
    now = datetime.now(timezone.utc)
    if last and (now - datetime.fromisoformat(last)).total_seconds() < 6 * 3600:
        return 0
    obs = {}
    for k, sid in FRED_SERIES.items():
        r = get("https://api.stlouisfed.org/fred/series/observations",
                params={"series_id": sid, "api_key": key, "file_type": "json", "observation_start": "2023-01-01"},
                timeout=30)
        r.raise_for_status()
        obs[k] = {o["date"]: float(o["value"]) for o in r.json().get("observations", []) if o.get("value") not in (".", "", None)}
    spread = {d: round(obs["hy"][d] - obs["ig"][d], 3) for d in obs["hy"] if d in obs["ig"]}
    if spread:
        store.kv_set("fred_spread", spread)
        store.kv_set("fred_at", now.isoformat())
    return len(spread)


def trial_extras(store) -> dict:
    """More trial scorings, logged only: junk from the real spread, and volatility against two years."""
    import pandas as pd
    out = {}
    sp = store.kv_get("fred_spread", {}) or {}
    if len(sp) > 100:
        s = pd.Series({pd.Timestamp(k): v for k, v in sp.items()}).sort_index()
        z = 100 - _z_score(s)                                  # a wide spread = fear
        if z.notna().any():
            out["junk_fred"] = round(float(z.dropna().iloc[-1]), 1)
            out["spread"] = round(float(s.iloc[-1]), 2)
    px = store.closes(["^VIX"])
    if "^VIX" in px and len(px["^VIX"]) > 520:
        vix = px["^VIX"]["close"]
        v2 = 100 - _z_score(vix / vix.rolling(50).mean() - 1, window=504)
        out["vol_2y"] = round(float(v2.dropna().iloc[-1]), 1)
        lvl = 100 - _z_score(vix, window=504)                   # the VIX level itself against two years
        out["vol_level"] = round(float(lvl.dropna().iloc[-1]), 1)
    return out
