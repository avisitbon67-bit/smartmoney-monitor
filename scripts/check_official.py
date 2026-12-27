"""Prints what each official source answers to this machine: its robots.txt, its feed and one page. No AI, no secrets, publishes nothing."""
import sys
import urllib.error
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from quantbot.monitor import writers as WR           # noqa: E402
from quantbot.monitor.morning import OFFICIAL        # noqa: E402


def http(url: str) -> bytes:
    """The bot's own reader, with a line for every request."""
    try:
        raw = WR._http(url)
        print(f"    200  {len(raw):>8} bytes  {url}", flush=True)
        return raw
    except urllib.error.HTTPError as exc:
        body = " ".join(exc.read(4000).decode("utf-8", "replace").split())[:1500]
        print(f"    {exc.code}  {url}  server={exc.headers.get('server')}  body: {body}", flush=True)
        raise
    except Exception as exc:  # noqa: BLE001
        print(f"    ---  {url}  {type(exc).__name__}: {exc}", flush=True)
        raise


print("asking as:", WR.UA)
for name, url, country in OFFICIAL:
    print(f"\n{name}")
    try:
        if not WR.allowed(url, http):
            print("  NOT READ:", WR.refusal(url))
            continue
        print("  pause asked for:", WR._ROBOTS[WR._root(url)].crawl_delay(WR.UA) or "none")
        items = sorted(WR.parse_feed(WR.fetch(url, http), name, country), key=lambda i: i["ts"], reverse=True)
    except Exception as exc:  # noqa: BLE001
        print("  NOT READ:", WR._why(exc))
        continue
    print(f"  READ: {len(items)} items")
    for i in items[:3]:
        print(f"    {i['ts']:%d.%m %H:%M} UTC  {i['title'][:100]}")
    if items:
        print(f"  page text: {len(WR.page_text(items[0]['url'], http))} characters")
print("\ndone", datetime.now(timezone.utc).isoformat(timespec="seconds"))
