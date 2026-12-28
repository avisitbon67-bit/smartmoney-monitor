import os,json,gzip,time,urllib.request,urllib.error,asyncio,statistics as st,websockets
K=os.environ["SI"].strip()
def say(*a): print("CHECK",*[str(x).replace(K,"***")[:700] for x in a],flush=True)
def get(p):
    try:
        r=urllib.request.urlopen(urllib.request.Request("https://api.sifting.io/v1/"+p,headers={"X-API-Key":K,"Accept-Encoding":"gzip","User-Agent":"LordsAlertsBot/1.0"}),timeout=30);b=r.read()
        return 200,json.loads(gzip.decompress(b) if b[:2]==b"\x1f\x8b" else b)
    except urllib.error.HTTPError as e: return e.code,{}
    except Exception as e: return type(e).__name__,{}
def ts(t):
    t=float(t)
    while t>1e11: t/=1000
    return t
want=open("syms.txt").read().split(",")
s,j=get("snapshot/stocks"); now=time.time(); d={x["s"]:x for x in j.get("data",[])}
say("stocks snapshot",s,"count",len(d)); norm=lambda x:x.replace("-",".")
miss=[w for w in want if w not in d and norm(w) not in d and w.replace("-","") not in d]
say("our list",len(want),"missing",len(miss),miss)
age=sorted(now-ts(x["t"]) for w in want for x in [d.get(w) or d.get(norm(w))] if x)
if age: say("age s of our list: median",round(st.median(age),1),"p90",round(age[int(.9*len(age))],1),"max",round(age[-1],1),"older than 60s:",sum(a>60 for a in age))
for v in ("indices","index","idx","commodities"):
    s,j=get("snapshot/"+v); say("snapshot",v,s,[x["s"] for x in j.get("data",[])][:60])
async def m():
    async with websockets.connect("wss://stream.sifting.io/ws/v1?key="+K) as w:
        await w.send(json.dumps({"op":"subscribe","product":"idx","symbols":["US500","SPX","SPX500","US100","NDX","NAS100","US30","DJI","US2000","RUT","USVOL","VIX"]}))
        await w.send(json.dumps({"op":"subscribe","product":"com","symbols":["XAUUSD","XAGUSD","WTIUSD","UKOUSD","NATGAS","COPPERUSD","XCUUSD"]}))
        end=time.time()+25;c={}
        while time.time()<end:
            try:x=json.loads(await asyncio.wait_for(w.recv(),max(.1,end-time.time())))
            except asyncio.TimeoutError:break
            if x.get("f")=="tick":c.setdefault(x["s"],[]).append(time.time()-ts(x["t"]))
            else:say(x)
        for k,v in sorted(c.items()):say(k,"msgs in 25s",len(v),"age last",round(v[-1],2))
asyncio.run(m())
