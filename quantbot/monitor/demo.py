"""MADE-UP data for previewing the panel without network access. Every number here is random;
the payload is flagged ``demo = True`` and the panel shows a banner saying so."""
from __future__ import annotations

import json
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
    _demo_extras(store, cfg, rnd, today, secs)
    for job, n in (("prices", 180), ("insiders", len(ins)), ("holders", len(h13)), ("funds_13f", len(inst)), ("options", len(secs)), ("reports", len(rep))):
        store.job_start(job)
        store.job_end(job, True, n, "demo data")


def _demo_extras(store: MonitorStore, cfg: MonitorConfig, rnd: random.Random, today: date, secs: dict) -> None:
    """Made-up prices (3 years), full fundamentals (16 quarters), option IV history and confirmations."""
    from .prices import SECTOR_ETF

    days = []
    d = today - timedelta(days=1)
    while len(days) < 760:
        if d.weekday() < 5:
            days.append(d)
        d -= timedelta(days=1)
    days.reverse()
    px_rows = []
    market = [0.0]
    for _ in days[1:]:
        market.append(market[-1] + rnd.gauss(0.0004, 0.010))
    sector_drift = {k: rnd.gauss(0, 0.0003) for k in SECTOR_ETF}

    def walk(level, beta, drift, vol):
        out, x = [], 0.0
        for i in range(len(days)):
            if i:
                x += beta * (market[i] - market[i - 1]) + rnd.gauss(drift, vol)
            out.append(level * pow(2.718281828, x))
        return out

    def emit(sym, closes, base_vol=1e6):
        for day, c in zip(days, closes):
            px_rows.append({"symbol": sym, "date": day.isoformat(), "open": c * rnd.uniform(0.99, 1.01),
                            "high": c * rnd.uniform(1.0, 1.02), "low": c * rnd.uniform(0.98, 1.0), "close": c,
                            "volume": base_vol * rnd.uniform(0.6, 1.6)})

    emit("SPY", walk(450, 1.0, 0, 0.0005), 8e7)
    emit("QQQ", walk(520, 1.0, 0, 0.0005), 8e7)
    emit("TLT", walk(92, -0.25, 0, 0.006), 2e7)
    emit("LQD", walk(108, 0.05, 0, 0.003), 1e7)
    emit("HYG", walk(78, 0.35, 0, 0.002), 3e7)
    vix = [max(10.0, 18 + 6 * rnd.gauss(0, 1)) for _ in days]
    emit("^VIX", vix, 0)
    for sec, etf in SECTOR_ETF.items():
        emit(etf, walk(rnd.uniform(40, 200), 1.0, sector_drift[sec], 0.004), 1e7)
    for sym, sec in secs.items():
        emit(sym, walk(rnd.uniform(30, 600), rnd.uniform(0.7, 1.4), sector_drift[sec] + rnd.gauss(0, 0.0005), 0.013),
             rnd.uniform(2e6, 3e7))
    store.upsert("px_daily", ["symbol", "date", "open", "high", "low", "close", "volume"], px_rows)

    ends = _qends(today, 16, 30)
    fun = []
    for sym, sec in secs.items():
        rev0, g = rnd.uniform(2e9, 6e10), rnd.uniform(-0.02, 0.04)
        gm, om0, dom = rnd.uniform(0.3, 0.7), rnd.uniform(0.08, 0.35), rnd.uniform(-0.004, 0.004)
        sh0, dsh = rnd.uniform(4e8, 3e9), rnd.uniform(-0.008, 0.004)
        debt, cash = rnd.uniform(0, 4e10), rnd.uniform(1e9, 2e10)
        for i, e in enumerate(ends):
            rev = rev0 * (1 + g) ** i * rnd.uniform(0.97, 1.03)
            om = max(0.01, om0 + dom * i)
            oi = rev * om
            ni = oi * rnd.uniform(0.7, 0.85)
            sh = sh0 * (1 + dsh) ** i
            vals = {"revenue": rev, "gross_profit": rev * gm, "operating_income": oi, "net_income": ni, "eps": ni / sh,
                    "ocf": ni * rnd.uniform(0.9, 1.4), "capex": rev * rnd.uniform(0.03, 0.08), "da": rev * 0.04,
                    "buybacks": max(0.0, -dsh) * sh * 60, "diluted_shares": sh}
            for m, v in vals.items():
                fun.append({"symbol": sym, "metric": m, "period_end": e.isoformat(), "period_start": (e - timedelta(days=90)).isoformat(),
                            "value": v, "filed": (e + timedelta(days=35)).isoformat(), "form": "10-Q", "derived": int(e.month == 12)})
            for m, v in (("cash", cash), ("debt_lt", debt * 0.9), ("debt_st", debt * 0.1), ("shares_out", sh)):
                fun.append({"symbol": sym, "metric": m, "period_end": e.isoformat(), "period_start": None, "value": v,
                            "filed": (e + timedelta(days=35)).isoformat(), "form": "10-Q", "derived": 0})
    store.upsert("fundamentals", ["symbol", "metric", "period_end", "period_start", "value", "filed", "form", "derived"], fun)

    ivs, confs, cal = [], [], []
    for sym in secs:
        base = rnd.uniform(0.18, 0.45)
        for k in range(30):
            day = (today - timedelta(days=30 - k)).isoformat()
            ivs.append({"asof": day, "symbol": sym, "atm_iv": base * rnd.uniform(0.8, 1.25),
                        "implied_move": base * rnd.uniform(0.08, 0.14), "move_expiry": (today + timedelta(days=9)).isoformat()})
        if rnd.random() < 0.3:
            n = rnd.randint(2, 8)
            ok = rnd.randint(0, n)
            confs.append({"asof": (today - timedelta(days=1)).isoformat(), "symbol": sym, "checked_on": today.isoformat(),
                          "n": n, "n_confirmed": ok, "premium": n * 6e5, "premium_confirmed": ok * 6e5})
        cal.append({"symbol": sym, "next_date": (today + timedelta(days=rnd.randint(3, 80))).isoformat(), "updated": today.isoformat()})
    store.upsert("opt_iv", ["asof", "symbol", "atm_iv", "implied_move", "move_expiry"], ivs)
    store.upsert("opt_confirm", ["asof", "symbol", "checked_on", "n", "n_confirmed", "premium", "premium_confirmed"], confs)
    store.upsert("earnings_cal", ["symbol", "next_date", "updated"], cal)

    # light scan of the rest of the market: a handful of made-up listed companies outside the universe
    from .wide import ensure_schema
    ensure_schema(store)
    extra = [("DMOA", "Demo Alpha Corp (demo)", "Nasdaq"), ("DMOB", "Demo Beta Holdings (demo)", "NYSE"),
             ("DMOC", "Demo Gamma Therapeutics (demo)", "Nasdaq"), ("DMOD", "Demo Delta Energy (demo)", "NYSE")]
    idx = [{"ticker": s, "cik": 9000000 + i, "name": f"{s} (demo)", "exchange": "Nasdaq" if i % 2 else "NYSE"}
           for i, s in enumerate(secs)] + [{"ticker": t, "cik": 9900000 + i, "name": n, "exchange": x} for i, (t, n, x) in enumerate(extra)]
    store.upsert("wide_index", ["ticker", "cik", "name", "exchange"], idx)
    wpx, wins, whold, wrep = [], [], [], []
    for i, (t, _n, _x) in enumerate(extra):
        c = rnd.uniform(5, 80)
        wpx.append({"ticker": t, "close": c, "prev": c / (1 + rnd.uniform(-0.05, 0.05)), "date": today.isoformat()})
        for k in range(rnd.randint(1, 4)):
            code = "P" if rnd.random() < 0.5 else "S"
            sh = rnd.randint(2_000, 90_000)
            d = (today - timedelta(days=rnd.randint(1, 60))).isoformat()
            wins.append({"accession": f"demo-w{i}-{k}", "idx": 0, "ticker": t, "owner": rnd.choice(NAMES), "role": rnd.choice(["CEO", "CFO", "דירקטור"]),
                         "code": code, "txn_date": d, "filing_date": d, "shares": sh, "price": c, "value": sh * c, "plan": 0, "url": ""})
        whold.append({"accession": f"demo-h{i}", "ticker": t, "form": "13G", "filing_date": (today - timedelta(days=rnd.randint(5, 90))).isoformat(),
                      "holder": "Demo Capital LP", "pct": round(rnd.uniform(5, 12), 1), "shares": 1e6, "url": ""})
        wrep.append({"accession": f"demo-r{i}", "ticker": t, "form": "10-Q", "filing_date": (today - timedelta(days=rnd.randint(5, 60))).isoformat(), "url": ""})
    store.upsert("wide_px", ["ticker", "close", "prev", "date"], wpx)
    store.upsert("wide_ins", ["accession", "idx", "ticker", "owner", "role", "code", "txn_date", "filing_date", "shares", "price", "value", "plan", "url"], wins)
    store.upsert("wide_hold", ["accession", "ticker", "form", "filing_date", "holder", "pct", "shares", "url"], whold)
    store.upsert("wide_rep", ["accession", "ticker", "form", "filing_date", "url"], wrep)

    store.kv_set("ig_username", "lordinvesting.demo")   # demo profile link
    # news cards (made up; demo only)
    from .tgnews import ensure_schema as _ns
    _ns(store)
    store.upsert("tg_news", ["id", "ts", "headline", "summary", "tickers", "figures", "url", "link", "ai"], [
        {"id": 3, "ts": today.isoformat() + "T15:40:00", "headline": "ידיעת דוגמה: מניית שבבים מזנקת אחרי הדוחות (demo)",
         "summary": "החברה דיווחה על הכנסות מעל הציפיות ועדכנה כלפי מעלה את התחזית לרבעון הבא. המניה מגיבה בעלייה חדה במסחר המוקדם.",
         "tickers": '["NVDA"]', "figures": '[{"v": "+6.4%", "l": "המניה במסחר המוקדם", "d": "pos"}, {"v": "$39.3B", "l": "הכנסות ברבעון", "d": ""}]',
         "url": "https://t.me/interactiveil", "link": "", "ai": 1},
        {"id": 2, "ts": today.isoformat() + "T13:05:00", "headline": "ידיעת דוגמה: מדד המחירים לצרכן מעל הצפי (demo)",
         "summary": "האינפלציה השנתית עלתה מעט יותר מהצפוי, והתשואות על אגרות החוב עולות.", "tickers": "[]",
         "figures": '[{"v": "3.1%", "l": "אינפלציה שנתית", "d": ""}, {"v": "-0.8%", "l": "נאסד״ק בפתיחה", "d": "neg"}]',
         "url": "https://t.me/interactiveil", "link": "", "ai": 1},
        {"id": 4, "ts": today.isoformat() + "T08:00:00", "headline": "לוח הדוחות הכספיים לשבוע הקרוב (demo)",
         "summary": "החברות הגדולות שמפרסמות דוחות השבוע.", "tickers": "[]", "figures": "[]", "url": "https://t.me/interactiveil", "link": "", "ai": 1},
        {"id": 1, "ts": today.isoformat() + "T10:20:00", "headline": "ידיעת דוגמה בלי סיכום (demo)", "summary": "",
         "tickers": '["AAPL", "MSFT"]', "figures": '[{"v": "-2.3%", "l": "", "d": "neg"}]',
         "url": "https://t.me/interactiveil", "link": "", "ai": 0}])

    # the course (made-up lessons; demo only)
    from .course import ensure_schema as _cs
    _cs(store)
    store.upsert("course_lessons", ["uri", "n", "title", "dur", "ready", "locked", "embed"],
                 [{"uri": f"/videos/demo{i}", "n": i, "title": f"שיעור {i}", "dur": 900 + 97 * i, "ready": int(i < 18), "locked": 1, "embed": "about:blank"}
                  for i in range(1, 20)])

    # the owner's videos (made-up captions; the links are placeholders)
    from .videos import ensure_schema as _vs
    _vs(store)
    store.upsert("videos", ["id", "source", "caption", "permalink", "embed", "thumb", "ts"],
                 [{"id": f"ig:demo{i}", "source": "instagram", "caption": f"סרטון דוגמה {i + 1}: סקירת שוק (demo)",
                   "permalink": f"https://www.instagram.com/reel/DEMO{i}/", "embed": f"https://www.instagram.com/reel/DEMO{i}/embed/",
                   "thumb": "", "ts": (today - timedelta(hours=5 * i)).isoformat() + "T09:00:00"} for i in range(8)])

    # the economic calendar (a made-up week of US events with real release names; demo only)
    from .econ import job_econ
    mon = today + timedelta(days=(7 - today.weekday()) % 7 if today.weekday() >= 5 else -today.weekday())
    def ev(day, hhmm, title, imp, f="", p=""):
        d = mon + timedelta(days=day)
        return {"title": title, "country": "USD", "date": f"{d.isoformat()}T{hhmm}:00-05:00", "impact": imp, "forecast": f, "previous": p}
    week = [ev(0, "10:00", "ISM Manufacturing PMI", "High", "48.6", "48.2"), ev(0, "10:00", "Construction Spending m/m", "Low", "0.2%", "-0.1%"),
            ev(0, "13:00", "FOMC Member Waller Speaks", "Medium"),
            ev(1, "10:00", "JOLTS Job Openings", "High", "7.15M", "7.23M"), ev(1, "10:00", "Factory Orders m/m", "Low", "0.4%", "-0.2%"),
            ev(2, "08:15", "ADP Non-Farm Employment Change", "High", "45K", "42K"), ev(2, "10:00", "ISM Services PMI", "High", "52.1", "52.4"),
            ev(2, "10:30", "Crude Oil Inventories", "Low", "-1.2M", "2.4M"), ev(2, "14:00", "Beige Book", "Medium"),
            ev(3, "08:30", "Unemployment Claims", "Medium", "228K", "224K"), ev(3, "08:30", "Prelim Unit Labor Costs q/q", "Low", "1.6%", "1.0%"),
            ev(3, "10:30", "Natural Gas Storage", "Low", "-62B", "-45B"), ev(3, "13:00", "30-y Bond Auction", "Low", "", "4.72|2.3"),
            ev(4, "08:30", "Non-Farm Employment Change", "High", "58K", "64K"), ev(4, "08:30", "Unemployment Rate", "High", "4.5%", "4.5%"),
            ev(4, "08:30", "Average Hourly Earnings m/m", "High", "0.3%", "0.3%"), ev(4, "10:00", "Prelim UoM Consumer Sentiment", "Medium", "53.5", "52.9")]
    job_econ(store, fetch=lambda url: json.dumps(week), ai=lambda titles, key: {})

    # earnings: this week and next (made-up dates and summaries; demo only)
    from .earnings import ensure_schema as _es
    _es(store)
    syms = [c["symbol"] for c in store.companies()][:40]
    t_et = today
    mon_e = t_et + timedelta(days=(7 - t_et.weekday()) % 7 if t_et.weekday() >= 5 else -t_et.weekday())
    demo_sum = {"h": "הכנסות שיא ברבעון, החברה העלתה את התחזית לשנה (demo)", "rev": "$24.6B", "rev_yoy": "+12%",
                "eps": "$2.18", "eps_note": "מותאם", "guide": "הכנסות של $25.5B–$26.0B ברבעון הבא (demo)",
                "pts": ["צמיחה במגזר הענן (demo)", "שולי רווח גולמי של 46% (demo)", "רכישה חוזרת של מניות בהיקף $10B (demo)"], "tone": "pos",
                "rev_usd": 24.6e9, "eps_adj": 2.18, "g_period": "q", "g_rev_lo": 25.5e9, "g_rev_hi": 26.0e9}
    demo_est = {"rev": 24.1e9, "eps": 2.19, "rev_next": 25.4e9}
    rows = []
    for i, sym in enumerate(syms):
        d = mon_e + timedelta(days=(i % 5) + (7 if i >= 20 else 0))
        done = d < t_et or (d == t_et and i % 2 == 0)
        rows.append((sym, d.isoformat(), f"demo-{i}" if done else None, "https://www.sec.gov/" if done else None,
                     d.isoformat() if done else None, json.dumps(demo_sum, ensure_ascii=False) if done and i % 3 else None,
                     d.isoformat() + "T21:00:00Z" if done else None, json.dumps(demo_est), None))
    store.db.executemany("INSERT OR REPLACE INTO earn_events VALUES (?,?,?,?,?,?,?,?,?)", rows)
    store.db.commit()

    # indices, futures, forex, commodities and crypto (made-up values; demo only)
    d0 = today.isoformat()
    demo_px = {"^DJI": 49500, "^GSPC": 7200, "^IXIC": 24800, "^NDX": 27300, "^RUT": 2650, "^VIX": 17.4,
               "YM=F": 49550, "ES=F": 7215, "NQ=F": 27370, "RTY=F": 2651, "VX=F": 18.1, "EMD=F": 3592,
               "ILS=X": 3.2145, "EURILS=X": 3.7680, "EURUSD=X": 1.1722, "GBPUSD=X": 1.3418, "JPY=X": 154.32, "DX-Y.NYB": 98.45,
               "GC=F": 4385.2, "SI=F": 61.84, "CL=F": 63.12, "BZ=F": 66.85, "NG=F": 3.912, "HG=F": 5.384,
               "BTC-USD": 104250, "ETH-USD": 3825.4, "SOL-USD": 188.6, "XRP-USD": 2.3815, "BNB-USD": 902.3, "DOGE-USD": 0.2214}
    ind = {s: [v, v / (1 + rnd.uniform(-0.025, 0.025)), d0] for s, v in demo_px.items()}
    store.kv_set("indices", ind)
    spark = {}
    for s in ("^GSPC", "^NDX", "^DJI", "^RUT", "^VIX", "ILS=X", "GC=F", "CL=F", "BTC-USD", "ES=F", "NQ=F", "YM=F", "RTY=F"):
        v, prev, _ = ind[s]
        walk = [prev]
        for _ in range(39):
            walk.append(walk[-1] * (1 + rnd.gauss(0, 0.0016)))
        drift = (v - walk[-1]) / 39                  # the line ends at the last value
        spark[s] = [float(f"{w + drift * i:.5g}") for i, w in enumerate(walk)]
    store.kv_set("spark", spark)
    store.kv_set("pcr", {(date.today() - timedelta(days=i)).isoformat(): round(rnd.uniform(0.9, 1.6), 3) for i in range(1, 8)})


def build_demo_ai(store: MonitorStore, cfg: MonitorConfig, today: date | None = None, seed: int = 11) -> None:
    """"ה-AI קונה" on MADE-UP data: the model portfolio replayed over the demo's last ~3 months, a stock in
    focus and analysts' rating changes."""
    import pandas as pd

    from . import ideas
    from .payload import build_parts
    rnd = random.Random(seed + 7)
    today = today or date.today()
    core = build_parts(store, cfg, today=today, demo=True, with_track=False)["core"]
    closes = store.closes(since=(today - timedelta(days=140)).isoformat())
    days = sorted({d.date() for c in closes.values() for d in c.index})[-65:]
    st = None
    noise = {s: rnd.gauss(0, 0.12) for s in core["scores"]}
    for d in days:
        ts = pd.Timestamp(d)
        tech = {s: {"close": float(c["close"].loc[:ts].iloc[-1])} for s, c in closes.items() if len(c["close"].loc[:ts])}
        sc = {s: {**v, "total": (v["total"] + noise[s] + rnd.gauss(0, 0.05)) if v.get("total") is not None else None}
              for s, v in core["scores"].items()}
        spy = (tech.get("SPY") or {}).get("close")
        st, _ = ideas.rebalance_pf(st, sc, tech, spy, d)
        st["start"] = days[0].isoformat()
    buy_why = ["שני דירקטורים קנו מניות בשוק הפתוח בכ-1.2 מיליון דולר, והמניה נסחרת מעל הממוצע של 200 יום.",
               "בשוק האופציות נרשמו קניות חריגות של Calls, ושתי קרנות גדולות הגדילו את ההחזקה ברבעון האחרון.",
               "המנכ\"ל קנה מניות לראשונה מזה שנה, והדוח האחרון הראה צמיחה בהכנסות וברווח התפעולי.",
               "המניה חזקה מהסקטור שלה ב-3 החודשים האחרונים, ובעלי עניין קונים ולא מוכרים.",
               "קרנות 13F נכנסו לפוזיציה חדשה, והמגמה הטכנית עולה עם נפח מסחר גבוה מהממוצע.",
               "ציון בעלי העניין הוא מהגבוהים ברשימה: שלושה קונים שונים בחודש האחרון."]
    sell_why = ["הציון המשולב ירד אחרי שבעלי עניין מכרו מניות והמגמה נחלשה.",
                "המניה יצאה מ-20 המובילות: הקרנות הקטינו החזקות והאופציות התהפכו ל-Puts.",
                "המגמה הטכנית נשברה מתחת לממוצע של 50 יום, והכסף החכם כבר לא תומך.",
                "הדוח האחרון היה חלש מהקודם, והציון ירד מתחת לסף ההחזקה."]
    for t in st["trades"]:
        if not t["why"].startswith("עצירת"):
            t["why"] = rnd.choice(buy_why if t["side"] == "buy" else sell_why) + " (נתוני דוגמה)"
    for s, h in st["hold"].items():
        h["why"] = next((t["why"] for t in st["trades"] if t["s"] == s and t["side"] == "buy"), h["why"])
    store.kv_set("ai_pf", st)
    held = set(st["hold"])
    opts = {o["symbol"]: o for o in core.get("options") or []}
    fs = ideas.pick_focus(core["scores"], core["tech"], core.get("insider_summary") or {}, opts, held)
    if fs:
        store.kv_set("ai_focus", {"d": today.isoformat(), "s": fs, "sc": core["scores"][fs]["total"],
                                  "tags": ideas.tags_of(core["scores"][fs], "buy"),
                                  "text": f"שלושה בעלי עניין ב-{fs} קנו מניות בשוק הפתוח בשבועיים האחרונים, ובשוק האופציות נרשמו "
                                          "הימורים חריגים על עלייה. המניה במגמה עולה ונמצאת כ-4% מתחת לשיא השנתי. (נתוני דוגמה)"})
    ideas.ensure_schema(store)
    firms = ["Morgan Stanley", "Goldman Sachs", "JPMorgan", "Citi", "Bank of America", "UBS", "Barclays", "Jefferies",
             "Wells Fargo", "Piper Sandler", "Raymond James", "Evercore ISI"]
    moves = {"up": [("Hold", "Buy"), ("Neutral", "Outperform"), ("Equal-Weight", "Overweight"), ("Sell", "Neutral")],
             "down": [("Buy", "Hold"), ("Outperform", "Neutral"), ("Overweight", "Equal-Weight"), ("Neutral", "Underperform")],
             "init": [("", "Buy"), ("", "Overweight"), ("", "Neutral"), ("", "Outperform")]}
    syms = [s for s in core["tech"] if s in core["companies"]]
    for a, n in (("up", 14), ("down", 9), ("init", 7)):
        for s in rnd.sample(syms, n):
            fr, to = rnd.choice(moves[a])
            px = core["tech"][s]["close"]
            tgt = round(px * (1 + (rnd.uniform(0.08, 0.35) if a != "down" else rnd.uniform(-0.12, 0.08))))
            store.db.execute("INSERT OR REPLACE INTO analyst_actions VALUES (?,?,?,?,?,?,?,?)",
                             (s, (today - timedelta(days=rnd.randint(0, 9))).isoformat(), rnd.choice(firms), a, fr, to, tgt, None))
    store.db.commit()
