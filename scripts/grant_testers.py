"""Give testers (Google Play's closed test, App Review's demo account) the Pro plan for free, or take it back.

Runs in Actions with the service key. Input: emails separated by commas, spaces or new lines; ACTION grant or
revoke; DAYS (grant only). A tester gets a "pro" subscription row marked direct_debit_id = "tester": every
section opens, but not the course, which only the owner account can play. A member who pays for real is
never touched. Printed: only how many were done and which emails are not registered yet.
"""
import json
import os
import re
import sys
import urllib.request
from datetime import datetime, timedelta, timezone

URL = os.environ.get("SUPABASE_URL", "").rstrip("/")
KEY = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")
MARK = "tester"


def typed(name: str) -> str:
    """The form's field, read from the event file. Passed as env it would be printed in this public run's log."""
    path = os.environ.get("GITHUB_EVENT_PATH", "")
    if not path:
        return ""
    with open(path, encoding="utf-8") as f:
        return str((json.load(f).get("inputs") or {}).get(name) or "")


def call(method, path, body=None, headers=None):
    h = {"apikey": KEY, "Authorization": "Bearer " + KEY, "Content-Type": "application/json", **(headers or {})}
    req = urllib.request.Request(URL + path, method=method, data=json.dumps(body).encode() if body is not None else None, headers=h)
    with urllib.request.urlopen(req, timeout=30) as r:  # noqa: S310
        raw = r.read()
        return json.loads(raw) if raw else None


def short(e: str) -> str:
    """Enough for the owner to recognise, not an address: the log is public."""
    return e[:2] + "***"


def parse_emails(text: str) -> list[str]:
    return sorted({e.lower() for e in re.split(r"[\s,;]+", text or "") if re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", e)})


def all_users(call=call) -> dict[str, str]:
    out, page = {}, 1
    while True:
        users = (call("GET", f"/auth/v1/admin/users?page={page}&per_page=200") or {}).get("users") or []
        out.update({(u.get("email") or "").lower(): u["id"] for u in users})
        if len(users) < 200:
            return out
        page += 1


def run(emails, action, days, call=call, now=None):
    now = now or datetime.now(timezone.utc)
    users = all_users(call)
    subs = {s["user_id"]: s for s in call("GET", "/rest/v1/subscriptions?select=user_id,direct_debit_id,status") or []}
    done, missing, paying = [], [], []
    for e in emails:
        uid = users.get(e)
        if not uid:
            missing.append(e)
            continue
        cur = subs.get(uid)
        if cur and cur.get("direct_debit_id") != MARK:
            paying.append(e)                     # a real subscription: leave it alone
            continue
        if action == "grant":
            row = {"user_id": uid, "plan": "pro", "period": "monthly", "status": "active", "direct_debit_id": MARK,
                   "payer_email": e, "current_period_end": (now + timedelta(days=days)).isoformat(),
                   "updated_at": now.isoformat()}
            call("POST", "/rest/v1/subscriptions?on_conflict=user_id", [row],
                 {"Prefer": "resolution=merge-duplicates,return=minimal"})
            done.append(e)
        elif cur:
            call("PATCH", f"/rest/v1/subscriptions?user_id=eq.{uid}&direct_debit_id=eq.{MARK}",
                 {"status": "canceled", "updated_at": now.isoformat()}, {"Prefer": "return=minimal"})
            done.append(e)
    return done, missing, paying


def main():
    if not (URL and KEY):
        sys.exit("missing SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY secrets")
    emails = parse_emails(os.environ.get("TESTER_EMAILS") or typed("emails"))
    action = os.environ.get("ACTION", "grant").strip().lower()
    if not emails or action not in ("grant", "revoke"):
        sys.exit("give at least one email, and action grant or revoke")
    days = int(os.environ.get("DAYS", "60") or 60)
    done, missing, paying = run(emails, action, days)
    verb = f"Pro for {days} days given to" if action == "grant" else "access taken back from"
    print(f"{verb} {len(done)} tester(s).")
    if missing:
        print(f"Not registered in the app yet ({len(missing)}): " + ", ".join(map(short, missing)))
        print("Ask them to register in the app with this email, then run again.")
    if paying:
        print(f"Skipped, they have a real paid subscription ({len(paying)}): " + ", ".join(map(short, paying)))


if __name__ == "__main__":
    main()
