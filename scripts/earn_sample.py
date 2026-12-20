"""Print a real earnings summary (the same code the bot uses) for companies that reported in the last two weeks."""
import json, os, sys
from datetime import date, timedelta
from quantbot.edgar import EdgarClient
from quantbot.monitor.earnings import find_release, release_text, summarise

c = EdgarClient(os.environ["SEC_USER_AGENT"], min_interval=0.2)
key = os.environ["ANTHROPIC_API_KEY"]
day = (date.today() - timedelta(days=14)).isoformat()
done = 0
for sym in sys.argv[1:]:
    cik = c.cik_for(sym)
    sub = c.submissions(cik)
    rel = find_release(sub, day)
    if not rel:
        print(sym, "no results release in the last 14 days"); continue
    text, url = release_text(c, cik, rel["accession"], rel["primary"])
    s = summarise(sym, sub.get("name", sym), text, key)
    print("=====", sym, rel["filed"], url)
    print(json.dumps(s, ensure_ascii=False, indent=1))
    done += 1
    if done >= 2: break
