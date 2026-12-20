"""Print a real earnings summary and its comparison with the consensus (the same code the bot uses)."""
import json, os, sys
from datetime import date, timedelta
from quantbot.edgar import EdgarClient
from quantbot.monitor.earnings import find_release, release_text, summarise, compare, verdict_line
from quantbot.monitor.prices import YFinancePrices

c, yp = EdgarClient(os.environ["SEC_USER_AGENT"], min_interval=0.2), YFinancePrices()
key = os.environ["ANTHROPIC_API_KEY"]
for sym in sys.argv[1:]:
    cik = c.cik_for(sym)
    sub = c.submissions(cik)
    rel = find_release(sub, (date.today() - timedelta(days=14)).isoformat())
    if not rel:
        print(sym, "no release"); continue
    text, url = release_text(c, cik, rel["accession"], rel["primary"])
    s = summarise(sym, sub.get("name", sym), text, key)
    est = {"eps": yp.eps_estimate_reported(sym, rel["filed"])}
    print("ESTIMATES NOW", sym, json.dumps(yp.estimates(sym)))
    print("=====", sym, rel["filed"], url)
    print(json.dumps({"sum": s, "est": est, "cmp": compare(s, est)}, ensure_ascii=False, indent=1))
