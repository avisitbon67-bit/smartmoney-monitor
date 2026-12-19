"""Locks every video in the Vimeo folder of the app's course: hidden from vimeo.com and playable only
inside the app (embed allowed on the app's domain). Videos elsewhere (the website's course) are not touched.
Logs no IDs or links: Actions logs are public."""
import json, os, urllib.request

TOKEN = os.environ["VIMEO_TOKEN"]
FOLDER = os.environ.get("VIMEO_FOLDER", "קורס האפליקציה")
DOMAINS = [d for d in os.environ.get("VIMEO_DOMAINS", "avisitbon67-bit.github.io").split(",") if d]

def call(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request("https://api.vimeo.com" + path, data=data, method=method, headers={
        "Authorization": f"bearer {TOKEN}", "Content-Type": "application/json",
        "Accept": "application/vnd.vimeo.*+json;version=3.4"})
    with urllib.request.urlopen(req, timeout=30) as r:
        raw = r.read()
        return json.loads(raw) if raw else {}

folders = call("GET", "/me/projects?per_page=100&fields=uri,name")["data"]
folder = next((f for f in folders if f["name"].strip() == FOLDER), None)
if not folder:
    raise SystemExit(f"folder not found: {FOLDER}")
url, done = folder["uri"] + "/videos?per_page=100&fields=uri,name,privacy.view,privacy.embed", 0
while url:
    js = call("GET", url)
    for v in js["data"]:
        pv = v.get("privacy") or {}
        if pv.get("view") == "disable" and pv.get("embed") == "whitelist":
            continue                                   # already locked
        call("PATCH", v["uri"], {"privacy": {"view": "disable", "embed": "whitelist"}})
        for d in DOMAINS:
            call("PUT", f"{v['uri']}/privacy/domains/{d}")
        done += 1
        print("locked:", v["name"])
    url = (js.get("paging") or {}).get("next")
print(f"{done} videos locked to: {', '.join(DOMAINS)}")
