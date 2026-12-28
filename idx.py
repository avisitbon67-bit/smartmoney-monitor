import os,json,time,asyncio,base64,statistics as st,websockets
from yfinance.pricing_pb2 import PricingData
K=os.environ["SI"].strip(); L={};D={};B={}
P={"US500":["^GSPC","ES=F"],"US100":["^NDX","NQ=F"],"US30":["^DJI","YM=F"],"US2000":["^RUT","RTY=F"],"USCOMP":["^IXIC"],"USVOL":["^VIX"],"USDX":["DX-Y.NYB"],"XAUUSD":["GC=F"],"WTIUSD":["CL=F"],"UKOUSD":["BZ=F"],"NATGAS":["NG=F"],"XAGUSD":["SI=F"]}
def say(*a): print("CHECK",*[str(x).replace(K,"***")[:300] for x in a],flush=True)
async def s():
    async with websockets.connect("wss://stream.sifting.io/ws/v1?key="+K) as w:
        for p,q in (("idx",["US500","US100","US30","US2000","USCOMP","USVOL","USDX"]),("com",["XAUUSD","XAGUSD","WTIUSD","UKOUSD","NATGAS"])): await w.send(json.dumps({"op":"subscribe","product":p,"symbols":q}))
        async for m in w:
            m=json.loads(m)
            if m.get("f")=="tick": L[m["s"]]=float(m.get("p") or (m["a"]+m["b"])/2)
async def y():
    async with websockets.connect("wss://streamer.finance.yahoo.com/?version=2") as w:
        await w.send(json.dumps({"subscribe":[a for v in P.values() for a in v]}))
        async for m in w:
            m=json.loads(m)
            if m.get("message"):
                d=PricingData();d.ParseFromString(base64.b64decode(m["message"]));L[d.id]=d.price;D.setdefault(d.id,d.change_percent)
async def c():
    for _ in range(150):
        await asyncio.sleep(1)
        for a,v in P.items():
            for b in v:
                if a in L and b in L: B.setdefault((a,b),[]).append((L[a]/L[b]-1)*100)
async def main():
    t=[asyncio.create_task(f()) for f in (s,y)]; await c()
    for x in t:
        if x.done(): say("stream ended",type(x.exception()).__name__)
        x.cancel()
asyncio.run(main())
for k,v in B.items(): say(k[0],"vs",k[1],"| gap % median",round(st.median(v),3),"min",round(min(v),3),"max",round(max(v),3),"n",len(v))
say("missing",[(a,b) for a,v in P.items() for b in v if (a,b) not in B])
