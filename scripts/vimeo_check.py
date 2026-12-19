"""Lists the owner's Vimeo folders and video titles (no IDs or links: Actions logs are public)."""
import json, os, urllib.request
from collections import defaultdict

TOKEN = os.environ["VIMEO_TOKEN"]

def get(path):
    req = urllib.request.Request("https://api.vimeo.com" + path, headers={
        "Authorization": f"bearer {TOKEN}", "Accept": "application/vnd.vimeo.*+json;version=3.4"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())

me = get("/me?fields=name,account")
print("account:", me.get("account"))
folders = defaultdict(list)
url = "/me/videos?per_page=100&fields=name,duration,parent_folder.name,privacy.view,privacy.embed,status"
while url:
    js = get(url)
    for v in js["data"]:
        f = (v.get("parent_folder") or {}).get("name") or "(no folder)"
        folders[f].append(v)
    url = (js.get("paging") or {}).get("next")
for f, vs in folders.items():
    print(f"\n== {f}: {len(vs)} videos")
    for v in sorted(vs, key=lambda v: v["name"]):
        p = v.get("privacy") or {}
        print(f"  {v['name']} | {v['duration']//60}:{v['duration']%60:02d} | view={p.get('view')} embed={p.get('embed')} | {v.get('status')}")
