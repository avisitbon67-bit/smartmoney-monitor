"""Sends one test notification to every device of the owner account(s), and reports how many devices are registered.
Run from Actions > "Test push". Prints counts and status codes only (no addresses, no keys)."""
import sys
from quantbot.monitor import push
from quantbot.monitor.publish import supabase_from_env

cfg = supabase_from_env()
if not cfg.enabled:
    sys.exit("missing Supabase secrets")
subs = push._rest(cfg.url, cfg.service_key, "push_subs?select=endpoint,user_id,sub") or []
own = push.owners(cfg.url, cfg.service_key)
print(f"devices registered for notifications: {len(subs)} in all, {sum(s['user_id'] in own for s in subs)} on the owner account")
priv = push.vapid_keys(cfg.service_key)[0]
msg = {"title": "בדיקת התראות", "body": "אם ההודעה הזאת הגיעה, ההתראות עובדות ✅", "url": push.APP, "tag": "test"}
for s in subs:
    if s["user_id"] in own:
        kind = "app (Firebase)" if (s.get("sub") or {}).get("fcm") else "browser / installed web app"
        print(f"  {kind}: HTTP {push._send(s['sub'], msg, priv)}")
