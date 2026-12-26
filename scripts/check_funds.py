"""Trial of the 13F list against the real SEC data, in a throw-away database. Publishes nothing, notifies nobody."""
import re, collections, json, logging, sys, time
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from quantbot.edgar import EdgarClient
from quantbot.monitor import collectors as C, funds as F
from quantbot.monitor.config import AlertCfg, load_monitor_config
from quantbot.monitor.db import MonitorStore
from quantbot.monitor.parsing import fund_changes
from quantbot.monitor.payload import build_alerts, close_at
from quantbot.monitor.scoring import institutional_score

logging.basicConfig(level=logging.INFO, format="%(message)s")
cfg = load_monitor_config("monitor.example.toml")
C.JOB_BUDGET_S = 5400
client = EdgarClient(cfg.sec_user_agent, cache_dir=None)
Path("trial").mkdir(exist_ok=True)
st = MonitorStore("trial/t.sqlite")
print("companies", C.sync_companies(client, st, cfg))
t = time.time(); C.job_funds(client, st, cfg); print("first fill, seconds:", round(time.time() - t))
t = time.time(); C.job_funds(client, st, cfg); print("second run, seconds:", round(time.time() - t))
fol, stars = F.tracked(st, cfg), st.kv_get("funds_stars") or []
print("db MB", round(Path("trial/t.sqlite").stat().st_size / 1e6, 1), "| cusips mapped", len(st.cusip_map()))
C.job_prices(st, cfg)
CL = st.closes()
print("prices", len(CL))
from datetime import timedelta
OLD = (date.today() - timedelta(days=330)).isoformat()
comps = {c["symbol"]: c for c in st.companies()}
t = time.time()
rows = [f for f in fund_changes([r for r in st.inst_rows(date.today().isoformat(), list(fol)) if r["period"] >= OLD], st.cusip_map(), close_at(CL)) if f["symbol"] in comps]
for f in rows:
    f["fund"] = fol.get(f["fund_cik"], f["fund"])
print("changes", len(rows), "seconds", round(time.time() - t, 1), "| funds with data", len({f["fund_cik"] for f in rows}), "of", len(fol))
print("latest period per fund", collections.Counter({f["fund_cik"]: f["period"] for f in rows}.values()).most_common(8))
print("kinds", collections.Counter(f["kind"] for f in rows))
got = {f["fund_cik"] for f in rows}
print("followed without data:", [fol[c] for c in fol if c not in got])
print("companies without any fund:", sorted(set(comps) - {f["symbol"] for f in rows}))
out = F.for_phone(rows, set(stars))
phone = s = json.dumps(out, ensure_ascii=False, separators=(",", ":")); Path("trial/inst.json").write_text(s, encoding="utf-8")
print("phone file MB", round(len(s) / 1e6, 2), "rows", len(out["funds"]))
Path("trial/list.json").write_text(json.dumps({"funds": fol, "stars": stars}, ensure_ascii=False), encoding="utf-8")
print("STARS", [fol[c] for c in stars])
base = {k: [] for k in ("insiders", "holders", "options", "reports")}
for label, sel in (("15", [f for f in rows if f["fund_cik"] in cfg.funds]), ("all", rows)):
    al = [a for a in build_alerts({**base, "companies": comps, "fundamentals": {}, "funds": sel}, cfg, date.today()) if a["type"] == "funds_flow"]
    print("alerts", label, collections.Counter(a["severity"] for a in al))
    for a in [a for a in al if a["severity"] == "high"][:15] or al[:5]:
        print("   ", a["symbol"], a["severity"], a["text"])
by = collections.defaultdict(list)
for f in rows:
    by[f["symbol"]].append(f)
new = {s: institutional_score(v, s) for s, v in by.items()}
old = {s: institutional_score([f for f in v if f["fund_cik"] in cfg.funds], s) for s, v in by.items()}
d = sorted(abs((new[s] or 0) - (old[s] or 0)) for s in by)
print("institutional score change: median", round(d[len(d) // 2], 3), "max", round(d[-1], 3), "| sign flips", sum((new[s] or 0) * (old[s] or 0) < 0 for s in by), "of", len(by))

from quantbot.monitor.parsing import share_factors
raw = [r for r in st.inst_rows(date.today().isoformat(), list(fol)) if r["period"] >= OLD]
cm = st.cusip_map(); iss = {r["cusip"]: r["issuer"] for r in raw}; cnt = collections.Counter((r["cusip"], r["period"]) for r in raw)
fac = share_factors(raw, cm, close_at(CL))
print("SPLITS", [(cm[c], c, p, round(k, 3), cnt[c, p]) for (c, p), k in fac.items() if k and k != 1])
rej = [(cm[c], iss[c], p, cnt[c, p]) for (c, p), k in fac.items() if k is None]
print("REJECTED", len(rej), sorted(rej, key=lambda x: -x[3])[:40])
nf = {s: len({f["fund_cik"] for f in v}) for s, v in by.items()}
print("FEW FUNDS", sorted(((n, s) for s, n in nf.items()))[:25])
print("NEUTRALISED", sorted({f["symbol"] for f in rows if f["kind"] == "first_report" and f["prev_period"]}))
top = sorted(out["breadth"].items(), key=lambda x: -((x[1].get("new", 0) + x[1].get("add", 0)) - (x[1].get("trim", 0) + x[1].get("exit", 0))))
print("MOST BOUGHT", top[:12]); print("MOST SOLD", top[-12:])

print("BIG", [n for n in fol.values() if re.search("VANGUARD|BLACKROCK|STATE STREET", n.upper())])
import base64, gzip                      # public SEC data, for the preview page
b = base64.b64encode(gzip.compress(phone.encode("utf-8"), 9)).decode()
for i in range(0, len(b), 4000):
    print("B64|" + b[i:i + 4000])
