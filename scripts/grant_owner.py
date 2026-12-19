"""Mark one account as the app's owner (role "owner" in app_metadata). Runs in Actions with the service key.

The email comes from the OWNER_EMAIL input. Nothing secret is printed: only whether the account was found.
"""
import json
import os
import sys
import urllib.request

URL = os.environ["SUPABASE_URL"].rstrip("/")
KEY = os.environ["SUPABASE_SERVICE_ROLE_KEY"]
EMAIL = os.environ.get("OWNER_EMAIL", "").strip().lower()


def call(method, path, body=None):
    req = urllib.request.Request(URL + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"apikey": KEY, "Authorization": "Bearer " + KEY, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read() or b"{}")


def main():
    if not EMAIL:
        sys.exit("no email given")
    user, page = None, 1
    while not user:
        users = call("GET", f"/auth/v1/admin/users?page={page}&per_page=200").get("users") or []
        user = next((u for u in users if (u.get("email") or "").lower() == EMAIL), None)
        if len(users) < 200:
            break
        page += 1
    if not user:
        sys.exit("account not found: register in the app with this email first, then run again")
    meta = dict(user.get("app_metadata") or {}, role="owner")
    call("PUT", f"/auth/v1/admin/users/{user['id']}", {"app_metadata": meta})
    print("owner role set. Log out and back in on the app to see it.")


if __name__ == "__main__":
    main()
