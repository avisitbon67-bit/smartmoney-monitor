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
probe = p.list_quotes(["SPY"])["SPY"]; day = probe[2]; print("session", day)
tracked = [r["ticker"] for r in st.rows("SELECT ticker FROM wide_index ORDER BY ticker LIMIT 520")]
for turn in (1, 2, 3):                       # as in the bot: the list, then the tracked companies one by one
    st.db.execute("DELETE FROM wide_px"); t = time.time(); W.refresh_live(st, p, day); a = time.time() - t
    t = time.time(); q = p.quotes(tracked); print(f"turn {turn}: list {a:.1f}s, tracked {len(q)} in {time.time()-t:.0f}s")
after = {r["ticker"]: (r["close"], r["prev"], r["date"]) for r in st.rows("SELECT * FROM wide_px")}
print("have a price", len(after), "| day change over 100%:", [(s, round(v[0] / v[1] - 1, 2)) for s, v in after.items() if v[0] / v[1] > 2][:12])
print({s: after.get(s) for s in ("TSEM", "ANT")})
