"""Typed configuration: TOML/JSON -> dataclasses, with validation.

Unknown keys are rejected on purpose. A typo such as ``max_gros`` must never silently
fall back to a default in a program that handles money.
"""
from __future__ import annotations

import json
import types as _types
import typing
from dataclasses import dataclass, field, fields, is_dataclass, replace
from pathlib import Path
from typing import Any

try:  # python >= 3.11
    import tomllib
except ModuleNotFoundError:  # pragma: no cover
    tomllib = None

MODES = ("backtest", "paper", "live")
ASSET_CLASSES = ("equity", "crypto")
VENUE_KINDS = ("paper", "alpaca", "ccxt")


@dataclass
class GeneralCfg:
    mode: str = "paper"                 # backtest | paper | live
    state_dir: str = "state"
    log_level: str = "INFO"
    live_enabled: bool = False          # interlock 1 of 3 for real money (see bot.py)
    initial_equity: float = 100_000.0   # paper brokers and backtests
    data_source: str = "csv"            # csv | yfinance | alpaca | ccxt
    data_dir: str = "data"              # csv root: <data_dir>/<asset_class>/<SYMBOL>.csv
    sec_user_agent: str = ""            # EDGAR requires e.g. "Jane Doe jane@example.com"
    max_stale_days: int = 5             # refuse to trade on bars older than this
    bar_close_utc_hour: int = 21        # equity daily bar of 'today' counts as final only after this UTC hour


@dataclass
class StrategyCfg:
    # --- trend: ensemble of lookbacks, distance from SMA measured in "sigmas"
    trend_windows: tuple[int, ...] = (50, 100, 200)
    trend_sensitivity: float = 1.5
    # --- momentum: 12-1 month risk-adjusted return, time-series + cross-sectional blend
    mom_lookback: int = 252
    mom_skip: int = 21
    min_xs_names: int = 6               # below this, cross-sectional rank is not used
    # --- volatility estimate (blend of short and long window)
    vol_window: int = 20
    vol_long_window: int = 60
    # --- score combination and hysteresis
    w_trend: float = 0.5
    w_mom: float = 0.5
    entry_threshold: float = 0.35
    exit_threshold: float = 0.05
    regime_extra: float = 0.15          # extra score needed to trade against the regime
    max_longs: int = 12
    max_shorts: int = 8
    allow_short: bool = True
    # --- exits
    stop_sigma_mult: float = 2.0        # trailing stop = mult * sigma_daily * sqrt(horizon)
    stop_horizon: int = 20
    cooldown_bars: int = 10             # no re-entry after a stop-out
    rebalance_every: int = 5            # bars between full rebalances (stops are checked daily)
    # --- regime / crash protection
    ann_factor: int = 252
    benchmark: str = ""                 # symbol for regime filter; "" = equal-weight universe
    regime_window: int = 200
    long_scale_bear: float = 0.6        # long exposure multiplier in a bear regime
    short_scale_bull: float = 0.6       # short exposure multiplier in a bull regime
    panic_vol_pctile: float = 0.8       # bear + benchmark vol above this percentile = panic
    panic_short_scale: float = 0.25     # momentum-crash protection: shrink shorts in panic
    # --- liquidity
    min_adv_usd: float = 2_000_000.0    # 0 disables (use when volume data is missing)


@dataclass
class PortfolioCfg:
    target_vol: float = 0.10            # annualised portfolio volatility target (upper bound)
    max_weight: float = 0.08            # per-name cap, fraction of sleeve equity
    max_gross: float = 1.6
    max_net: float = 0.6
    min_weight: float = 0.004
    rebalance_band: float = 0.01        # ignore weight changes smaller than this (continuing positions)
    vol_floor: float = 0.06             # annualised vol floor used for sizing
    corr_window: int = 90
    corr_prior: float = 0.35            # shrinkage target for the average pairwise correlation
    conviction_floor: float = 0.75      # size multiplier at |score|=0, rising by +0.5 at |score|=1


@dataclass
class RiskCfg:
    dd_soft: float = 0.08               # drawdown from peak -> shrink risk
    dd_soft_scale: float = 0.5
    dd_recover: float = 0.04
    dd_hard: float = 0.12               # drawdown from peak -> flatten and halt
    halt_cooloff_days: int = 20         # bars before a backtest resumes after a hard halt
    auto_resume_live: bool = False      # live/paper bots stay halted until `quantbot resume`
    daily_loss_limit: float = 0.03      # no new risk after a day worse than this
    max_order_pct_equity: float = 0.10  # clip a single order to this share of venue equity
    max_orders_per_cycle: int = 80
    max_adv_pct: float = 0.05           # clip an order to this share of average daily dollar volume
    price_sanity_pct: float = 0.08      # limit orders may deviate at most this from last price
    kill_file: str = "KILL"             # create state/KILL to stop the bot
    kill_action: str = "flatten"        # flatten | halt
    min_notional: float = 10.0


@dataclass
class CostCfg:
    commission_bps: float = 1.0         # per side
    slippage_bps: float = 5.0           # per side
    borrow_bps_annual: float = 100.0    # cost of being short
    margin_rate_annual: float = 0.06    # cost of leverage on the long side
    fractional: bool = True             # backtest only; live venues have their own flag


@dataclass
class InsiderCfg:
    lookback_days: int = 45
    half_life_days: float = 20.0
    min_value_usd: float = 25_000.0
    buy_scale_usd: float = 150_000.0
    opportunistic_bonus: float = 0.5
    routine_multiplier: float = 0.2     # weight of "routine" insiders (Cohen-Malloy-Pomorski)
    routine_years: int = 3
    sell_weight: float = 0.35           # sells are far less informative than buys
    use_10b5_1_sells: bool = False
    cluster_step: float = 0.5           # +50% per additional distinct buyer
    cluster_cap: float = 2.5
    tanh_scale: float = 0.5
    role_weights: dict[str, float] = field(default_factory=lambda: {
        "ceo": 1.5, "cfo": 1.4, "officer": 1.1, "director": 1.0, "ten_pct": 0.6, "other": 0.5})


@dataclass
class InstitutionCfg:
    tracked_ciks: list[str] = field(default_factory=list)
    lookback_days: int = 130
    half_life_days: float = 75.0
    min_pos_pct: float = 0.002          # ignore positions under 0.2% of the fund's reported book
    full_weight_pct: float = 0.05       # positions >= 5% of the book count fully
    scale: float = 3.0
    cusip_map_csv: str = ""             # CSV with columns cusip,symbol


@dataclass
class OptionsCfg:
    provider: str = "none"              # none | csv | yfinance
    csv_path: str = ""
    min_dte: int = 3
    max_dte: int = 60
    max_moneyness: float = 0.20
    min_volume: int = 300
    min_vol_oi: float = 1.0
    min_premium_usd: float = 100_000.0
    min_flagged_contracts: int = 2
    unknown_aggressor: float = 0.3      # assumed buy-aggression when quotes are missing
    score_scale_usd: float = 1_000_000.0
    history_days: int = 20


@dataclass
class OverlayCfg:
    enabled: bool = False
    weight: float = 0.25                # share of the overlay score added to the core score
    w_insider: float = 0.45
    w_options: float = 0.30
    w_institutional: float = 0.25
    veto_short_insider: float = 0.5     # block NEW shorts if insider score >= this (0 disables)
    veto_long_options: float = -0.7     # block NEW longs if options score <= this (0 disables)
    insider: InsiderCfg = field(default_factory=InsiderCfg)
    institution: InstitutionCfg = field(default_factory=InstitutionCfg)
    options: OptionsCfg = field(default_factory=OptionsCfg)


@dataclass
class VenueCfg:
    name: str = ""
    kind: str = "paper"                 # paper | alpaca | ccxt
    asset_class: str = "equity"         # equity | crypto
    weight: float = 1.0                 # target share of total capital
    min_share: float = 0.0
    max_share: float = 1.0              # counterparty cap: never keep more than this share here
    supports_short: bool = True
    max_leverage: float = 1.0           # gross exposure cap = equity * max_leverage
    fractional: bool = False
    min_notional: float = 10.0
    enabled: bool = True
    symbols: list[str] = field(default_factory=list)       # empty = whole asset-class universe
    symbol_map: dict[str, str] = field(default_factory=dict)  # strategy symbol -> venue symbol
    params: dict[str, Any] = field(default_factory=dict)


@dataclass
class Config:
    general: GeneralCfg = field(default_factory=GeneralCfg)
    universe: dict[str, list[str]] = field(default_factory=dict)
    strategy: StrategyCfg = field(default_factory=StrategyCfg)
    strategy_crypto: StrategyCfg | None = None
    portfolio: PortfolioCfg = field(default_factory=PortfolioCfg)
    risk: RiskCfg = field(default_factory=RiskCfg)
    costs: CostCfg = field(default_factory=CostCfg)
    overlay: OverlayCfg = field(default_factory=OverlayCfg)
    venues: list[VenueCfg] = field(default_factory=list)

    def strategy_for(self, asset_class: str) -> StrategyCfg:
        if asset_class == "crypto":
            if self.strategy_crypto is not None:
                return self.strategy_crypto
            return replace(self.strategy, ann_factor=365,
                           min_adv_usd=min(self.strategy.min_adv_usd, 1_000_000.0))
        return self.strategy


# ----------------------------------------------------------------------------------
# loading
# ----------------------------------------------------------------------------------
def _coerce(hint: Any, value: Any, path: str) -> Any:
    origin = typing.get_origin(hint)
    args = typing.get_args(hint)
    if is_dataclass(hint):
        if not isinstance(value, dict):
            raise ValueError(f"[{path}] must be a table/object")
        return _build(hint, value, path)
    if origin in (typing.Union, _types.UnionType):
        if value is None:
            return None
        opts = [a for a in args if a is not type(None)]
        return _coerce(opts[0], value, path) if len(opts) == 1 else value
    if origin is list:
        if not isinstance(value, list):
            raise ValueError(f"[{path}] must be a list")
        if args and is_dataclass(args[0]):
            return [_build(args[0], v, f"{path}[{i}]") for i, v in enumerate(value)]
        return list(value)
    if origin is tuple:
        if not isinstance(value, (list, tuple)):
            raise ValueError(f"[{path}] must be a list")
        return tuple(value)
    if origin is dict:
        if not isinstance(value, dict):
            raise ValueError(f"[{path}] must be a table/object")
        return dict(value)
    if hint is float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"[{path}] must be a number, got {value!r}")
        return float(value)
    if hint is int:
        if isinstance(value, float) and value.is_integer():
            return int(value)
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"[{path}] must be an integer, got {value!r}")
        return value
    if hint is bool and not isinstance(value, bool):
        raise ValueError(f"[{path}] must be true/false, got {value!r}")
    if hint is str and not isinstance(value, str):
        raise ValueError(f"[{path}] must be a string, got {value!r}")
    return value


def _build(cls: type, data: dict, path: str = "") -> Any:
    hints = typing.get_type_hints(cls)
    known = {f.name for f in fields(cls)}
    unknown = set(data) - known
    if unknown:
        raise ValueError(f"unknown config key(s) in [{path or 'root'}]: {sorted(unknown)}")
    kwargs = {k: _coerce(hints[k], v, f"{path}.{k}" if path else k) for k, v in data.items()}
    return cls(**kwargs)


def from_dict(data: dict) -> Config:
    return _build(Config, data)


def load_config(path: str | Path) -> Config:
    p = Path(path)
    if p.suffix.lower() == ".json":
        data = json.loads(p.read_text(encoding="utf-8"))
    else:
        if tomllib is None:
            raise RuntimeError("TOML needs Python >= 3.11; use a .json config instead")
        with p.open("rb") as fh:
            data = tomllib.load(fh)
    cfg = from_dict(data)
    validate(cfg)
    return cfg


# ----------------------------------------------------------------------------------
# validation
# ----------------------------------------------------------------------------------
def validate(cfg: Config) -> list[str]:
    """Raise ValueError for unusable settings; return a list of warnings."""
    errs: list[str] = []
    warns: list[str] = []
    g, p, r = cfg.general, cfg.portfolio, cfg.risk
    if g.mode not in MODES:
        errs.append(f"general.mode must be one of {MODES}")
    if not (0 < p.target_vol <= 0.5):
        errs.append("portfolio.target_vol must be in (0, 0.5]")
    if not (0 < p.max_weight <= 0.5):
        errs.append("portfolio.max_weight must be in (0, 0.5]")
    if not (0 < p.max_gross <= 3.0):
        errs.append("portfolio.max_gross must be in (0, 3.0] (this bot refuses >3x gross)")
    if not (0 <= p.max_net <= p.max_gross):
        errs.append("portfolio.max_net must be in [0, max_gross]")
    if p.max_gross > 2.0:
        warns.append("max_gross > 2.0 : leverage this high dominates every other risk control")
    if not (0 < r.dd_soft < r.dd_hard <= 0.5):
        errs.append("risk: need 0 < dd_soft < dd_hard <= 0.5")
    if not (0 <= r.dd_recover < r.dd_soft):
        errs.append("risk: need 0 <= dd_recover < dd_soft")
    if r.kill_action not in ("flatten", "halt"):
        errs.append("risk.kill_action must be 'flatten' or 'halt'")
    for label, s in (("strategy", cfg.strategy), ("strategy_crypto", cfg.strategy_crypto)):
        if s is None:
            continue
        if not s.trend_windows or min(s.trend_windows) < 5:
            errs.append(f"{label}.trend_windows must contain windows >= 5")
        if s.mom_lookback <= s.mom_skip:
            errs.append(f"{label}.mom_lookback must exceed mom_skip")
        if s.w_trend < 0 or s.w_mom < 0 or s.w_trend + s.w_mom <= 0:
            errs.append(f"{label}: w_trend/w_mom must be >= 0 and not both 0")
        if not (0 <= s.exit_threshold < s.entry_threshold <= 1.5):
            errs.append(f"{label}: need 0 <= exit_threshold < entry_threshold <= 1.5")
        if s.max_longs < 0 or s.max_shorts < 0 or s.max_longs + s.max_shorts == 0:
            errs.append(f"{label}: max_longs/max_shorts invalid")
        if s.rebalance_every < 1:
            errs.append(f"{label}.rebalance_every must be >= 1")
    o = cfg.overlay
    if o.enabled and not (0 <= o.weight <= 0.6):
        errs.append("overlay.weight must be in [0, 0.6]: the overlay must not outvote the core signal")
    names = [v.name for v in cfg.venues]
    if len(names) != len(set(names)):
        errs.append("venue names must be unique")
    for v in cfg.venues:
        if not v.name:
            errs.append("every venue needs a name")
        if v.kind not in VENUE_KINDS:
            errs.append(f"venue {v.name}: kind must be one of {VENUE_KINDS}")
        if v.asset_class not in ASSET_CLASSES:
            errs.append(f"venue {v.name}: asset_class must be one of {ASSET_CLASSES}")
        if v.weight < 0 or not (0 <= v.min_share <= v.max_share <= 1):
            errs.append(f"venue {v.name}: need weight>=0 and 0<=min_share<=max_share<=1")
        if not (0 < v.max_leverage <= 5):
            errs.append(f"venue {v.name}: max_leverage must be in (0, 5]")
    for ac, syms in cfg.universe.items():
        if ac not in ASSET_CLASSES:
            errs.append(f"universe.{ac}: unknown asset class")
        if len(syms) != len(set(syms)):
            errs.append(f"universe.{ac} has duplicate symbols")
    enabled = [v for v in cfg.venues if v.enabled]
    if enabled and sum(v.max_share for v in enabled) < 1.0 - 1e-9:
        warns.append("sum of venue max_share < 1: part of the capital cannot be placed")
    if g.mode == "live" and not g.live_enabled:
        warns.append("mode=live but general.live_enabled=false: the bot will refuse to start")
    if errs:
        raise ValueError("invalid configuration:\n  - " + "\n  - ".join(errs))
    return warns
