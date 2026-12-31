import logging; logging.basicConfig(level=logging.INFO, format="%(message)s")
from quantbot.monitor.collectors import job_indices
from quantbot.monitor.db import MonitorStore
st = MonitorStore(":memory:"); job_indices(st, None)
for s, (px, pc, d) in st.kv_get("indices").items():
    print("RES", s, round(px, 4), pc and round(pc, 4), d, pc and f"{(px/pc-1)*100:+.2f}%")
from quantbot.monitor.prices import YFinancePrices
from quantbot.monitor.collectors import FUTURES, COMMODITIES
P=YFinancePrices(); S=[s for s,_,_ in FUTURES+COMMODITIES if s.endswith("=F")]
q,l=P.day_quote(S),P.last_settlement(S)
for s in S: print("RAW", s, q.get(s), l.get(s))
