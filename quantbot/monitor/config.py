"""monitor.toml -> MonitorConfig. Every field has a safe default; only sec_user_agent is required."""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from ..config import OptionsCfg
from .universe import DEFAULT_UNIVERSE

# Large 13F filers tracked by default (CIKs as published on EDGAR; `doctor` prints the name each CIK
# resolves to so a wrong one is easy to spot and remove).
DEFAULT_FUNDS: dict[str, str] = {
    "102909": "Vanguard Group",
    "1364742": "BlackRock",
    "93751": "State Street",
    "315066": "FMR (Fidelity)",
    "1067983": "Berkshire Hathaway",
    "1350694": "Bridgewater",
    "1037389": "Renaissance Technologies",
    "1423053": "Citadel Advisors",
    "1179392": "Two Sigma Investments",
    "1009207": "D. E. Shaw",
    "1273087": "Millennium Management",
    "1167557": "AQR Capital",
    "1336528": "Pershing Square",
    "1135730": "Coatue Management",
    "1603466": "Point72",
}


@dataclass
class Intervals:            # minutes between runs of each job
    quotes: int = 15        # live (delayed) prices, US market hours only
    prices: int = 60
    insiders: int = 30
    holders: int = 60       # Schedule 13D / 13G on the tracked companies
    funds_13f: int = 720
    options: int = 30       # only during US market hours (plus one end-of-day snapshot)
    reports: int = 60
    videos: int = 5         # the owner's Instagram videos: checked on every bot run (when IG_ACCESS_TOKEN is set)
    course: int = 5         # the course's Vimeo folder: lock new uploads, name them, list them (when VIMEO_TOKEN is set)
    indices: int = 5        # US indices and index futures for the overview (free)
    econ: int = 5           # US economic calendar from the official sources (free); downloads only when something is due
    earn: int = 10          # earnings: this week's and next week's schedule, and a summary of each results release
    events: int = 10        # company events: today's 8-K filings, told in short Hebrew (stock page)
    news: int = 5           # Telegram news (Interactive Israel), summarised when ANTHROPIC_API_KEY is set
    writers: int = 5        # the AI news desks: an article per news post, and the finance sites from 06:00 Israel time
    ai: int = 60            # "ה-AI קונה": the model portfolio (weekly picks, stops every run) and the stock in focus
    ratings: int = 60       # analysts' rating changes (Yahoo), a batch of symbols per run
    wide: int = 30          # light scan of every NYSE/Nasdaq stock (insiders, 13D/G, reports; prices once a day)


@dataclass
class AlertCfg:
    insider_buy_usd: float = 100_000.0       # single open-market purchase worth flagging
    insider_sell_usd: float = 5_000_000.0    # large sale NOT under a 10b5-1 plan
    cluster_buyers: int = 2                  # distinct insiders buying within cluster_days
    cluster_days: int = 30
    fund_change_pct: float = 0.25            # fund changed its share count by >= 25% (or new / exit)
    fund_min_value_usd: float = 50_000_000.0
    options_premium_usd: float = 1_000_000.0
    revenue_yoy_pct: float = 0.15            # |YoY revenue change| that deserves a flag


@dataclass
class MonitorConfig:
    sec_user_agent: str = ""
    db_path: str = "state/monitor.sqlite"
    cache_dir: str = "state/edgar_cache"
    host: str = "127.0.0.1"
    port: int = 8050
    telegram_token: str = ""                # from the TELEGRAM_BOT_TOKEN secret, never from a file
    telegram_chat_id: str = ""
    access_token: str = ""                   # required when the panel listens beyond this machine (phone app)
    insider_days: int = 90                   # shown in the panel
    insider_collect_days: int = 365          # collected (to know whether a buy is the first in a year)
    telegram_min_severity: str = "high"     # high | medium
    holders_days: int = 365
    reports_days: int = 400
    universe: dict[str, list[str]] = field(default_factory=lambda: {k: list(v) for k, v in DEFAULT_UNIVERSE.items()})
    funds: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_FUNDS))
    max_funds: int = 0                       # 13F filers to follow in all; 0 = only the ones in ``funds`` (see funds.py)
    cusip_csv: str = ""                      # optional cusip,symbol overrides
    openfigi_api_key_env: str = "OPENFIGI_API_KEY"
    intervals: Intervals = field(default_factory=Intervals)
    alerts: AlertCfg = field(default_factory=AlertCfg)
    options: OptionsCfg = field(default_factory=lambda: OptionsCfg(provider="yfinance"))


def _fill(obj, d: dict, where: str):
    for k, v in d.items():
        if not hasattr(obj, k):
            raise ValueError(f"unknown key {where}.{k} in monitor config")
        setattr(obj, k, v)
    return obj


def load_monitor_config(path: str | Path | None) -> MonitorConfig:
    cfg = _load(path)
    # environment overrides (cloud runs keep the contact e-mail in a secret, not in the repository)
    if os.environ.get("SEC_USER_AGENT"):
        cfg.sec_user_agent = os.environ["SEC_USER_AGENT"].strip()
    cfg.telegram_token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    cfg.telegram_chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if os.environ.get("MONITOR_DB_PATH"):
        cfg.db_path = os.environ["MONITOR_DB_PATH"]
    return cfg


def _load(path) -> MonitorConfig:
    cfg = MonitorConfig()
    if not path:
        return cfg
    raw = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    for sect, obj in (("intervals", cfg.intervals), ("alerts", cfg.alerts), ("options", cfg.options)):
        _fill(obj, raw.pop(sect, {}), sect)
    if "universe" in raw:
        uni = raw.pop("universe")
        cfg.universe = {k: [s.upper() for s in v] for k, v in uni.items()}
    if "funds" in raw:
        cfg.funds = {str(k): str(v) for k, v in raw.pop("funds").items()}
    _fill(cfg, raw, "monitor")
    return cfg


def is_local(host: str) -> bool:
    return host in ("127.0.0.1", "localhost", "::1")
