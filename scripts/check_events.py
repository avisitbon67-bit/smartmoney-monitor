"""Prints company events written from real 8-K filings, next to their source. Publishes nothing. Usage: check_events.py NVDA TSLA ... [--n 3]"""
import os
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from quantbot.monitor import events as CE                       # noqa: E402
from quantbot.monitor.collectors import make_client             # noqa: E402
from quantbot.monitor.config import MonitorConfig               # noqa: E402
from quantbot.monitor.db import MonitorStore                    # noqa: E402

cfg = MonitorConfig(sec_user_agent=os.environ["SEC_USER_AGENT"].strip())
cl, st, tot = make_client(cfg), MonitorStore(":memory:"), [0, 0, 0, 0]
import json                                                     # noqa: E402
ct = {v["ticker"]: v for v in json.loads(cl._get("https://www.sec.gov/files/company_tickers.json")).values()}
for s in sys.argv[1:]:
    CE.queue_from(st, s, ct[s]["cik_str"], cl.submissions(ct[s]["cik_str"]), date.today())
    for e in st.rows("SELECT * FROM co_events WHERE symbol=? AND status='wait' ORDER BY filed DESC LIMIT 4", (s,)):
        text = CE.filing_text(cl, e)
        o = CE.write_event(s, ct[s]["title"], e["filed"], text, os.environ["ANTHROPIC_API_KEY"].strip())
        tot = [a + b for a, b in zip(tot, (o or {}).get("usage") or (0, 0, 0, 0))]
        print(f"\n#### {s} {e['filed']} items {e['items']} -> {'NONE' if o is None else 'HIDE' if o.get('show') is False else o['k']}\nT: {(o or {}).get('t')}\nX: {(o or {}).get('x')}\nW: {(o or {}).get('w')}\nSRC: {' '.join(text.split())[:200]}")
print("tokens", tot)
got = CE.feed_ciks(cl._get(CE.FEED.format(0)))
print("feed", len(got), list(got.items())[:3])
