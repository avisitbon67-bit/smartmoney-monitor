"""Build the dashboard payload (one JSON document) and the alert feed from the database. Pure reads."""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import date, timedelta

from ..smartmoney import role_of
from .config import MonitorConfig
from .db import MonitorStore, now_utc
from .parsing import fund_changes, yoy
from .universe import SECTOR_NAMES_HE

ROLE_HE = {"ceo": "מנכ\"ל", "cfo": "סמנכ\"ל כספים", "officer": "נושא משרה", "director": "דירקטור",
           "ten_pct": "בעל 10%+", "other": "אחר"}
CODE_HE = {"P": "קנייה בשוק", "S": "מכירה בשוק", "A": "הענקה", "M": "מימוש אופציות", "F": "מס/ניכוי",
           "G": "מתנה", "D": "החזרה לחברה", "C": "המרה", "X": "מימוש"}


def _usd(v: float) -> str:
    v = abs(v or 0.0)
    for div, suf in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if v >= div:
            return f"${v / div:.1f}{suf}"
    return f"${v:.0f}"


def build_payload(store: MonitorStore, cfg: MonitorConfig, today: date | None = None, demo: bool = False) -> dict:
    today = today or date.today()
    comps = {c["symbol"]: c for c in store.companies()}
    syms = list(comps)
    sectors = [{"key": k, "name": SECTOR_NAMES_HE.get(k, k), "symbols": [s for s in v if s in comps]}
               for k, v in cfg.universe.items()]

    # ---- insiders
    since = (today - timedelta(days=cfg.insider_days)).isoformat()
    ins = store.insider_rows(syms, since, today.isoformat())
    insiders = []
    summ: dict[str, dict] = defaultdict(lambda: {"buy": 0.0, "sell": 0.0, "buyers": set(), "sellers": set(), "last": ""})
    for r in ins:
        role = role_of(r)
        if r["code"] in ("P", "S"):
            s = summ[r["symbol"]]
            who = r["owner_cik"] or r["owner_name"]
            if r["code"] == "P":
                s["buy"] += r["value"] or 0.0
                s["buyers"].add(who)
            else:
                s["sell"] += r["value"] or 0.0
                s["sellers"].add(who)
            s["last"] = max(s["last"], r["filing_date"])
        insiders.append({"symbol": r["symbol"], "owner": r["owner_name"], "role": role, "role_he": ROLE_HE[role],
                         "title": r["officer_title"], "code": r["code"], "code_he": CODE_HE.get(r["code"], r["code"]),
                         "txn_date": r["txn_date"], "filing_date": r["filing_date"], "shares": r["shares"],
                         "price": r["price"], "value": r["value"], "owned_after": r["owned_after"],
                         "plan": bool(r["is_10b5_1"]), "accession": r["accession"],
                         "url": _form4_url(comps.get(r["symbol"]), r["accession"])})
    insiders.sort(key=lambda x: (x["filing_date"], x["value"] or 0), reverse=True)
    insider_summary = {s: {"buy": v["buy"], "sell": v["sell"], "net": v["buy"] - v["sell"], "n_buyers": len(v["buyers"]),
                           "n_sellers": len(v["sellers"]), "last": v["last"]} for s, v in summ.items()}

    # ---- institutions: 13D/G on the companies + 13F changes of tracked funds
    hsince = (today - timedelta(days=cfg.holders_days)).isoformat()
    holders = store.rows("SELECT * FROM holders13 WHERE filing_date>=? ORDER BY filing_date DESC", (hsince,))
    funds = [f for f in fund_changes(store.inst_rows(today.isoformat(), list(cfg.funds)), store.cusip_map()) if f["symbol"] in comps]
    for f in funds:
        f["fund"] = cfg.funds.get(f["fund_cik"], f["fund"])
    funds.sort(key=lambda f: (f["filing_date"], abs((f["value"] or 0) - (f["prev_value"] or 0))), reverse=True)

    # ---- options: latest snapshot per symbol
    options = []
    for r in store.rows("SELECT o.*, f.contracts, f.price, f.ts FROM opt_daily o LEFT JOIN opt_flagged f "
                        "ON f.asof=o.asof AND f.symbol=o.symbol WHERE o.asof=(SELECT MAX(asof) FROM opt_daily x WHERE x.symbol=o.symbol)"):
        hist = store.options_history(r["symbol"], r["asof"], cfg.options.history_days)
        avg_flag = sum(h["flagged_premium"] for h in hist) / len(hist) if hist else None
        cv, pv = r["call_volume"] or 0.0, r["put_volume"] or 0.0
        options.append({"symbol": r["symbol"], "asof": r["asof"], "ts": r["ts"], "price": r["price"], "score": r["score"],
                        "net_premium": r["net_signed_premium"], "flagged_premium": r["flagged_premium"],
                        "n_flagged": r["n_flagged"], "call_volume": cv, "put_volume": pv,
                        "pc_ratio": (pv / cv) if cv else None,
                        "vs_avg": (r["flagged_premium"] / avg_flag) if avg_flag else None,
                        "contracts": json.loads(r["contracts"] or "[]")})
    options.sort(key=lambda o: -(o["flagged_premium"] or 0))

    # ---- reports + fundamentals
    rsince = (today - timedelta(days=cfg.reports_days)).isoformat()
    reports = store.rows("SELECT * FROM reports WHERE filing_date>=? ORDER BY filing_date DESC", (rsince,))
    fund_rows = store.rows("SELECT * FROM fundamentals ORDER BY period_end")
    ser: dict[str, dict[str, dict]] = defaultdict(lambda: defaultdict(dict))
    for r in fund_rows:
        ser[r["symbol"]][r["metric"]][r["period_end"]] = {"start": r["period_start"], "end": r["period_end"],
                                                          "value": r["value"], "derived": bool(r["derived"]),
                                                          "filed": r["filed"]}
    fundamentals = {}
    for sym, m in ser.items():
        rev = m.get("revenue", {})
        last = max(rev) if rev else max((max(v) for v in m.values() if v), default=None)
        if not last:
            continue
        row = {"period_end": last, "revenue_q": [rev[e]["value"] for e in sorted(rev)][-8:]}
        for metric in ("revenue", "net_income", "eps"):
            s = m.get(metric, {})
            row[metric] = s.get(last, {}).get("value")
            row[metric + "_yoy"] = yoy(s, last)
            row[metric + "_derived"] = s.get(last, {}).get("derived", False)
        fundamentals[sym] = row
    last_report = {}
    for r in reports:
        last_report.setdefault(r["symbol"], r)

    payload = {
        "generated_at": now_utc(), "today": today.isoformat(), "demo": demo,
        "sectors": sectors, "companies": comps, "jobs": store.jobs(),
        "insiders": insiders[:3000], "insider_summary": insider_summary,
        "holders": holders, "funds": funds[:4000], "fund_names": cfg.funds,
        "options": options, "reports": reports, "fundamentals": fundamentals, "last_report": last_report,
        "settings": {"insider_days": cfg.insider_days, "holders_days": cfg.holders_days,
                     "options_provider": cfg.options.provider},
    }
    payload["alerts"] = build_alerts(payload, cfg, today)
    return payload


def _form4_url(c: dict | None, acc: str) -> str:
    if not c or not c.get("cik"):
        return ""
    return f"https://www.sec.gov/Archives/edgar/data/{int(c['cik'])}/{acc.replace('-', '')}/{acc}-index.htm"


def build_alerts(p: dict, cfg: MonitorConfig, today: date) -> list[dict]:
    a = cfg.alerts
    comps = p["companies"]
    out: list[dict] = []

    def add(d: str, sym: str, typ: str, sev: str, text: str, url: str = ""):
        out.append({"date": d, "symbol": sym, "sector": (comps.get(sym) or {}).get("sector", ""), "type": typ,
                    "severity": sev, "text": text, "url": url})

    # insiders
    buys_by_sym: dict[str, list[dict]] = defaultdict(list)
    for r in p["insiders"]:
        if r["code"] == "P" and (r["value"] or 0) >= a.insider_buy_usd:
            sev = "high" if r["role"] in ("ceo", "cfo") else "medium"
            add(r["filing_date"], r["symbol"], "insider_buy", sev,
                f"{r['role_he']} {r['owner']} קנה בשוק {_usd(r['value'])} (${r['price']:.2f} למניה)", r["url"])
        if r["code"] == "P":
            buys_by_sym[r["symbol"]].append(r)
        if r["code"] == "S" and not r["plan"] and (r["value"] or 0) >= a.insider_sell_usd:
            add(r["filing_date"], r["symbol"], "insider_sell", "medium",
                f"{r['role_he']} {r['owner']} מכר {_usd(r['value'])} (לא במסגרת תוכנית 10b5-1)", r["url"])
    cutoff = (today - timedelta(days=a.cluster_days)).isoformat()
    for sym, rows in buys_by_sym.items():
        recent = [r for r in rows if r["filing_date"] >= cutoff]
        owners = {r["owner"] for r in recent}
        if len(owners) >= a.cluster_buyers:
            add(max(r["filing_date"] for r in recent), sym, "insider_cluster", "high",
                f"קנייה מקובצת: {len(owners)} בעלי עניין קנו ב-{a.cluster_days} הימים האחרונים, סה\"כ "
                f"{_usd(sum(r['value'] or 0 for r in recent))}")
    # 13D / 13G
    for h in p["holders"]:
        activist = "13D" in h["form"]
        who = h["holder"] or "מחזיק"
        pct = f" ({h['pct']:.1f}%)" if h.get("pct") else ""
        if h["form"].endswith("/A"):
            if activist:
                add(h["filing_date"], h["symbol"], "holder_13d", "medium", f"עדכון 13D: {who}{pct}", h["url"])
            continue
        add(h["filing_date"], h["symbol"], "holder_13d" if activist else "holder_13g", "high" if activist else "low",
            (f"דיווח 13D (משקיע אקטיביסט, מעל 5%): {who}{pct}" if activist else f"דיווח 13G (מעל 5%): {who}{pct}"), h["url"])
    # funds
    for f in p["funds"]:
        big = max(f["value"] or 0, f["prev_value"] or 0) >= a.fund_min_value_usd
        if not big or f["kind"] in ("hold", "first_report"):
            continue
        if f["kind"] == "new":
            txt, sev = f"{f['fund']} פתחה פוזיציה חדשה: {_usd(f['value'])}", "medium"
        elif f["kind"] == "exit":
            txt, sev = f"{f['fund']} יצאה מהפוזיציה (היה {_usd(f['prev_value'])})", "medium"
        elif abs(f["change_pct"] or 0) >= a.fund_change_pct:
            verb = "הגדילה" if f["change_pct"] > 0 else "הקטינה"
            txt, sev = f"{f['fund']} {verb} את ההחזקה ב-{abs(f['change_pct']) * 100:.0f}% (רבעון {f['period']})", "low"
        else:
            continue
        add(f["filing_date"], f["symbol"], "fund_" + f["kind"], sev, txt + " · 13F מתפרסם עד 45 יום אחרי סוף הרבעון")
    # options
    for o in p["options"]:
        if (o["flagged_premium"] or 0) >= a.options_premium_usd:
            side = "שורית (Calls)" if (o["net_premium"] or 0) > 0 else "דובית (Puts)"
            mult = f", פי {o['vs_avg']:.1f} מהממוצע" if o.get("vs_avg") else ""
            add(o["asof"], o["symbol"], "options", "high" if (o.get("vs_avg") or 0) >= 3 else "medium",
                f"פעילות אופציות חריגה: {o['n_flagged']} חוזים, פרמיה {_usd(o['flagged_premium'])}, נטייה {side}{mult}")
    # reports
    recent = (today - timedelta(days=10)).isoformat()
    for r in p["reports"]:
        if r["filing_date"] < recent:
            continue
        kind = {"earnings": "הודעת תוצאות (8-K 2.02)", "quarterly": "דוח רבעוני 10-Q", "annual": "דוח שנתי 10-K"}[r["kind"]]
        extra = ""
        fd = p["fundamentals"].get(r["symbol"])
        if fd and fd.get("revenue_yoy") is not None and r["kind"] != "earnings":
            extra = f" · הכנסות {fd['revenue_yoy'] * 100:+.1f}% משנה קודמת"
        sev = "medium"
        if fd and abs(fd.get("revenue_yoy") or 0) >= a.revenue_yoy_pct and r["kind"] != "earnings":
            sev = "high"
        add(r["filing_date"], r["symbol"], "report_" + r["kind"], sev, kind + extra, r["url"])
    order = {"high": 0, "medium": 1, "low": 2}
    out.sort(key=lambda x: (x["date"], -order[x["severity"]]), reverse=True)
    return out[:600]
