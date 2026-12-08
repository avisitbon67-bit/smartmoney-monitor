"""Shared fixtures for the test-suite (fakes for HTTP sessions / exchanges, config + data builders)."""
from __future__ import annotations

from pathlib import Path

from quantbot.config import from_dict
from quantbot.data import save_bars_csv
from quantbot.store import Store
from quantbot.synthetic import make_bars


def build_env(tmp: Path, n_symbols: int = 24, n_days: int = 900, seed: int = 3, mode: str = "trending",
              venues: list | None = None, extra: dict | None = None):
    """Synthetic CSV data + config dict + store. Returns (cfg, bars, store, now)."""
    bars = make_bars(n_symbols=n_symbols, n_days=n_days, seed=seed, mode=mode, start="2021-01-04")
    syms = sorted(bars)
    save_bars_csv(bars, tmp / "data" / "equity")
    d = {
        "general": {"mode": "paper", "state_dir": str(tmp / "state"), "data_dir": str(tmp / "data"),
                    "initial_equity": 200_000.0, "max_stale_days": 5},
        "universe": {"equity": syms},
        "strategy": {"min_adv_usd": 0.0},
        "venues": venues or [
            {"name": "broker_a", "kind": "paper", "asset_class": "equity", "weight": 0.6, "max_share": 0.7},
            {"name": "broker_b", "kind": "paper", "asset_class": "equity", "weight": 0.4, "max_share": 0.6,
             "supports_short": False},
        ],
    }
    for k, v in (extra or {}).items():
        d.setdefault(k, {}).update(v) if isinstance(v, dict) else d.__setitem__(k, v)
    cfg = from_dict(d)
    store = Store(tmp / "state" / "q.sqlite")
    now = bars[syms[0]].index[-1] + __import__("pandas").Timedelta(days=1)
    return cfg, bars, store, now


class FakeResponse:
    def __init__(self, status=200, payload=None, text=""):
        self.status_code, self._payload = status, payload
        self.text = text or (str(payload) if payload is not None else "")

    def json(self):
        import json
        return self._payload if self._payload is not None else json.loads(self.text)

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class FakeSession:
    """Routes (method, path-suffix) -> FakeResponse; records calls."""

    def __init__(self, routes: dict):
        self.routes, self.calls, self.headers = routes, [], {}

    def request(self, method, url, **kw):
        self.calls.append((method, url, kw))
        for (m, suffix), resp in self.routes.items():
            if m == method and url.split("?")[0].endswith(suffix):
                return resp(kw) if callable(resp) else resp
        return FakeResponse(404, {}, "not found")

    def get(self, url, **kw):
        return self.request("GET", url, **kw)

    def post(self, url, **kw):
        return self.request("POST", url, **kw)


def writable_panel(p):
    """Production panels are read-only views (pandas copy-on-write). Tests that poke values need copies."""
    import dataclasses

    import numpy as np
    return dataclasses.replace(p, **{f.name: (getattr(p, f.name).copy() if isinstance(getattr(p, f.name), np.ndarray)
                                              else getattr(p, f.name)) for f in dataclasses.fields(p)})
