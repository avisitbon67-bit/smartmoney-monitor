"""MADE-UP data for previewing the panel without network access. Every number here is random;
the payload is flagged ``demo = True`` and the panel shows a banner saying so."""
from __future__ import annotations

import random
from datetime import date, timedelta

from .config import MonitorConfig
from .db import MonitorStore
from .universe import sector_of

NAMES = ["J. Smith", "A. Chen", "M. Rossi", "L. Cohen", "R. Patel", "S. Müller", "D. Levi", "K. Tanaka", "P. Novak", "E. Garcia"]
TITLES = ["Chief Executive Officer", "Chief Financial Officer", "EVP, General Counsel", "Director", "Director",
          "Chief Operating Officer", "SVP Sales", "Director", "Chief Technology Officer", "10% Owner"]


def _qends(today: date, n: int, lag_days: int = 0) -> list[date]:
    """The last n calendar-quarter ends that are at least lag_days old, oldest first."""
    out, y, m = [], today.year, ((today.month - 1) // 3) * 3
    while len(out) < n:
        if m == 0:
            y, m = y - 1, 12
        e = date(y, m, 31 if m in (3, 12) else 30)
        if (today - e).days >= lag_days:
            out.append(e)
        m -= 3
    return out[::-1]


def build_demo(store: MonitorStore, cfg: MonitorConfig, today: date | None = None, seed: int = 11) -> None:
    rnd = random.Random(seed)
    today = today or date.today()
    secs = sector_of(cfg.universe)
    store.set_companies([{"symbol": s, "sector": sec, "cik": None, "title": f"{s} (demo)"} for s, sec in secs.items()])
    ins, h13, inst, cmap, rep, fun = [], [], [], {}, [], []
    funds = list(cfg.funds.items())
    for k, (sym, sec) in enumerate(secs.items()):
        px = rnd.uniform(30, 600)
        # insiders
        for j in range(rnd.randint(1, 7)):
            buy = rnd.random() < 0.18
            who = rnd.randrange(len(NAMES))
            fd = today - timedelta(days=rnd.randint(0, 85))
            sh = rnd.choice([500, 1200, 3000, 8000, 20000, 60000]) * (1 if buy else 2)
            p = round(px * rnd.uniform(0.95, 1.05), 2)
            ins.append({"accession": f"demo-{k}-{j}", "idx": 0, "symbol": sym, "issuer_cik": "", "owner_cik": f"o{k}{who}",
                        "owner_name": NAMES[who], "is_officer": int("Director" not in TITLES[who]), "is_director": int("Director" in TITLES[who]),
                        "is_ten_pct": int("10%" in TITLES[who]), "officer_title": TITLES[who], "txn_date": (fd - timedelta(days=2)).isoformat(),
                        "filing_date": fd.isoformat(), "code": "P" if buy else rnd.choice(["S", "S", "S", "M", "A", "F"]),
                        "acq_disp": "A" if buy else "D", "shares": sh, "price": p, "value": sh * p, "owned_after": sh * rnd.randint(3, 40),
                        "is_10b5_1": int(not buy and rnd.random() < 0.6)})
        # 13D / 13G
        if rnd.random() < 0.22:
            form = rnd.choice(["SCHEDULE 13G", "SCHEDULE 13G/A", "SCHEDULE 13G/A", "SCHEDULE 13D"])
            h13.append({"accession": f"demo-h-{k}", "symbol": sym, "form": form,
                        "filing_date": (today - timedelta(days=rnd.randint(0, 200))).isoformat(),
                        "holder": rnd.choice(["Vanguard Group", "BlackRock", "State Street", "Elliott Investment Mgmt", "Starboard Value"]),
                        "pct": round(rnd.uniform(5, 9.5), 1), "shares": rnd.randint(5, 90) * 1e6, "url": "https://www.sec.gov/"})
        # 13F (two quarters)
        cusip = f"DEMO{k:05d}"
        cmap[cusip] = sym
        for cik, name in rnd.sample(funds, rnd.randint(3, 9)):
            base = rnd.uniform(1e5, 4e7)
            mult = rnd.choice([0, 0.5, 0.8, 0.95, 1, 1, 1, 1, 1.05, 1.1, 1.4, 2.0, 1, 1, 1, 1])
            (p_old, p_new) = _qends(today, 2, 46)
            for period, fdate, shares in ((p_old.isoformat(), (p_old + timedelta(days=44)).isoformat(), 0 if rnd.random() < 0.1 else base),
                                          (p_new.isoformat(), (p_new + timedelta(days=44)).isoformat(), base * mult)):
                if shares:
                    inst.append({"filer_cik": cik, "filer_name": name, "period": period, "filing_date": fdate, "cusip": cusip,
                                 "issuer": sym, "shares": shares, "value": shares * px})
        # options: 20 quiet days + today
        hist = [rnd.gauss(0, 4e5) for _ in range(20)]
        for d, net in enumerate(hist):
            day = (today - timedelta(days=28 - d)).isoformat()
            store.upsert_options_daily([{"asof": day, "symbol": sym, "net_signed_premium": net, "flagged_premium": abs(net) * 1.5,
                                         "call_volume": rnd.randint(int(2e3), int(9e4)), "put_volume": rnd.randint(int(2e3), int(8e4)),
                                         "n_flagged": rnd.randint(0, 3), "score": 0.0}])
        hot = rnd.random() < 0.25
        n_fl = rnd.randint(3, 14) if hot else rnd.randint(0, 2)
        contracts = []
        for _ in range(n_fl):
            right = rnd.choice("CCP") if rnd.random() < 0.6 else "P"
            contracts.append({"strike": round(px * rnd.uniform(0.9, 1.12)), "expiry": (today + timedelta(days=rnd.randint(4, 55))).isoformat(),
                              "right": right, "volume": rnd.randint(800, 15000), "premium": (rnd.randint(150, 4000) if hot else rnd.randint(40, 300)) * 1000,
                              "aggressor": round(rnd.uniform(-1, 1), 2)})
        flagged = sum(c["premium"] for c in contracts)
        net = sum(c["premium"] * c["aggressor"] * (1 if c["right"] == "C" else -1) for c in contracts)
        cv, pv = rnd.randint(int(5e3), int(3e5)), rnd.randint(int(4e3), int(2.5e5))
        store.upsert_options_daily([{"asof": today.isoformat(), "symbol": sym, "net_signed_premium": net, "flagged_premium": flagged,
                                     "call_volume": cv, "put_volume": pv, "n_flagged": n_fl,
                                     "score": max(-1, min(1, net / 2e6)) if n_fl >= 2 else 0.0}])
        store.put_flagged(today.isoformat(), sym, round(px, 2), sorted(contracts, key=lambda c: -c["premium"]))
        # reports + fundamentals (8 quarters)
        rev0 = rnd.uniform(2e9, 9e10)
        g = rnd.uniform(-0.04, 0.06)
        ends = _qends(today, 8, 30)
        for i, e in enumerate(ends):
            rev = rev0 * (1 + g) ** i * rnd.uniform(0.97, 1.03)
            ni = rev * rnd.uniform(0.05, 0.28)
            for m, v in (("revenue", rev), ("net_income", ni), ("eps", ni / rnd.uniform(4e8, 3e9))):
                fun.append({"symbol": sym, "metric": m, "period_end": e.isoformat(), "period_start": (e - timedelta(days=90)).isoformat(),
                            "value": v, "filed": (e + timedelta(days=35)).isoformat(), "form": "10-Q", "derived": int(e.month == 12)})
        lag = rnd.randint(0, 60)
        for kind, form, off in (("earnings", "8-K", 0), ("quarterly", "10-Q", 1)):
            rep.append({"accession": f"demo-r-{k}-{kind}", "symbol": sym, "form": form, "kind": kind,
                        "filing_date": (today - timedelta(days=lag - off if lag >= off else 0)).isoformat(),
                        "report_date": ends[-1].isoformat(), "items": "2.02,9.01" if kind == "earnings" else "", "url": "https://www.sec.gov/"})
    store.upsert_insider(ins)
    store.upsert("holders13", ["accession", "symbol", "form", "filing_date", "holder", "pct", "shares", "url"], h13)
    store.upsert_13f(inst)
    store.set_cusip_map(cmap)
    store.upsert("reports", ["accession", "symbol", "form", "kind", "filing_date", "report_date", "items", "url"], rep)
    store.upsert("fundamentals", ["symbol", "metric", "period_end", "period_start", "value", "filed", "form", "derived"], fun)
    for job, n in (("insiders", len(ins)), ("holders", len(h13)), ("funds_13f", len(inst)), ("options", len(secs)), ("reports", len(rep))):
        store.job_start(job)
        store.job_end(job, True, n, "demo data")
