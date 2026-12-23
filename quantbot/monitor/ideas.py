"""ה-AI קונה: a virtual model portfolio the bot runs by itself, ready-made screens, a stock in focus and analysts'
rating changes.

The portfolio is honest by construction: it starts with $100,000 on the day it is switched on, trades only at the
last close the bot already has, and its record is kept from that day forward (no backtest). Picks come from the
composite score; the AI only writes the Hebrew "why" from the numbers it is given. Not investment advice.

  job_ai(store, cfg)        weekly rebalance + daily mark-to-market + stock in focus   (kv "ai_pf", "ai_focus")
  job_ratings(store, cfg)   analysts' upgrades / downgrades / initiations from Yahoo  (table analyst_actions)
  ai_block(core, store)     what the app shows: "ai" (pro) and "ai_lite" (free taste)
"""
from __future__ import annotations

import json
import os
import urllib.request
from datetime import date, datetime, timedelta, timezone

START_CASH = 100_000.0
N_POS = 10              # positions held
KEEP_RANK = 20          # a holding stays while it is still in the top 20
MIN_BUY = 0.25          # composite score needed to buy
MIN_KEEP = 0.10         # below this it is sold at the next rebalance
STOP = -0.15            # sold at the next run when 15% under the entry price
MODEL = "claude-haiku-5-5"
SMART = ("insider", "options", "institutional", "fundamental")

TAGS = {"insider": ("בעלי עניין קונים", "בעלי עניין מוכרים"), "options": ("אופציות Calls חריגות", "אופציות Puts חריגות"),
        "institutional": ("קרנות מגדילות", "קרנות מקטינות"), "fundamental": ("דוחות חזקים", "דוחות חלשים"),
        "technical": ("מגמה עולה", "מגמה יורדת")}

SCHEMA = """CREATE TABLE IF NOT EXISTS analyst_actions (symbol TEXT, date TEXT, firm TEXT, action TEXT, from_grade TEXT,
  to_grade TEXT, tgt REAL, prior_tgt REAL, PRIMARY KEY (symbol, date, firm));"""
GRADE_HE = {"buy": "קנייה", "strong buy": "קנייה חזקה", "outperform": "תשואת יתר", "overweight": "משקל יתר",
            "market outperform": "תשואת יתר", "sector outperform": "תשואת יתר", "positive": "חיובי", "accumulate": "צבירה",
            "add": "הוספה", "hold": "החזק", "neutral": "ניטרלי", "equal-weight": "משקל שוק", "equal weight": "משקל שוק",
            "market perform": "ביצועי שוק", "sector perform": "ביצועי שוק", "in-line": "בהתאם לשוק", "peer perform": "ביצועי שוק",
            "sell": "מכירה", "strong sell": "מכירה חזקה", "underperform": "תשואת חסר", "underweight": "משקל חסר",
            "reduce": "הקטנה", "negative": "שלילי", "market underperform": "תשואת חסר", "sector underperform": "תשואת חסר"}


def grade_he(g: str | None) -> str:
    g = (g or "").strip()
    return GRADE_HE.get(g.lower(), g)


def tags_of(parts: dict, side: str = "") -> list[str]:
    """Short Hebrew reasons from the score's components (strongest first); a buy shows only what is for it, a sale
    only what is against it."""
    got = sorted(((k, v) for k, v in parts.items() if k in TAGS and v is not None and abs(v) >= 0.2
                  and not (side == "buy" and v < 0) and not (side == "sell" and v > 0)), key=lambda kv: -abs(kv[1]))
    return [TAGS[k][0 if v > 0 else 1] for k, v in got][:3]


# ---------------------------------------------------------------- the portfolio
def _week(d: date) -> str:
    y, w, _ = d.isocalendar()
    return f"{y}-W{w:02d}"


def nav_of(st: dict, px: dict) -> float:
    return st["cash"] + sum(h["sh"] * (px.get(s) or h["last"]) for s, h in st["hold"].items())


def rebalance_pf(st: dict | None, scores: dict, tech: dict, spy: float | None, today: date,
                 why=None) -> tuple[dict, list[dict]]:
    """One step: stops every run, picks once a week (first run of a weekday in a new ISO week).
    st: {start, cash, hold:{s:{since, entry, sh, last, why, tags}}, trades:[...], nav:[[d, v, spy]], wk}
    Returns (new state, trades made now)."""
    st = json.loads(json.dumps(st)) if st else {"start": today.isoformat(), "cash": START_CASH, "hold": {}, "trades": [], "nav": [], "wk": ""}
    px = {s: (t or {}).get("close") for s, t in tech.items() if (t or {}).get("close")}
    d = today.isoformat()
    made: list[dict] = []

    def sell(s: str, reason: str) -> None:
        h = st["hold"].pop(s)
        p = px.get(s) or h["last"]
        st["cash"] += h["sh"] * p
        made.append({"d": d, "s": s, "side": "sell", "px": p, "sh": h["sh"], "entry": h["entry"], "since": h["since"],
                     "ret": p / h["entry"] - 1.0, "why": reason})

    for s, h in list(st["hold"].items()):              # the stop loss is checked on every run
        if px.get(s) and px[s] / h["entry"] - 1.0 <= STOP:
            sell(s, f"עצירת הפסד: ירדה {abs(STOP):.0%} ממחיר הקנייה")
    rank = sorted(((s, v["total"]) for s, v in scores.items()
                   if v.get("total") is not None and px.get(s) and sum(v.get(k) is not None for k in SMART) >= 2),
                  key=lambda r: -r[1])
    pos = {s: i for i, (s, _) in enumerate(rank)}
    if st["wk"] != _week(today) and today.weekday() < 5:
        st["wk"] = _week(today)
        for s in list(st["hold"]):
            sc = (scores.get(s) or {}).get("total")
            if s not in pos or pos[s] >= KEEP_RANK or sc is None or sc < MIN_KEEP:
                sell(s, "הציון ירד" if sc is not None else "אין מספיק נתונים")
        nav = nav_of(st, px)
        for s, sc in rank:
            if len(st["hold"]) >= N_POS or sc < MIN_BUY:
                break
            if s in st["hold"]:
                continue
            amt = min(st["cash"], nav / N_POS)
            if amt < 100:
                break
            st["cash"] -= amt
            st["hold"][s] = {"since": d, "entry": px[s], "sh": amt / px[s], "last": px[s], "why": "",
                             "tags": tags_of(scores[s], "buy"), "sc": sc}
            made.append({"d": d, "s": s, "side": "buy", "px": px[s], "sh": amt / px[s], "why": ""})
    for s, h in st["hold"].items():
        if px.get(s):
            h["last"] = px[s]
        if s in scores and scores[s].get("total") is not None:
            h["sc"] = scores[s]["total"]
    if why and made:                                    # the AI writes the "why" of each new trade
        got = why([m for m in made if not m["why"]], scores, tech) or {}
        for m in made:
            if not m["why"]:
                m["why"] = got.get(m["s"]) or " · ".join(tags_of(scores.get(m["s"]) or {}, m["side"])) or ("ציון משולב גבוה" if m["side"] == "buy" else "הציון ירד")
            if m["side"] == "buy":
                st["hold"][m["s"]]["why"] = m["why"]
    elif made:
        for m in made:
            if not m["why"]:
                m["why"] = " · ".join(tags_of(scores.get(m["s"]) or {}, m["side"])) or ("ציון משולב גבוה" if m["side"] == "buy" else "הציון ירד")
                if m["side"] == "buy":
                    st["hold"][m["s"]]["why"] = m["why"]
    st["trades"] = (made[::-1] + st["trades"])[:200]
    v = round(nav_of(st, px), 2)
    if st["nav"] and st["nav"][-1][0] == d:
        st["nav"][-1] = [d, v, spy]
    else:
        st["nav"].append([d, v, spy])
    st["nav"] = st["nav"][-800:]
    return st, made


def _claude(prompt: str, tool: dict, key: str) -> dict | None:
    body = json.dumps({"model": MODEL, "max_tokens": 1500, "tools": [tool], "tool_choice": {"type": "tool", "name": tool["name"]},
                       "messages": [{"role": "user", "content": prompt}]}).encode()
    req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=body, method="POST", headers={
        "x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=90) as r:  # noqa: S310
            js = json.loads(r.read())
            from .admin import spent
            spent(MODEL, js.get("usage"))
    except Exception as exc:  # noqa: BLE001
        print(f"ai: {type(exc).__name__}", flush=True)
        return None
    return next((b.get("input") for b in js.get("content", []) if b.get("type") == "tool_use"), None)


def _facts(s: str, scores: dict, tech: dict) -> str:
    p, t = scores.get(s) or {}, tech.get(s) or {}
    f = {k: round(v, 2) for k, v in p.items() if v is not None}
    for k in ("ret_1m", "ret_3m", "from_high", "trend"):
        if t.get(k) is not None:
            f[k] = round(t[k], 3) if isinstance(t[k], float) else t[k]
    return f"{s}: {json.dumps(f, ensure_ascii=False)}"


RULES = ("כתוב בעברית פשוטה, במשפט אחד או שניים, רק על סמך המספרים שקיבלת. הציונים בין -1 ל-1: insider=בעלי עניין, "
         "options=אופציות חריגות, institutional=קרנות 13F, fundamental=דוחות, technical=מגמה; ret_1m/ret_3m=תשואה, "
         "from_high=מרחק מהשיא השנתי. בלי המלצות, בלי תחזיות ובלי מילים כמו 'כדאי' או 'צפויה לעלות'.")


def ai_why(trades: list[dict], scores: dict, tech: dict, key: str | None = None) -> dict:
    key = key if key is not None else os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not key or not trades:
        return {}
    tool = {"name": "reasons", "description": "סיבה לכל עסקה", "input_schema": {"type": "object", "properties": {
        "items": {"type": "array", "items": {"type": "object", "properties": {"s": {"type": "string"}, "why": {"type": "string"}},
                                             "required": ["s", "why"]}}}, "required": ["items"]}}
    lines = "\n".join(f"{'קנייה' if m['side'] == 'buy' else 'מכירה'} – " + _facts(m["s"], scores, tech) for m in trades)
    out = _claude("תיק וירטואלי שמנוהל לפי ציון משולב ביצע את העסקאות האלה. לכל אחת הסבר למה. " + RULES + "\n\n" + lines, tool, key)
    return {str(i.get("s")): str(i.get("why") or "")[:220] for i in (out or {}).get("items") or [] if i.get("why")}


def pick_focus(scores: dict, tech: dict, isum: dict, opts: dict, held: set) -> str | None:
    """The stock in focus: the best composite score with fresh smart money (insiders buying or unusual calls)."""
    best = None
    for s, v in scores.items():
        if v.get("total") is None or not (tech.get(s) or {}).get("close"):
            continue
        fresh = ((isum.get(s) or {}).get("net") or 0) > 0 or ((opts.get(s) or {}).get("net_premium") or 0) > 0
        k = v["total"] + (0.15 if fresh else 0) + (0.05 if s in held else 0)
        if best is None or k > best[0]:
            best = (k, s)
    return best[1] if best else None


def ai_focus_text(s: str, name: str, scores: dict, tech: dict, key: str | None = None) -> str:
    key = key if key is not None else os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if key:
        tool = {"name": "focus", "description": "תקציר", "input_schema": {"type": "object", "properties": {
            "text": {"type": "string", "description": "2-3 משפטים"}}, "required": ["text"]}}
        out = _claude(f"כתוב תקציר קצר (2-3 משפטים) על המניה {name} ({s}): מה הכסף החכם עושה בה ומה המגמה. " + RULES +
                      "\n\n" + _facts(s, scores, tech), tool, key)
        if out and out.get("text"):
            return str(out["text"])[:400]
    return " · ".join(tags_of(scores.get(s) or {}, "buy")) or "ציון משולב גבוה"


def job_ai(store, cfg, today: date | None = None, why=ai_why, focus_text=ai_focus_text) -> int:
    """Run the model portfolio one step and choose today's stock in focus. Returns the number of trades."""
    from .payload import build_parts
    core = build_parts(store, cfg, today=today, with_track=False)["core"]
    today = today or date.fromisoformat(core["today"])
    tech, scores = core.get("tech") or {}, core.get("scores") or {}
    spy = ((core.get("market") or {}).get("spy"))
    st, made = rebalance_pf(store.kv_get("ai_pf"), scores, tech, spy, today, why=why)
    store.kv_set("ai_pf", st)
    fo = store.kv_get("ai_focus") or {}
    if fo.get("d") != today.isoformat():
        s = pick_focus(scores, tech, core.get("insider_summary") or {}, {o["symbol"]: o for o in core.get("options") or []}, set(st["hold"]))
        if s:
            name = (core["companies"].get(s) or {}).get("title") or s
            store.kv_set("ai_focus", {"d": today.isoformat(), "s": s, "text": focus_text(s, name, scores, tech),
                                      "tags": tags_of(scores.get(s) or {}, "buy"), "sc": scores[s].get("total")})
    print(f"ai portfolio: {len(made)} trades, {len(st['hold'])} held, nav {st['nav'][-1][1]:,.0f}", flush=True)
    return len(made)


# ---------------------------------------------------------------- analysts
def ensure_schema(store) -> None:
    store.db.executescript(SCHEMA)


def yahoo_actions(symbol: str) -> list[dict]:
    import yfinance as yf  # lazy
    df = yf.Ticker(symbol).upgrades_downgrades
    if df is None or getattr(df, "empty", True):
        return []
    out = []
    for ts, r in df.iterrows():
        g = lambda k: r[k] if k in r and r[k] == r[k] else None  # noqa: E731  (NaN -> None)
        out.append({"date": str(ts)[:10], "firm": g("Firm") or "", "action": (g("Action") or "").lower(),
                    "from": g("FromGrade") or "", "to": g("ToGrade") or "",
                    "tgt": float(g("currentPriceTarget")) if g("currentPriceTarget") else None,
                    "prior": float(g("priorPriceTarget")) if g("priorPriceTarget") else None})
    return out


def job_ratings(store, cfg, fetch=yahoo_actions, batch: int = 60, days: int = 30) -> int:
    """A batch of symbols per run (all of them within a few hours); keeps the last 30 days."""
    ensure_schema(store)
    syms = sorted(c["symbol"] for c in store.companies())
    if not syms:
        return 0
    i = int(store.kv_get("ratings_i", 0) or 0) % len(syms)
    chunk = (syms[i:] + syms[:i])[:batch]
    since = (date.today() - timedelta(days=days)).isoformat()
    n, got, errs = 0, 0, {}
    for s in chunk:
        try:
            rows = fetch(s)
            got += bool(rows)
        except Exception as exc:  # noqa: BLE001  (Yahoo has no history for some symbols: YFDataException)
            errs[type(exc).__name__] = errs.get(type(exc).__name__, 0) + 1
            continue
        for r in rows:
            if r["date"] < since or r["action"] not in ("up", "down", "init", "main", "reit"):
                continue
            store.db.execute("INSERT OR REPLACE INTO analyst_actions VALUES (?,?,?,?,?,?,?,?)",
                             (s, r["date"], r["firm"], r["action"], r["from"], r["to"], r["tgt"], r["prior"]))
            n += 1
    store.db.execute("DELETE FROM analyst_actions WHERE date<?", (since,))
    store.db.commit()
    store.kv_set("ratings_i", (i + batch) % len(syms))
    print(f"analyst ratings: {len(chunk)} symbols, {got} with history, {n} recent rows, errors {errs or 'none'}", flush=True)
    return n


def ratings_rows(store, tech: dict, comps: dict, days: int = 14) -> list[dict]:
    try:
        ensure_schema(store)
    except Exception:  # noqa: BLE001
        return []
    since = (date.today() - timedelta(days=days)).isoformat()
    out = []
    for r in store.rows("SELECT * FROM analyst_actions WHERE date>=? AND action IN ('up','down','init') ORDER BY date DESC", (since,)):
        if r["symbol"] not in comps:
            continue
        px = (tech.get(r["symbol"]) or {}).get("close")
        out.append({"s": r["symbol"], "n": comps[r["symbol"]].get("title") or "", "d": r["date"], "firm": r["firm"],
                    "a": r["action"], "fr": grade_he(r["from_grade"]), "to": grade_he(r["to_grade"]), "tgt": r["tgt"],
                    "px": px, "up": (r["tgt"] / px - 1.0) if r["tgt"] and px else None})
    return out[:150]


# ---------------------------------------------------------------- screens
SCREENS = [
    ("ins", "בעלי עניין קונים", "מנהלים ודירקטורים קנו בכסף שלהם, בשוק הפתוח", "usd"),
    ("hi", "קרוב לשיא השנתי", "עד 3% מהשיא של 52 שבועות, במגמה עולה", "pct"),
    ("calls", "Calls חריגים", "הימורים גדולים על עלייה בשוק האופציות", "usd"),
    ("dip", "ירידה חדה, קרנות קונות", "ירדה 10%+ בחודש, וקרנות 13F הגדילו", "pct"),
    ("mom", "אלופות המומנטום", "התשואה הגבוהה ביותר ב-3 חודשים", "pct"),
    ("top", "הציון המשולב הגבוה", "כל הכסף החכם יחד, בציון אחד", "sc"),
]


def screens(core: dict, n: int = 10) -> list[dict]:
    tech, sc = core.get("tech") or {}, core.get("scores") or {}
    isum = core.get("insider_summary") or {}
    opts = core.get("options") or []
    t = lambda s, k: (tech.get(s) or {}).get(k)  # noqa: E731
    rows = {
        "ins": sorted(((s, v["buy"]) for s, v in isum.items() if (v.get("buy") or 0) > 0 and (v.get("net") or 0) > 0), key=lambda r: -r[1]),
        "hi": sorted(((s, t(s, "ret_3m")) for s in tech if t(s, "from_high") is not None and t(s, "from_high") >= -0.03
                      and t(s, "trend") == "up" and t(s, "ret_3m") is not None), key=lambda r: -r[1]),
        "calls": sorted(((o["symbol"], o["flagged_premium"]) for o in opts if (o.get("net_premium") or 0) > 0 and o.get("flagged_premium")),
                        key=lambda r: -r[1]),
        "dip": sorted(((s, t(s, "ret_1m")) for s in tech if t(s, "ret_1m") is not None and t(s, "ret_1m") <= -0.10
                       and ((sc.get(s) or {}).get("institutional") or 0) > 0), key=lambda r: r[1]),
        "mom": sorted(((s, t(s, "ret_3m")) for s in tech if t(s, "ret_3m") is not None), key=lambda r: -r[1]),
        "top": sorted(((s, v["total"]) for s, v in sc.items() if v.get("total") is not None), key=lambda r: -r[1]),
    }
    return [{"k": k, "t": ti, "d": de, "f": f, "n": len(rows[k]), "rows": [{"s": s, "v": v} for s, v in rows[k][:n]]}
            for k, ti, de, f in SCREENS]


# ---------------------------------------------------------------- the block
def ai_block(core: dict, store) -> tuple[dict, dict]:
    """("ai" for pro, "ai_lite" for everyone)."""
    st = store.kv_get("ai_pf") or {}
    tech, comps = core.get("tech") or {}, core.get("companies") or {}
    nav = st.get("nav") or []
    s0 = next((x[2] for x in nav if x[2]), None)
    curve = [[d, v, (sp / s0 * START_CASH) if sp and s0 else None] for d, v, sp in nav]
    last = curve[-1] if curve else None
    closed = [t for t in st.get("trades") or [] if t["side"] == "sell"]
    pf = {"start": st.get("start"), "cash": st.get("cash"), "nav": curve,
          "ret": (last[1] / START_CASH - 1.0) if last else None,
          "spy_ret": (last[2] / START_CASH - 1.0) if last and last[2] else None,
          "n": len(st.get("hold") or {}), "wins": sum(1 for t in closed if t["ret"] > 0), "closed": len(closed),
          "hold": sorted(({"s": s, **h, "ret": h["last"] / h["entry"] - 1.0, "val": h["sh"] * h["last"]}
                          for s, h in (st.get("hold") or {}).items()), key=lambda h: -h["val"]),
          "trades": (st.get("trades") or [])[:40]}
    focus = store.kv_get("ai_focus") or None
    if focus:
        t = tech.get(focus["s"]) or {}
        focus = {**focus, "n": (comps.get(focus["s"]) or {}).get("title") or "", "px": t.get("close"), "ret_1d": t.get("ret_1d")}
    sc = screens(core)
    rat = ratings_rows(store, tech, comps)
    in7 = (date.fromisoformat(core["today"]) + timedelta(days=7)).isoformat() if core.get("today") else ""
    earn = sorted(({"s": s, "n": (comps.get(s) or {}).get("title") or "", "d": d} for s, d in (core.get("earnings_cal") or {}).items()
                   if d and core.get("today", "") <= d <= in7), key=lambda e: e["d"])[:20]
    full = {"pf": pf, "focus": focus, "screens": sc, "ratings": rat, "earn": earn}
    lite = {"pf": {**{k: pf[k] for k in ("start", "nav", "ret", "spy_ret", "n", "wins", "closed")},
                   "trades": [t for t in pf["trades"] if t["side"] == "sell"][:6]},
            "focus": focus,
            "screens": [{**s, "rows": s["rows"][:2]} for s in sc],
            "ratings": rat[:3], "rn": len(rat), "earn": earn}
    return full, lite
