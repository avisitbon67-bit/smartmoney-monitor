"""Runs the light scan's live prices against Yahoo in a throw-away database. By hand (Check live prices). Publishes nothing."""
import os, time
from collections import Counter
from types import SimpleNamespace
from quantbot.monitor import wide as W
from quantbot.monitor.db import MonitorStore
from quantbot.monitor.prices import YFinancePrices
import requests

class C:
    def _get(self, url): return requests.get(url, headers={"User-Agent": os.environ["SEC_USER_AGENT"]}, timeout=60).content
st, p = MonitorStore(":memory:"), YFinancePrices()
W.ensure_schema(st); print("listed", W.refresh_index(C(), st))
t = time.time(); W.refresh_prices(st, p, set()); print(f"final daily prices: {time.time()-t:.0f}s")
day = Counter(r["date"] for r in st.rows("SELECT date FROM wide_px")).most_common(1)[0][0]
before = {r["ticker"]: r["close"] for r in st.rows("SELECT ticker, close FROM wide_px")}
t = time.time(); W.refresh_live(st, p, day); print(f"live prices for {day}: {time.time()-t:.1f}s")
after = {r["ticker"]: (r["close"], r["prev"], r["date"]) for r in st.rows("SELECT * FROM wide_px")}
print("have a price:", len(before), "->", len(after))
print("over 1% apart, price above $1:", sum(1 for s, v in after.items() if s in before and before[s] > 1 and abs(v[0] / before[s] - 1) > .01))
print("day change over 100%:", [(s, round(v[0] / v[1] - 1, 2)) for s, v in after.items() if v[1] and v[0] / v[1] > 2][:12])
print({s: after.get(s) for s in ("TSEM", "ANT")})
