"""Compares SiftingIO and Twelve Data during US trading hours. Read-only; does not touch the app.

The repository and its logs are public, so this prints only differences and ages, never a provider's price.
Needs TWELVEDATA_API_KEY (free plan: 8 credits a minute, 800 a day) and SIFTINGIO_API_KEY.
Optional OFFICIAL_CLOSES: "SPY:2026-12-28:123.45,AAPL:2026-12-28:123.45", taken from the exchange.
"""
import gzip
import json
import os
import statistics as stats
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from bisect import bisect_right
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

SYMBOLS = ["SPY", "QQQ", "AAPL", "NVDA", "TSLA", "JPM", "DIS", "XLE"]     # 8 = one free Twelve Data minute
MINUTES = int(os.environ.get("MINUTES", "30"))
SIFT_EVERY = 5
LAGS = range(0, 121, 5)
NY = ZoneInfo("America/New_York")
KEYS = ("TWELVEDATA_API_KEY", "SIFTINGIO_API_KEY")


def get(url, headers):
    """JSON of a GET. Errors carry the status and the provider's message, never the headers."""
    req = urllib.request.Request(url, headers={**headers, "Accept-Encoding": "gzip", "User-Agent": "lords-alerts-test/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            body, enc = r.read(), r.headers.get("Content-Encoding")
    except urllib.error.HTTPError as e:
        body = e.read()
        if e.headers.get("Content-Encoding") == "gzip":
            body = gzip.decompress(body)
        raise RuntimeError(f"HTTP {e.code}: {body[:200].decode('utf-8', 'replace')}") from None
    return json.loads(gzip.decompress(body) if enc == "gzip" else body)


def twelve(path, **params):
    d = get(f"https://api.twelvedata.com/{path}?{urllib.parse.urlencode(params)}",
            {"Authorization": "apikey " + os.environ["TWELVEDATA_API_KEY"]})
    if d.get("status") == "error":
        raise RuntimeError(f"{d.get('code')}: {str(d.get('message'))[:200]}")
    return d


def sifting(path, **params):
    return get(f"https://api.sifting.io/v1/{path}?{urllib.parse.urlencode(params)}",
               {"X-API-Key": os.environ["SIFTINGIO_API_KEY"]})


def bps(a, b):
    """Difference of a from b in basis points (100 bps = 1%)."""
    return (a / b - 1) * 10000


def summary(values):
    """(median, 95th percentile, max) of the absolute values."""
    v = sorted(abs(x) for x in values)
    return stats.median(v), v[min(len(v) - 1, int(len(v) * .95))], v[-1]


def at(series, t):
    """The last price of a [(time, price)] series known at time t, or None."""
    i = bisect_right(series, (t, float("inf")))
    return series[i - 1][1] if i else None


def best_lag(tw, sf):
    """Seconds back in SiftingIO's series that match Twelve Data best, with the error there and at zero lag."""
    errs = {}
    for lag in LAGS:
        d = [abs(bps(p, q)) for s in tw for t, p in tw[s]
             if t - LAGS[-1] >= sf[s][0][0] and (q := at(sf[s], t - lag))] if all(sf.get(s) for s in tw) else []
        if d:
            errs[lag] = stats.mean(d)
    if not errs:
        return None
    lag = min(errs, key=errs.get)
    return lag, errs[lag], errs[0]


def line(name, values):
    if not values:
        print(f"  {name:<6} no data")
        return
    m, p95, mx = summary(values)
    print(f"  {name:<6} n={len(values):<5} median={m:6.2f}  p95={p95:6.2f}  max={mx:7.2f}")


def sample():
    """Polls both for MINUTES. Returns two {symbol: [(time, price)]} and SiftingIO's own price ages in seconds."""
    tw, sf = {s: [] for s in SYMBOLS}, {s: [] for s in SYMBOLS}
    ages, errors = {s: [] for s in SYMBOLS}, {}
    start = time.time()
    next_tw = start + 5
    while time.time() < start + MINUTES * 60:
        tick = time.time()
        try:
            rows = sifting("snapshot/stocks", symbols=",".join(SYMBOLS))["data"]
            now = time.time()
            for r in rows:
                if r["s"] in sf and r.get("p"):
                    sf[r["s"]].append((now, float(r["p"])))
                    ages[r["s"]].append(now - r["t"] / 1000)
        except Exception as e:                              # one bad poll must not end the run
            errors[f"SiftingIO {e}"] = errors.get(f"SiftingIO {e}", 0) + 1
        if time.time() >= next_tw:
            next_tw += 61
            try:
                d = twelve("price", symbol=",".join(SYMBOLS))
                now = time.time()
                for s in SYMBOLS:
                    if "price" in d.get(s, {}):
                        tw[s].append((now, float(d[s]["price"])))
            except Exception as e:
                errors[f"Twelve Data {e}"] = errors.get(f"Twelve Data {e}", 0) + 1
        time.sleep(max(0, SIFT_EVERY - (time.time() - tick)))
    for e, n in errors.items():
        print(f"error x{n}: {e}")
    return tw, sf, ages


def bars(interval):
    """Closing prices per bar from both, as {symbol: {key: close}}. Costs 8 Twelve Data credits."""
    daily = interval == "1d"
    d = twelve("time_series", symbol=",".join(SYMBOLS), interval="1day" if daily else "1min",
               outputsize=6 if daily else MINUTES + 5, timezone="America/New_York")
    fmt = "%Y-%m-%d" if daily else "%Y-%m-%d %H:%M"
    tw = {s: {v["datetime"][:10 if daily else 16]: float(v["close"]) for v in d.get(s, {}).get("values", [])} for s in SYMBOLS}
    since = datetime.now(timezone.utc) - (timedelta(days=12) if daily else timedelta(minutes=MINUTES + 10))
    sf = {}
    for s in SYMBOLS:
        try:
            rows = sifting(f"hist/stocks/{s}/bars", interval=interval, start=since.strftime("%Y-%m-%dT%H:%M:%SZ"))["data"]
            # A daily bar may be stamped at midnight UTC or at the New York open; the UTC date is right for both.
            sf[s] = {datetime.fromtimestamp(r["t"] / 1000, timezone.utc if daily else NY).strftime(fmt): r["c"] for r in rows}
        except Exception as e:
            print(f"error: SiftingIO {interval} bars {s}: {e}")
            sf[s] = {}
    return tw, sf


def official():
    out = {}
    for part in filter(None, os.environ.get("OFFICIAL_CLOSES", "").replace(" ", "").split(",")):
        s, day, price = part.split(":")
        out[(s, day)] = float(price)
    return out


def main():
    missing = [k for k in KEYS if not os.environ.get(k)]
    if missing:
        print("missing secret:", ", ".join(missing))
        return 1
    now = datetime.now(NY)
    print(f"New York time {now:%a %Y-%m-%d %H:%M}. Differences are in basis points: 1 = 0.01%.")

    if MINUTES:
        start = now.replace(hour=9, minute=45, second=0, microsecond=0)      # 15 minutes after the open
        if now.weekday() < 5 and timedelta(0) < start - now < timedelta(hours=5):
            print(f"waiting until {start:%H:%M} New York time")
            time.sleep((start - now).total_seconds())
        # Fail early, in the first seconds, when a key or a permission is wrong.
        live = twelve("quote", symbol="SPY").get("is_market_open")
        sifting("snapshot/stocks", symbols="SPY")
        print("both keys work; market open:", live)
        if not live:
            print("the market is closed: comparing finished days only")
        time.sleep(61)
    if MINUTES and live:
        tw, sf, ages = sample()
        print("\nLIVE: Twelve Data against SiftingIO at the same moment")
        gaps = {s: [bps(p, q) for t, p in tw[s] if (q := at(sf[s], t))] for s in SYMBOLS}
        for s in SYMBOLS:
            line(s, gaps[s])
        line("ALL", [x for v in gaps.values() for x in v])
        print("\nSiftingIO: age of its price in seconds, by its own timestamp")
        for s in SYMBOLS:
            line(s, ages[s])
        lag = best_lag(tw, sf)
        if lag:
            print(f"\nTwelve Data matches SiftingIO best {lag[0]}s earlier: mean gap {lag[1]:.2f} there, {lag[2]:.2f} at the same moment")
        time.sleep(61)
        a, b = bars("1m")
        last = datetime.now(NY).strftime("%Y-%m-%d %H:%M")
        print("\n1-MINUTE BARS: closes of the same finished minutes")
        for s in SYMBOLS:
            both = sorted(k for k in a[s].keys() & b[s].keys() if k < last)[:-1]     # the newest may be unfinished
            line(s, [bps(a[s][k], b[s][k]) for k in both])
        time.sleep(61)

    a, b = bars("1d")
    today = datetime.now(NY).strftime("%Y-%m-%d")
    print("\nDAILY CLOSES: finished days, the two providers against each other")
    for s in SYMBOLS:
        line(s, [bps(a[s][k], b[s][k]) for k in a[s].keys() & b[s].keys() if k < today])
    print("  largest gaps (Twelve Data minus SiftingIO):")
    gaps = [(bps(a[s][k], b[s][k]), s, k) for s in SYMBOLS for k in a[s].keys() & b[s].keys() if k < today]
    for g, s, k in sorted(gaps, key=lambda x: -abs(x[0]))[:8]:
        print(f"    {s:<5} {k} {g:+7.2f}")
    off = official()
    if off:
        print("\nAGAINST THE OFFICIAL CLOSE")
        for name, d in (("Twelve", a), ("Sifting", b)):
            line(name, [bps(d[s][day], p) for (s, day), p in off.items() if day in d.get(s, {})])
        print("  each day, rounded: Twelve Data | SiftingIO daily bar | SiftingIO last regular minute (its New York time)")
        for (s, day), p in off.items():
            try:
                end = datetime.fromisoformat(day).replace(hour=16, tzinfo=NY).astimezone(timezone.utc)
                r = sifting(f"hist/stocks/{s}/bars", interval="1m", start=(end - timedelta(hours=4)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                            end=end.strftime("%Y-%m-%dT%H:%M:%SZ"))["data"]
                r = [x for x in r if datetime.fromtimestamp(x["t"] / 1000, NY).strftime("%H:%M") < "16:00"]
                m = f"{bps(r[-1]['c'], p):+5.0f} ({datetime.fromtimestamp(r[-1]['t'] / 1000, NY):%H:%M})" if r else "no bars"
            except Exception as e:
                m = f"error {e}"
            g = [f"{bps(d[s][day], p):+5.0f}" if day in d.get(s, {}) else "    -" for d in (a, b)]
            print(f"    {s:<5} {day} {g[0]} | {g[1]} | {m}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
