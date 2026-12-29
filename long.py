"""Internal trial check. Numbers, symbols and times only: no prices and no keys in the public log.
usage: long.py START END NAME   (UTC, like 2026-12-30T09:00)"""
import asyncio, base64, json, os, sys, time, statistics as st, urllib.request, urllib.parse, urllib.error
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
import websockets
from yfinance.pricing_pb2 import PricingData
TD, SI = os.environ["TD"].strip(), os.environ["SI"].strip()
IL = ZoneInfo("Asia/Jerusalem")
iso = lambda s: datetime.fromisoformat(s).replace(tzinfo=timezone.utc).timestamp()
START, END, NAME = iso(sys.argv[1]), iso(sys.argv[2]), sys.argv[3]
NASDAQ = "AAPL MSFT NVDA AMZN GOOGL META TSLA AVGO AMD MU INTC PLTR COST NFLX QCOM ADBE QQQ TLT".split()
ARCA = "SPY DIA IWM GLD XLK XLF XLE XLV XLY XLP XLI XLB XLU XLRE XLC".split()
NYSE = "JPM XOM F V DIS KO BAC ORCL".split()
SYMS = NASDAQ + ARCA + NYSE
GROUP = {**{s: "NASDAQ" for s in NASDAQ}, **{s: "ARCA" for s in ARCA}, **{s: "NYSE" for s in NYSE}}
GAP = 120
def clean(x):
    x = str(x)
    for k in (TD, SI):
        if k: x = x.replace(k, "***")
    return x[:400]
def say(*a): print("CHECK", *map(clean, a), flush=True)
hm = lambda t: datetime.fromtimestamp(t, IL).strftime("%d.%m %H:%M:%S")
R = {f: {s: [] for s in SYMS} for f in ("T", "Y", "S")}   # feed -> symbol -> [(arrival, price)]
DOWN = {"T": [], "Y": [], "S": []}                          # feed -> [(from, to, why)]
def add(f, s, p):
    v = R[f].get(s)
    if v is None: return
    t, p = time.time(), float(p)
    if f != "T" and v and t - v[-1][0] < 1: return          # the references are sampled once a second
    v.append((t, p))
async def beat(w, every, text):
    while True:
        await asyncio.sleep(every); await w.send(text)
async def td():
    async with websockets.connect("wss://ws.twelvedata.com/v1/quotes/price?apikey=" + TD) as w:
        await w.send(json.dumps({"action": "subscribe", "params": {"symbols": ",".join(SYMS)}}))
        h = asyncio.create_task(beat(w, 10, '{"action":"heartbeat"}'))
        try:
            async for m in w:
                m = json.loads(m)
                if m.get("event") == "price": add("T", m["symbol"], m["price"])
                elif m.get("event") != "heartbeat":
                    say("twelve", m.get("event"), m.get("status"), "ok", len(m.get("success") or []), "fails", [x.get("symbol") for x in m.get("fails") or []], m.get("messages") or m.get("message") or "")
        finally: h.cancel()
async def si():
    async with websockets.connect("wss://stream.sifting.io/ws/v1?key=" + SI) as w:
        await w.send(json.dumps({"op": "subscribe", "product": "us", "symbols": SYMS}))
        h = asyncio.create_task(beat(w, 40, '{"op":"ping"}'))
        try:
            async for m in w:
                m = json.loads(m)
                if m.get("f") == "tick":
                    p = m.get("p") or ((m["a"] + m["b"]) / 2 if m.get("a") and m.get("b") else None)
                    if p: add("S", m["s"], p)
                elif m.get("f") != "pong": say("sifting", {k: m[k] for k in m if k not in ("p", "a", "b")})
        finally: h.cancel()
async def yh():
    async with websockets.connect("wss://streamer.finance.yahoo.com/?version=2") as w:
        h = asyncio.create_task(beat(w, 15, json.dumps({"subscribe": SYMS})))
        await w.send(json.dumps({"subscribe": SYMS}))
        try:
            async for m in w:
                m = json.loads(m)
                if m.get("message"):
                    d = PricingData(); d.ParseFromString(base64.b64decode(m["message"])); add("Y", d.id, d.price)
        finally: h.cancel()
async def keep(f, fn):
    while True:
        why = "closed"
        try: await fn()
        except asyncio.CancelledError: raise
        except Exception as e: why = type(e).__name__
        t = time.time(); await asyncio.sleep(3); DOWN[f].append((t, why)); say("feed", f, "dropped at", hm(t), why)
async def main():
    ts = [asyncio.create_task(keep(*x)) for x in (("T", td), ("Y", yh), ("S", si))]
    nxt = time.time() + 1800
    while time.time() < END:
        await asyncio.sleep(min(5, max(.1, END - time.time())))
        if time.time() > nxt:
            nxt += 1800; say("alive", hm(time.time()), "messages", {f: sum(map(len, v.values())) for f, v in R.items()})
    for t in ts: t.cancel()
    await asyncio.gather(*ts, return_exceptions=True)
def moves(v, a, b):
    """changes of price inside (a, b), and the widest move in %"""
    p = [x[1] for x in v if a <= x[0] <= b]
    before = [x[1] for x in v if x[0] < a][-1:]
    p = before + p
    return (sum(x != y for x, y in zip(p, p[1:])), (max(p) / min(p) - 1) * 100 if p else 0.0)
def report(t0, t1):
    say("== window", NAME, hm(t0), "to", hm(t1), "Israel time")
    for f in DOWN: say("feed", f, "drops:", len(DOWN[f]))
    tot = {}
    for s in SYMS:
        v = R["T"][s]; marks = [t0] + [x[0] for x in v] + [t1]
        gaps = [(a, b) for a, b in zip(marks, marks[1:]) if b - a >= GAP]
        d = [b - a for a, b in zip(marks, marks[1:])]
        bad = []
        for a, b in gaps:
            yc, ym = moves(R["Y"][s], a, b); sc, sm = moves(R["S"][s], a, b)
            if (yc >= 2 and ym >= .05) or (sc >= 2 and sm >= .05): bad.append((a, b, yc, ym, sc, sm))
        g = tot.setdefault(GROUP[s], [0, 0, 0.0]); g[0] += 1; g[1] += bool(bad); g[2] += sum(b - a for a, b, *_ in bad)
        gridgap = far(s, t0, t1)
        say(f"{s:5} {GROUP[s]:6} | updates T {len(v)} Y {len(R['Y'][s])} S {len(R['S'][s])} | T sec between: median {st.median(d):.1f} longest {max(d):.0f} | quiet over {GAP}s: {len(gaps)}, of them the market moved: {len(bad)}, minutes {sum(b - a for a, b, *_ in bad) / 60:.0f} | gap to Yahoo % median {gridgap[0]} p95 {gridgap[1]}")
        for a, b, yc, ym, sc, sm in bad:
            say(f"  FREEZE {s} {hm(a)} to {hm(b)} ({(b - a) / 60:.1f} min) | meanwhile Yahoo changed {yc} times, moved {ym:.2f}% | SiftingIO {sc} times, {sm:.2f}%")
    for g, (n, k, sec) in tot.items(): say("GROUP", g, "symbols", n, "with a freeze", k, "minutes frozen", round(sec / 60))
def far(s, t0, t1):
    out = []; i = j = -1; a, b = R["T"][s], R["Y"][s]
    for t in range(int(t0) + 60, int(t1), 5):
        while i + 1 < len(a) and a[i + 1][0] <= t: i += 1
        while j + 1 < len(b) and b[j + 1][0] <= t: j += 1
        if i >= 0 and j >= 0: out.append(abs(a[i][1] / b[j][1] - 1) * 100)
    out.sort()
    return (f"{st.median(out):.3f}", f"{out[int(.95 * len(out))]:.3f}") if out else ("none", "none")
def td_bars(syms, a, b):
    f = lambda t: datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    q = urllib.parse.urlencode({"symbol": ",".join(syms), "interval": "5min", "prepost": "true", "timezone": "UTC", "start_date": f(a), "end_date": f(b), "outputsize": 200, "apikey": TD})
    try: j = json.loads(urllib.request.urlopen("https://api.twelvedata.com/time_series?" + q, timeout=60).read())
    except urllib.error.HTTPError as e: return {}, f"http {e.code}"
    except Exception as e: return {}, type(e).__name__
    if len(syms) == 1: j = {syms[0]: j}
    if "code" in j and "message" in j: return {}, f"{j['code']} {j['message']}"
    return {s: ({datetime.fromisoformat(x["datetime"]).replace(tzinfo=timezone.utc).timestamp() for x in (j.get(s) or {}).get("values") or []}, (j.get(s) or {}).get("message", "")) for s in syms}, ""
def coverage(t0, t1):
    """five-minute candles of every stock and sector fund, against Yahoo's for the same minutes"""
    import yfinance as yf
    want = [x.strip() for x in open("syms.txt").read().split(",") if x.strip()]
    a = t0 - t0 % 300 + (300 if t0 % 300 else 0); b = t1 - t1 % 300 - 300
    if b <= a: a = b - 1500
    T, E = {}, {}
    for i in range(0, len(want), 50):
        part = [x.replace("-", ".") for x in want[i:i + 50]]
        got, err = td_bars(part, a, b)
        if err: say("twelve candles", i, err)
        for x, y in zip(part, want[i:i + 50]):
            if x in got: T[y], E[y] = got[x]
        time.sleep(8)
    Y = {}
    for i in range(0, len(want), 100):
        try: d = yf.download(want[i:i + 100], period="5d", interval="5m", prepost=True, progress=False, threads=True, group_by="ticker", auto_adjust=False)
        except Exception as e: say("yahoo candles", i, type(e).__name__); continue
        for s in want[i:i + 100]:
            try: c = d[s]["Close"].dropna()
            except Exception: continue
            Y[s] = {x.timestamp() for x in c.index if a <= x.timestamp() <= b}
    n = int((b - a) / 300) + 1
    say("== candles", hm(a), "to", hm(b), "possible", n, "| symbols asked", len(want), "| Twelve answered", len(T), "| Yahoo answered", len(Y))
    no = [s for s in want if s not in T]; empty = [s for s in T if not T[s] and Y.get(s)]
    say("no answer from Twelve:", no, )
    say("Twelve has no candle at all, Yahoo has some:", len(empty)); 
    for i in range(0, len(empty), 40): say("  ", " ".join(f"{s}({len(Y[s])})" for s in empty[i:i + 40]))
    say("error texts", sorted({clean(x)[:120] for x in E.values() if x})[:5])
    share = sorted((len(T[s] & Y[s]) / len(Y[s]), s) for s in T if len(Y.get(s, ())) >= 5)
    if share:
        say("of Yahoo's candles, Twelve also has: median", f"{st.median(x[0] for x in share):.0%}", "| under 50%:", sum(x[0] < .5 for x in share), "| under 90%:", sum(x[0] < .9 for x in share), "| of", len(share))
        low = [x for x in share if x[0] < .9][:120]
        for i in range(0, len(low), 25): say("  ", " ".join(f"{s}:{p:.0%}" for p, s in low[i:i + 25]))
    k = {}
    for s in SYMS:
        for t in Y.get(s, set()) - T.get(s, set()): k.setdefault(t, []).append(s)
    for t in sorted(k):
        if len(k[t]) >= 5: say("  candle", hm(t), "missing at Twelve for", len(k[t]), "of", len(SYMS), "watched")
if __name__ == "__main__":
    if START > time.time(): say("waiting until", hm(START)); time.sleep(START - time.time())
    t0 = time.time(); say("start", hm(t0), "end", hm(END), "symbols", len(SYMS), "| no prices in this log")
    asyncio.run(main()); t1 = time.time()
    try: report(t0, t1)
    except Exception as e: say("report failed", type(e).__name__, e)
    time.sleep(60 if END - START < 1200 else 300)
    try: coverage(t0, t1)
    except Exception as e: say("coverage failed", type(e).__name__, e)
