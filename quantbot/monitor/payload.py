"""Build the panel data from the database (pure reads), split into parts so the phone downloads little:

  core           market regime, scores, technicals, fundamentals summary, options, alerts, track record
  insiders       Form 4 transactions (enriched)
  inst           13D/13G filings + 13F changes
  reports        filings feed + quarterly series
  px/<SYMBOL>    one year of daily closes, five years of weekly closes and the 52-week range (free: the stock page chart)

``build_payload`` merges everything into one dict (single-file export, tests)."""
from __future__ import annotations

import logging
import json
from pathlib import Path
import math
from collections import defaultdict
from datetime import date, timedelta

import pandas as pd
from ..smartmoney import role_of
log = logging.getLogger(__name__)
from .econ import econ_block
from .earnings import earn_block
from .config import MonitorConfig
from .db import MonitorStore, now_utc
from .fundamentals import fund_score, metrics, sector_medians, valuation
from .options_extra import iv_rank
from .parsing import fund_changes, yoy
from .prices import SECTOR_ETF, market_regime, tech_score, technicals
from .scoring import composite, enrich_insiders, insider_scores, institutional_score, options_component
from .trackrecord import evaluate
from .universe import SECTOR_NAMES_HE

log = logging.getLogger(__name__)

ROLE_HE = {"ceo": "מנכ\"ל", "cfo": "סמנכ\"ל כספים", "officer": "נושא משרה", "director": "דירקטור",
           "ten_pct": "בעל 10%+", "other": "אחר"}
CODE_HE = {"P": "קנייה בשוק", "S": "מכירה בשוק", "A": "הענקה", "M": "מימוש אופציות", "F": "מס/ניכוי",
           "G": "מתנה", "D": "החזרה לחברה", "C": "המרה", "X": "מימוש"}
PARTS = ("insiders", "inst", "reports")


def _usd(v: float) -> str:
    v = abs(v or 0.0)
    for div, suf in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if v >= div:
            return f"${v / div:.1f}{suf}"
    return f"${v:.0f}"


def _clean(o):
    """JSON-safe: NaN/inf -> None, recursively."""
    if isinstance(o, float):
        return o if math.isfinite(o) else None
    if isinstance(o, dict):
        return {k: _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    return o


def build_parts(store: MonitorStore, cfg: MonitorConfig, today: date | None = None, demo: bool = False,
                with_track: bool = True) -> dict[str, dict]:
    today = today or date.today()
    comps = {c["symbol"]: c for c in store.companies()}
    syms = list(comps)
    sector_of = {s: c["sector"] for s, c in comps.items()}
    sectors = [{"key": k, "name": SECTOR_NAMES_HE.get(k, k), "symbols": [s for s in v if s in comps]}
               for k, v in cfg.universe.items()]

    # ---- prices + technicals + market regime
    closes = store.closes(since=(today - timedelta(days=6 * 365)).isoformat())
    mkt = closes.get("SPY")
    tech = {}
    for s in syms:
        if s in closes:
            etf = closes.get(SECTOR_ETF.get(sector_of[s], ""))
            tech[s] = technicals(closes[s], etf["close"] if etf is not None else None,
                                 mkt["close"] if mkt is not None else None)
    sector_tech = {k: technicals(closes[e], None, mkt["close"] if mkt is not None else None)
                   for k, e in SECTOR_ETF.items() if e in closes}
    market = market_regime({k: v["close"] for k, v in closes.items() if k in ("SPY", "^VIX", "QQQ")}, tech, sector_tech) if closes else {}
    for row in market.get("sectors", []):
        row["name"] = SECTOR_NAMES_HE.get(row["sector"], row["sector"])
    quotes = live_quotes(store, closes)

    # ---- insiders (collected window feeds "first in 12 months"; the panel shows insider_days)
    since_all = (today - timedelta(days=max(cfg.insider_days, cfg.insider_collect_days))).isoformat()
    since = (today - timedelta(days=cfg.insider_days)).isoformat()
    all_rows = enrich_insiders(store.insider_rows(syms, since_all, today.isoformat()), closes)
    ins_scores = insider_scores(all_rows, today)
    insiders = []
    summ: dict[str, dict] = defaultdict(lambda: {"buy": 0.0, "sell": 0.0, "buyers": set(), "sellers": set(), "last": ""})
    for r in all_rows:
        if r["filing_date"] < since:
            continue
        role = role_of(r)
        if r["code"] in ("P", "S"):
            s = summ[r["symbol"]]
            who = r["owner_cik"] or r["owner_name"]
            key = "buy" if r["code"] == "P" else "sell"
            s[key] += r["value"] or 0.0
            s["buyers" if key == "buy" else "sellers"].add(who)
            s["last"] = max(s["last"], r["filing_date"])
        insiders.append({"symbol": r["symbol"], "owner": r["owner_name"], "role": role, "role_he": ROLE_HE[role],
                         "title": r["officer_title"], "code": r["code"], "code_he": CODE_HE.get(r["code"], r["code"]),
                         "txn_date": r["txn_date"], "filing_date": r["filing_date"], "shares": r["shares"],
                         "price": r["price"], "value": r["value"], "owned_after": r["owned_after"],
                         "plan": bool(r["is_10b5_1"]), "stake_pct": r.get("stake_pct"),
                         "first_in_12m": r.get("first_in_12m"), "ret_3m_before": r.get("ret_3m_before"),
                         "url": _index_url(comps.get(r["symbol"]), r["accession"])})
    insiders.sort(key=lambda x: (x["filing_date"], x["value"] or 0), reverse=True)
    insider_summary = {s: {"buy": v["buy"], "sell": v["sell"], "net": v["buy"] - v["sell"], "n_buyers": len(v["buyers"]),
                           "n_sellers": len(v["sellers"]), "last": v["last"]} for s, v in summ.items()}

    # ---- institutions
    holders = store.rows("SELECT * FROM holders13 WHERE filing_date>=? ORDER BY filing_date DESC",
                         ((today - timedelta(days=cfg.holders_days)).isoformat(),))
    from .funds import for_phone, tracked
    followed = tracked(store, cfg)
    old = (today - timedelta(days=330)).isoformat()             # a fund that stopped filing leaves the picture
    irows = [r for r in store.inst_rows(today.isoformat(), list(followed)) if r["period"] >= old]
    funds = [f for f in fund_changes(irows, store.cusip_map(), close_at(closes) if cfg.max_funds else None) if f["symbol"] in comps]
    for f in funds:
        f["fund"] = followed.get(f["fund_cik"], f["fund"])
    funds.sort(key=lambda f: (f["filing_date"], abs((f["value"] or 0) - (f["prev_value"] or 0))), reverse=True)

    funds_by = defaultdict(list)
    for f in funds:
        funds_by[f["symbol"]].append(f)

    # ---- options
    cal = {r["symbol"]: r["next_date"] for r in store.rows("SELECT * FROM earnings_cal")}
    options = option_rows(store, cfg, tech, cal)
    opt_by = {o["symbol"]: o for o in options}

    # ---- reports + fundamentals
    reports = store.rows("SELECT * FROM reports WHERE filing_date>=? ORDER BY filing_date DESC",
                         ((today - timedelta(days=cfg.reports_days)).isoformat(),))
    ser: dict[str, dict[str, dict]] = defaultdict(lambda: defaultdict(dict))
    for r in store.rows("SELECT * FROM fundamentals ORDER BY period_end"):
        ser[r["symbol"]][r["metric"]][r["period_end"]] = {"start": r["period_start"], "end": r["period_end"],
                                                          "value": r["value"], "derived": bool(r["derived"]), "filed": r["filed"]}
    fundamentals, quarters = {}, {}
    for sym, m in ser.items():
        rev = m.get("revenue", {})
        last = max(rev) if rev else max((max(v) for v in m.values() if v), default=None)
        if not last:
            continue
        row = {"period_end": last}
        for metric in ("revenue", "net_income", "eps"):
            s = m.get(metric, {})
            row[metric] = s.get(last, {}).get("value")
            row[metric + "_yoy"] = yoy(s, last)
            row[metric + "_derived"] = s.get(last, {}).get("derived", False)
        met = metrics(m, sector_of.get(sym, ""))
        c = closes.get(sym)

        def price_at(d, c=c):
            if c is None:
                return None
            s = c["close"].loc[:pd.Timestamp(d)]
            return float(s.iloc[-1]) if len(s) else None
        px_now = (tech.get(sym) or {}).get("close")
        val = valuation(m, met, price_at, px_now, sector_of.get(sym, ""))
        row.update(met)
        row.update(val)
        row["score"] = fund_score(met, val)
        fundamentals[sym] = row
        quarters[sym] = {k: [[e, v["value"]] for e, v in sorted(m.get(k, {}).items())][-8:]
                         for k in ("revenue", "net_income", "operating_income", "ocf")}
    keys = ["op_margin", "gross_margin", "pe", "fcf_yield", "ev_ebitda", "nd_ebitda", "revenue_growth_ttm"]
    sec_med = {sec: sector_medians({s: fundamentals[s] for s in fundamentals if sector_of.get(s) == sec}, keys)
               for sec in cfg.universe}
    last_report = {}
    for r in reports:
        last_report.setdefault(r["symbol"], r)

    # ---- composite score
    scores = {}
    for s in syms:
        parts = {"insider": ins_scores.get(s), "technical": tech_score(tech[s]) if tech.get(s) else None,
                 "fundamental": (fundamentals.get(s) or {}).get("score"),
                 "options": options_component(opt_by.get(s), (opt_by.get(s) or {}).get("confirmed")),
                 "institutional": institutional_score(funds_by.get(s, []), s)}
        scores[s] = {"total": composite(parts), **parts}

    from .server import ui_version
    core = {"generated_at": now_utc(), "today": today.isoformat(), "demo": demo, "ui_version": ui_version(),
            "sectors": sectors, "companies": comps, "jobs": store.jobs(), "market": market,
            "tech": {s: {k: v for k, v in t.items() if k not in ("sma50", "sma200")} for s, t in tech.items()},
            "quotes": quotes,
            "scores": scores, "fundamentals": fundamentals, "sector_medians": sec_med,
            "insider_summary": insider_summary, "options": options, "last_report": last_report,
            "earnings_cal": cal, "fund_names": cfg.funds, "indices": indices_block(store), "econ": econ_block(store), "earn": earn_block(store),
            "optflow": optflow_block(options, comps),
            "settings": {"insider_days": cfg.insider_days, "holders_days": cfg.holders_days,
                         "options_provider": cfg.options.provider}}
    from .feargreed import fear_greed                  # our fear & greed gauge (free, on the home screen)
    try:
        core["fg"] = fear_greed(store, core["optflow"], list(comps))
        if core["fg"]:
            log.info("fear & greed %s (%s): %s", core["fg"]["score"], core["fg"]["asof"],
                     ", ".join(f'{p["k"]} {p["score"]:.0f}' for p in core["fg"]["parts"]))
        from .feargreed import fear_greed_trial, label as fg_label, refresh_fred, trial_extras
        import os
        if os.environ.get("FRED_API_KEY"):
            try:
                refresh_fred(store, os.environ["FRED_API_KEY"])
            except Exception as exc:  # noqa: BLE001
                log.info("fred: %s", type(exc).__name__)          # never the key, which sits in the URL
        ex = trial_extras(store)
        if ex:
            log.info("fear & greed trial extras: %s", ", ".join(f"{k} {v}" + (f" {fg_label(v)}" if k != "spread" else "") for k, v in ex.items()))
        t = fear_greed_trial(store, list(comps))              # trial scoring, logged only (compared with CNN)
        if t:
            log.info("fear & greed trial %s %s: %s", t["score"], t["label"],
                     ", ".join(f"{k} {v:.0f} {fg_label(v)}" for k, v in t["parts"].items()))
    except Exception as exc:  # noqa: BLE001
        log.warning("fear & greed: %s", exc)
        core["fg"] = {}
    from .ideas import ai_block                          # "ה-AI קונה": model portfolio, screens, focus, analysts
    try:
        core["ai"], core["ai_lite"] = ai_block(core, store)
    except Exception as exc:  # noqa: BLE001  (never lose the panel over this section)
        log.warning("ai block: %s", exc)
        core["ai"], core["ai_lite"] = {}, {}
    full = {**core, "insiders": insiders, "holders": holders, "funds": funds, "reports": reports}
    core["alerts"] = build_alerts(full, cfg, today)
    core["track"] = evaluate(store, closes) if with_track else None
    core["social"] = core_social(store)          # the owner's Instagram / TikTok profiles
    parts = {"core": core, "insiders": {"insiders": insiders[:3000]},
             "inst": {"holders": holders, **for_phone(funds, set(store.kv_get("funds_stars") or cfg.funds))},
             "reports": {"reports": reports, "quarters": quarters}}
    for s in syms:
        c = closes.get(s)
        if c is None or not len(c):
            continue
        cc = c["close"]
        tail = c.iloc[-260:]
        s50 = cc.rolling(50).mean().iloc[-260:]
        s200 = cc.rolling(200).mean().iloc[-260:]
        parts[f"px/{s}"] = {"d": [str(i.date()) for i in tail.index], "c": [round(float(x), 2) for x in tail["close"]],
                            "s50": [None if pd.isna(x) else round(float(x), 2) for x in s50],
                            "s200": [None if pd.isna(x) else round(float(x), 2) for x in s200], "k": candles(c), **long_range(c)}
    from .wide import build_wide_parts
    parts.update(build_wide_parts(store))       # search index of every listed stock + light data by letter
    # last price and day change of every listed stock, free (a free account's portfolio shows price and % only)
    parts["wpx"] = {sym: v[:2] for k, w in parts.items() if k.startswith("wide/") for sym, v in (w.get("px") or {}).items()}
    from .videos import build_video_part
    if (vp := build_video_part(store)):
        parts["videos"] = vp                     # the owner's Instagram videos
    from .course import build_course_part
    parts["analyses"] = load_analyses()          # the owner's analyses (added from the in-app editor)
    from .news import build_news_part
    from .events import events_part
    try:
        parts["events"] = events_part(store)      # the companies' own 8-K filings, on the stock page
    except Exception as exc:  # noqa: BLE001  (never lose the panel over this section)
        log.warning("events: %s", exc)
    parts["news"] = build_news_part(store)       # the desks' articles
    parts["course"] = build_course_part(store)   # the digital course: titles and lengths only, no video IDs
    return {k: _clean(v) for k, v in parts.items()}


def option_rows(store: MonitorStore, cfg: MonitorConfig, tech: dict, cal: dict) -> list[dict]:
    """Each stock's newest day of options flow, with its average, implied volatility and next-day confirmation."""
    ivs = defaultdict(list)
    for r in store.rows("SELECT * FROM opt_iv ORDER BY asof"):
        ivs[r["symbol"]].append(r)
    conf = {}
    for r in store.rows("SELECT * FROM opt_confirm ORDER BY asof"):
        conf[r["symbol"]] = r
    options = []
    for r in store.rows("SELECT o.*, f.contracts, f.price, f.ts FROM opt_daily o LEFT JOIN opt_flagged f "
                        "ON f.asof=o.asof AND f.symbol=o.symbol WHERE o.asof=(SELECT MAX(asof) FROM opt_daily x WHERE x.symbol=o.symbol)"):
        hist = store.options_history(r["symbol"], r["asof"], cfg.options.history_days)
        avg_flag = sum(h["flagged_premium"] for h in hist) / len(hist) if hist else None
        cv, pv = r["call_volume"] or 0.0, r["put_volume"] or 0.0
        iv_rows = ivs.get(r["symbol"], [])
        cur = iv_rows[-1] if iv_rows else {}
        rv = (tech.get(r["symbol"]) or {}).get("rv20")
        c = conf.get(r["symbol"])
        options.append({"symbol": r["symbol"], "asof": r["asof"], "ts": r["ts"], "price": r["price"], "score": r["score"],
                        "net_premium": r["net_signed_premium"], "flagged_premium": r["flagged_premium"],
                        "n_flagged": r["n_flagged"], "call_volume": cv, "put_volume": pv,
                        "pc_ratio": (pv / cv) if cv else None,
                        "vs_avg": (r["flagged_premium"] / avg_flag) if avg_flag else None,
                        "atm_iv": cur.get("atm_iv"), "iv_rank": iv_rank([x["atm_iv"] for x in iv_rows[:-1]], cur.get("atm_iv")),
                        "iv_rv": (cur["atm_iv"] / rv) if cur.get("atm_iv") and rv else None,
                        "implied_move": cur.get("implied_move"), "move_expiry": cur.get("move_expiry"),
                        "confirmed": ({"asof": c["asof"], "n": c["n"], "n_confirmed": c["n_confirmed"],
                                       "premium_confirmed": c["premium_confirmed"]} if c else None),
                        "next_earnings": cal.get(r["symbol"]),
                        "contracts": json.loads(r["contracts"] or "[]")})
    options.sort(key=lambda o: -(o["flagged_premium"] or 0))
    return options


def close_at(closes: dict):
    """(symbol, "YYYY-MM-DD") -> the last close on or before that day (None when it is unknown)."""
    def f(sym: str, day: str):
        c = closes.get(sym)
        c = c["close"][c.index <= pd.Timestamp(day)].dropna() if c is not None else None
        return float(c.iloc[-1]) if c is not None and len(c) else None
    return f


def candles(c: pd.DataFrame, n: int = 130) -> dict:
    """Open, high, low and volume (thousands) of the last ``n`` days, for the candle chart in the community's setups.
    They line up with the end of the "d" and "c" lists. A missing value becomes the close, so a bar is never broken."""
    t = c.iloc[-n:]
    o, h, l = (t[k].fillna(t["close"]) for k in ("open", "high", "low"))
    h, l = pd.concat([o, h, t["close"]], axis=1).max(axis=1), pd.concat([o, l, t["close"]], axis=1).min(axis=1)
    return {**{k: [round(float(x), 2) for x in v] for k, v in (("o", o), ("h", h), ("l", l))}, "v": [round(float(x) / 1000) for x in t["volume"].fillna(0)]}


def long_range(c: pd.DataFrame) -> dict:
    """Weekly closes over up to five years (the 5Y chart) and the 52-week high and low (distance from the high)."""
    wk = c["close"].resample("W-FRI").last().dropna().iloc[-261:]
    yr = c.iloc[-252:]
    hi = yr["high"] if "high" in yr and yr["high"].notna().any() else yr["close"]
    lo = yr["low"] if "low" in yr and yr["low"].notna().any() else yr["close"]
    return {"w": {"d": [str(i.date()) for i in wk.index], "c": [round(float(x), 2) for x in wk]},
            "h52": round(float(max(hi.max(), yr["close"].max())), 2), "l52": round(float(min(lo.min(), yr["close"].min())), 2)}


def optflow_block(options: list, companies: dict) -> dict:
    """Bulls vs bears in the unusual options flow: premium of flagged calls vs flagged puts, for all and per sector.
    Totals only (no symbols), so it can be shown free."""
    out = {}
    for o in options or []:
        sec = (companies.get(o.get("symbol")) or {}).get("sector") or "other"
        bull = sum(c.get("premium") or 0 for c in o.get("contracts") or [] if c.get("right") == "C")
        bear = sum(c.get("premium") or 0 for c in o.get("contracts") or [] if c.get("right") == "P")
        for k in ("all", sec):
            d = out.setdefault(k, {"bull": 0.0, "bear": 0.0, "n": 0, "asof": None})
            d["bull"] += bull; d["bear"] += bear; d["n"] += 1
            d["asof"] = max(filter(None, [d["asof"], o.get("asof")]), default=None)
    return out


def indices_block(store: MonitorStore) -> dict:
    """{"idx": [...], "fut": [...]}: name, code, value, change and date of each index and future we have."""
    from .collectors import COMMODITIES, CRYPTO, FOREX, FUTURES, INDICES
    got = store.kv_get("indices", {}) or {}
    spark = store.kv_get("spark", {}) or {}

    def rows(lst):
        out = []
        for sym, name, code in lst:
            v = got.get(sym)
            if not v or v[0] is None:
                continue
            close, prev, day = v
            r = {"s": sym, "n": name, "c": code, "v": close, "d": day,
                 "ch": None if prev in (None, 0) else close - prev, "pc": None if prev in (None, 0) else close / prev - 1}
            if spark.get(sym):
                r["sp"] = spark[sym]
            out.append(r)
        return out
    return {"idx": rows(INDICES), "fut": rows(FUTURES), "fx": rows(FOREX), "cmd": rows(COMMODITIES), "cry": rows(CRYPTO)}


def live_quotes(store: MonitorStore, closes: dict) -> dict[str, dict]:
    """{symbol: {p, c, ts}} from the latest US session's intraday quotes; c = change vs the previous close.
    A round that ran on a holiday (1.1.2027) saved the last session's prices under a day nobody traded: the closes say it better."""
    from .community import trading_day
    rows = [r for r in store.rows("SELECT * FROM quotes WHERE session=(SELECT MAX(session) FROM quotes)")
            if trading_day(date.fromisoformat(r["session"]))]
    out = {}
    for r in rows:
        c = closes.get(r["symbol"])
        if c is None or not len(c):
            continue
        prev = c["close"].loc[:pd.Timestamp(r["session"]) - pd.Timedelta(days=1)]
        if not len(prev) or not r["price"]:
            continue
        p0 = float(prev.iloc[-1])
        out[r["symbol"]] = {"p": r["price"], "c": r["price"] / p0 - 1.0, "ts": r["ts"], "session": r["session"]}
    return out


TIKTOK = "lord_investing"
ANALYSES_DIR = Path(__file__).resolve().parents[2] / "content" / "analyses"


def load_analyses() -> dict:
    """Analyses kept next to the code (content/analyses), for a site without members. In members mode they are private: analyses.py."""
    try:
        js = json.loads((ANALYSES_DIR / "index.json").read_text(encoding="utf-8"))
        items = [a for a in js.get("analyses", []) if isinstance(a, dict) and a.get("id")]
    except (OSError, ValueError):
        items = []
    return {"analyses": sorted(items, key=lambda a: a.get("ts", ""), reverse=True)}          # the owner's TikTok username (without @); empty hides the TikTok link


def core_social(store: MonitorStore) -> dict:
    """The owner's social profiles, shown above the videos."""
    ig = store.kv_get("ig_username") or ""
    return {"instagram": ig, "tiktok": TIKTOK}


def build_payload(store: MonitorStore, cfg: MonitorConfig, today: date | None = None, demo: bool = False) -> dict:
    parts = build_parts(store, cfg, today, demo)
    out = dict(parts["core"])
    for name in PARTS:
        out.update(parts[name])
    out["px"] = {k[3:]: v for k, v in parts.items() if k.startswith("px/")}
    out["search"] = parts.get("search")
    out["videos"] = parts.get("videos")
    out["course"] = parts.get("course")
    out["analyses"] = (parts.get("analyses") or {}).get("analyses") or []
    out["news"] = (parts.get("news") or {}).get("news") or []
    out["events"] = (parts.get("events") or {}).get("events") or {}
    out["wpx"] = parts.get("wpx") or {}
    from .publish import taste
    out["heads"] = taste(out["news"])
    out["wide"] = {k[5:]: v for k, v in parts.items() if k.startswith("wide/")}
    return out


def _index_url(c: dict | None, acc: str) -> str:
    if not c or not c.get("cik"):
        return ""
    return f"https://www.sec.gov/Archives/edgar/data/{int(c['cik'])}/{acc.replace('-', '')}/{acc}-index.htm"


def build_alerts(p: dict, cfg: MonitorConfig, today: date, limit: int = 600) -> list[dict]:
    a = cfg.alerts
    comps = p["companies"]
    out: list[dict] = []

    def add(d: str, sym: str, typ: str, sev: str, text: str, url: str = ""):
        out.append({"date": d, "symbol": sym, "sector": (comps.get(sym) or {}).get("sector", ""), "type": typ,
                    "severity": sev, "text": text, "url": url})

    # insiders: context makes the difference between a routine buy and a meaningful one
    buys_by_sym: dict[str, list[dict]] = defaultdict(list)
    for r in p["insiders"]:
        if r["code"] == "P":
            buys_by_sym[r["symbol"]].append(r)
        if r["code"] == "P" and (r["value"] or 0) >= a.insider_buy_usd:
            ctx = []
            if r.get("stake_pct") is None:
                ctx.append("פוזיציה חדשה")
            elif r["stake_pct"] >= 0.1:
                ctx.append(f"הגדיל החזקה ב-{r['stake_pct'] * 100:.0f}%")
            if r.get("first_in_12m"):
                ctx.append("קנייה ראשונה ב-12 חודשים")
            if r.get("ret_3m_before") is not None and r["ret_3m_before"] <= -0.15:
                ctx.append(f"אחרי ירידה של {abs(r['ret_3m_before']) * 100:.0f}% ב-3 חודשים")
            strong = (r["role"] in ("ceo", "cfo") or (r["value"] or 0) >= 1_000_000
                      or (r.get("first_in_12m") and (r.get("stake_pct") is None or r["stake_pct"] >= 0.2)))
            add(r["filing_date"], r["symbol"], "insider_buy", "high" if strong else "medium",
                f"{r['role_he']} {r['owner']} קנה בשוק {_usd(r['value'])} (${r['price']:.2f})"
                + (" · " + " · ".join(ctx) if ctx else ""), r["url"])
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
    # 13F: ONE alert per company and quarter (was one per fund: mostly noise)
    agg: dict[tuple[str, str], dict] = defaultdict(lambda: {"up": [], "down": [], "date": ""})
    for f in p["funds"]:
        big = max(f["value"] or 0, f["prev_value"] or 0) >= a.fund_min_value_usd
        if not big or f["kind"] in ("hold", "first_report"):
            continue
        if f["kind"] in ("add", "trim") and abs(f["change_pct"] or 0) < a.fund_change_pct:
            continue
        g = agg[(f["symbol"], f["period"])]
        (g["up"] if f["kind"] in ("new", "add") else g["down"]).append(f["fund"])
        g["date"] = max(g["date"], f["filing_date"])
    n_funds = len({f["fund_cik"] for f in p["funds"]})
    for (sym, period), g in agg.items():
        net, moved = len(g["up"]) - len(g["down"]), len(g["up"]) + len(g["down"])
        if abs(net) < max(2, 0.05 * n_funds):               # the bar rises with the number of funds followed
            continue
        sev = ("high" if abs(net) >= max(6, 0.10 * n_funds) and abs(net) >= 0.5 * moved
               else "medium" if abs(net) >= max(4, 0.08 * n_funds) else "low")
        side = "צבירה" if net > 0 else "מימוש"
        add(g["date"], sym, "funds_flow", sev,
            f"דיווח קרנות {period}: {side} – {len(g['up'])} קרנות הגדילו/פתחו, {len(g['down'])} הקטינו/יצאו "
            f"({', '.join((g['up'] if net > 0 else g['down'])[:3])})")
        out[-1]["period"] = period
    # options
    for o in p["options"]:
        if (o["flagged_premium"] or 0) >= a.options_premium_usd:
            side = "שורית (Calls)" if (o["net_premium"] or 0) > 0 else "דובית (Puts)"
            mult = f", פי {o['vs_avg']:.1f} מהממוצע" if o.get("vs_avg") else ""
            ern = ""
            if o.get("next_earnings") and o["next_earnings"] >= today.isoformat() and (o.get("move_expiry") or "") >= o["next_earnings"]:
                ern = f" · דוחות ב-{o['next_earnings']}"
            strong = (o.get("vs_avg") or 0) >= 3 and (o["flagged_premium"] or 0) >= 3 * a.options_premium_usd
            add(o["asof"], o["symbol"], "options", "high" if strong else "medium",
                f"אופציות חריגות: {o['n_flagged']} חוזים, פרמיה {_usd(o['flagged_premium'])}, נטייה {side}{mult}{ern}")
        c = o.get("confirmed")
        if c and c["n"] >= 2 and c["n_confirmed"] / c["n"] >= 0.6 and (c["premium_confirmed"] or 0) >= a.options_premium_usd:
            add(c["asof"], o["symbol"], "options_confirmed", "high",
                f"אושר למחרת: {c['n_confirmed']}/{c['n']} מהחוזים החריגים מ-{c['asof']} הם פוזיציות חדשות (Open Interest עלה)")
    # reports
    recent = (today - timedelta(days=10)).isoformat()
    for r in p["reports"]:
        if r["filing_date"] < recent:
            continue
        kind = {"earnings": "הודעת תוצאות (8-K 2.02)", "quarterly": "דוח רבעוני 10-Q", "annual": "דוח שנתי 10-K"}[r["kind"]]
        extra, sev = "", "medium"
        fd = p["fundamentals"].get(r["symbol"])
        if fd and r["kind"] != "earnings":
            if fd.get("revenue_yoy") is not None:
                extra += f" · הכנסות {fd['revenue_yoy'] * 100:+.1f}%"
            if fd.get("op_margin_chg") is not None:
                extra += f" · מרווח תפעולי {fd['op_margin_chg'] * 100:+.1f} נק'"
            if abs(fd.get("revenue_yoy") or 0) >= a.revenue_yoy_pct:
                sev = "high"
        add(r["filing_date"], r["symbol"], "report_" + r["kind"], sev, kind + extra, r["url"])
    order = {"high": 0, "medium": 1, "low": 2}
    out.sort(key=lambda x: (x["date"], -order[x["severity"]]), reverse=True)
    return out[:limit]
