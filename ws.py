import asyncio, json, os, time, base64, statistics as st, sys
import websockets
from yfinance.pricing_pb2 import PricingData
DUR=int(sys.argv[1]); TD=os.environ["TD"].strip(); SI=os.environ["SI"].strip()
def clean(x):
    x=str(x)
    for k in (TD,SI):
        if k: x=x.replace(k,"***")
    return x[:300]
def say(*a): print("CHECK",*map(clean,a),flush=True)
US=["AAPL","QQQ","INFY","TRP","NVDA","TSLA","SPY","F","VST","MU","AMD","PLTR","ED","KMB"]
TDS=os.environ["TDS"].split(",")
MAP={"EUR/USD":"EURUSD","USD/JPY":"USDJPY","BTC/USD":"BTCUSD","ETH/USD":"ETHUSD"}
YM={"EURUSD=X":"EURUSD","USDJPY=X":"USDJPY","JPY=X":"USDJPY","BTC-USD":"BTCUSD","ETH-USD":"ETHUSD"}
H={}
R={}  # (feed,sym)->[(arrival, stamp, price)]
def add(f,s,t,p): R.setdefault((f,s),[]).append((time.time(),t,float(p)))
def ms(t):
    t=float(t)
    while t>1e11: t/=1000
    return t
async def td(end):
    async with websockets.connect("wss://ws.twelvedata.com/v1/quotes/price?apikey="+TD) as w:
        await w.send(json.dumps({"action":"subscribe","params":{"symbols":",".join(TDS)}}))
        async def hb():
            while True: await asyncio.sleep(10); await w.send('{"action":"heartbeat"}')
        h=asyncio.create_task(hb())
        try:
            while time.time()<end:
                try: m=json.loads(await asyncio.wait_for(w.recv(),max(.1,end-time.time())))
                except asyncio.TimeoutError: break
                if m.get("event")=="price": add("TWELVE",MAP.get(m["symbol"],m["symbol"]),float(m["timestamp"]),m["price"])
                elif m.get("event")!="heartbeat":
                    say("twelve", m.get("event"),m.get("status"),"ok:",[x.get("symbol") for x in m.get("success") or []],"fails:",[x.get("symbol") for x in m.get("fails") or []], m.get("messages") or m.get("message") or "")
        finally: h.cancel()
async def si(end):
    async with websockets.connect("wss://stream.sifting.io/ws/v1?key="+SI) as w:
        for p,s in (("us",US),("fx",["EURUSD","USDJPY"]),("cex",["BTCUSD","ETHUSD"])):
            await w.send(json.dumps({"op":"subscribe","product":p,"symbols":s}))
        async def hb():
            while True: await asyncio.sleep(40); await w.send('{"op":"ping"}')
        h=asyncio.create_task(hb())
        try:
            while time.time()<end:
                try: m=json.loads(await asyncio.wait_for(w.recv(),max(.1,end-time.time())))
                except asyncio.TimeoutError: break
                if m.get("f")=="tick":
                    p=m.get("p") or ((m["a"]+m["b"])/2 if m.get("a") and m.get("b") else None)
                    if p: add("SIFTING",m["s"],ms(m["t"]),p)
                elif m.get("f")!="pong": say("sifting",{k:m[k] for k in m if k not in("p","b","a")})
        finally: h.cancel()
async def yh(end):
    ys=US+["EURUSD=X","JPY=X","BTC-USD","ETH-USD"]
    async with websockets.connect("wss://streamer.finance.yahoo.com/?version=2") as w:
        async def sub():
            while True: await w.send(json.dumps({"subscribe":ys})); await asyncio.sleep(15)
        h=asyncio.create_task(sub())
        try:
            while time.time()<end:
                try: m=json.loads(await asyncio.wait_for(w.recv(),max(.1,end-time.time())))
                except asyncio.TimeoutError: break
                if not m.get("message"): continue
                d=PricingData(); d.ParseFromString(base64.b64decode(m["message"]))
                H[(d.id,d.market_hours)]=H.get((d.id,d.market_hours),0)+1
                add("YAHOO",YM.get(d.id,d.id),ms(d.time),d.price)
        finally: h.cancel()
async def guard(n,f,end):
    while time.time()<end-3:
        try: await f(end)
        except Exception as e: say(n,"error",type(e).__name__,e); await asyncio.sleep(5)
async def main():
    t0=time.time(); end=t0+DUR
    await asyncio.gather(guard("twelve",td,end),guard("sifting",si,end),guard("yahoo",yh,end)); return t0,end
t0,end=asyncio.run(main())
def q(v,p): v=sorted(v); return v[min(len(v)-1,int(p*len(v)))]
say("start",time.strftime("%H:%M:%S",time.gmtime(t0)),"UTC, seconds",DUR,"| numbers only, no prices")
for (f,s),v in sorted(R.items(),key=lambda x:(x[0][1],x[0][0])):
    a=[x[0] for x in v]; g=[b-c for b,c in zip(a[1:],a)] or [DUR]
    age=[x[0]-x[1] for x in v[1:]] or [v[0][0]-v[0][1]]
    ch=sum(1 for x,y in zip(v,v[1:]) if x[2]!=y[2])
    say(f"{s:7} {f:8} msgs {len(v):5} changes {ch:5} | sec between: median {st.median(g):.2f} p90 {q(g,.9):.1f} max {max(g):.1f} | age on arrival s: median {st.median(age):.2f} p90 {q(age,.9):.1f} max {max(age):.1f}")
def grid(k):
    v=R.get(k,[]); out=[];i=-1
    for n in range(int(DUR)):
        t=t0+n
        while i+1<len(v) and v[i+1][0]<=t: i+=1
        out.append(v[i][2] if i>=0 else None)
    return out
def diff(a,b,l):
    d=[]
    for n in range(20,DUR):
        m=n-l
        if 0<=m<DUR and a[n] and b[m]: d.append(abs(a[n]/b[m]-1)*100)
    return d
syms=sorted({s for _,s in R})
for A,B in (("TWELVE","YAHOO"),("SIFTING","YAHOO"),("TWELVE","SIFTING")):
    for s in syms:
        if (A,s) not in R or (B,s) not in R: continue
        a,b=grid((A,s)),grid((B,s)); d=diff(a,b,0)
        if not d: continue
        best=min(range(-90 if DUR>300 else -20,(91 if DUR>300 else 21)),key=lambda l:st.mean(diff(a,b,l) or [9]))
        say(f"{s:7} {A} vs {B} | gap % median {st.median(d):.4f} p95 {q(d,.95):.4f} max {max(d):.4f} | best match when {A} is {best}s behind, gap then {st.mean(diff(a,b,best)):.4f}")

import yfinance as yf
say("yahoo session codes (0 pre 1 regular 2 post)",{c:sum(v for (_,x),v in H.items() if x==c) for c in {x for _,x in H}})
for s in US:
    try: c=float(yf.Ticker(s).get_history_metadata()["regularMarketPrice"])
    except Exception as e: say(s,"close failed",type(e).__name__); continue
    o=[]
    for f in ("SIFTING","YAHOO","TWELVE"):
        v=[x[2] for x in R.get((f,s),[])]
        if v: o.append(f"{f} last vs close {(v[-1]/c-1)*100:+.3f}% range {(max(v)/min(v)-1)*100:.3f}% distinct {len(set(v))}")
    say(f"{s:5}"," | ".join(o))
