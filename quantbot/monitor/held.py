"""How many of the app's users hold a stock: one rounded percentage per stock, for the stock page.

Privacy: the members' holdings (watchlists.portfolio.h) are read here with the service key and never leave the server.
What is published is a whole percentage only: no counts, no names, and nothing at all until MIN_USERS people keep a
portfolio here and MIN_HOLDERS of them hold that stock. It is worked out once a day, so nobody can watch the number
move and tell who just bought. The practice portfolio and the starred symbols do not count: only entered holdings."""
from __future__ import annotations

MIN_USERS, MIN_HOLDERS, PAGE = 50, 5, 1000


def shares_of(rows: list[dict]) -> dict[str, int]:
    """{symbol: percent of the users with at least one holding}. 0 means less than half a percent."""
    count, users = {}, 0
    for r in rows:
        pf = r.get("portfolio")
        h = pf.get("h") if isinstance(pf, dict) else None
        syms = {s for s, o in h.items() if isinstance(o, dict) and isinstance(o.get("q"), (int, float)) and o["q"] > 0} if isinstance(h, dict) else set()
        users += bool(syms)
        for s in syms:
            count[s] = count.get(s, 0) + 1
    if users < MIN_USERS:
        return {}
    return {s: int(100 * n / users + 0.5) for s, n in sorted(count.items()) if n >= MIN_HOLDERS}


def held(store, cfg, today: str, rest=None) -> dict[str, int]:
    """Today's percentages; the members' table is read once a day."""
    got = store.kv_get("held", {}) or {}
    if got.get("day") == today:
        return got.get("p") or {}
    if rest is None:
        from .push import _rest as rest
    rows, at = [], 0
    while True:                                              # the database answers up to 1,000 rows at a time
        page = rest(cfg.url, cfg.service_key, f"watchlists?select=portfolio&portfolio=not.is.null&order=user_id&limit={PAGE}&offset={at}") or []
        rows += page
        at += len(page)
        if len(page) < PAGE:
            break
    p = shares_of(rows)
    store.kv_set("held", {"day": today, "p": p})
    return p
