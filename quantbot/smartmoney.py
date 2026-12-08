"""Smart-money overlays: insider purchases (Form 4), institutional accumulation (13F) and unusual
options activity. All three are used as a MODERATE overlay on the price-based core signal, never as
a standalone trigger.

Why only an overlay (evidence summary, see docs/STRATEGY.he.md for sources):
* Insider BUYING has the most robust support: "opportunistic" insiders earn roughly 0.8%/month
  abnormal return in Cohen-Malloy-Pomorski (2012), "routine" insiders ~0; clustered buys beat
  isolated ones; the effect is much weaker in large caps; sales are weak evidence.
* 13F data is quarterly, long-only and published up to 45 days late: a slow, weak confirmation.
* Options volume carries information (Pan-Poteshman 2006) but "unusual activity" screens are noisy:
  much flow is hedging/speculation and trade direction is rarely observable.

Every scorer is a pure function of rows that were PUBLIC at ``asof`` (filing date / recorded date),
so the same code is valid live and in a backtest.
"""
from __future__ import annotations

import logging
import math
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Callable, Protocol

import pandas as pd

from .config import Config, InsiderCfg, InstitutionCfg, OptionsCfg
from .models import OverlayScore
from .store import Store

log = logging.getLogger(__name__)


def _d(s: str) -> date:
    return date.fromisoformat(str(s)[:10])


# ----------------------------------------------------------------------------------
# insiders
# ----------------------------------------------------------------------------------
def role_of(r: dict) -> str:
    t = (r.get("officer_title") or "").lower()
    if "chief executive" in t or re.search(r"\bceo\b", t):
        return "ceo"
    if "chief financial" in t or re.search(r"\bcfo\b", t):
        return "cfo"
    if r.get("is_officer"):
        return "officer"
    if r.get("is_director"):
        return "director"
    if r.get("is_ten_pct"):
        return "ten_pct"
    return "other"


def classify_routine(rows: list[dict], years: int = 3) -> set[tuple[str, int]]:
    """Cohen-Malloy-Pomorski: an insider who trades in the same calendar month in each of the
    previous ``years`` years is a routine trader (e.g. scheduled purchases); such trades carry
    ~no information. Returns the (accession, idx) keys of routine transactions."""
    months: dict[str, dict[int, set[int]]] = defaultdict(lambda: defaultdict(set))
    for r in rows:
        if r["code"] in ("P", "S") and r.get("txn_date"):
            d = _d(r["txn_date"])
            months[r["owner_cik"] or r["owner_name"]][d.year].add(d.month)
    flagged: set[tuple[str, int]] = set()
    for r in rows:
        if r["code"] not in ("P", "S") or not r.get("txn_date"):
            continue
        d = _d(r["txn_date"])
        m = months[r["owner_cik"] or r["owner_name"]]
        if all(d.month in m.get(d.year - k, set()) for k in range(1, years + 1)):
            flagged.add((r["accession"], r["idx"]))
    return flagged


def insider_score(rows: list[dict], asof: date, cfg: InsiderCfg,
                  routine: set[tuple[str, int]] | None = None) -> float:
    """Score in [-1, 1] from the rows of ONE symbol. Only filings dated <= asof are used."""
    lo = asof - timedelta(days=cfg.lookback_days)
    groups: dict[tuple[str, str, str], dict] = {}
    for r in rows:
        fd = _d(r["filing_date"])
        if fd > asof or fd < lo:
            continue
        value = float(r.get("value") or 0.0)
        if value < cfg.min_value_usd:
            continue
        if r["code"] == "P" and r["acq_disp"] == "A":
            kind = "buy"
        elif r["code"] == "S" and r["acq_disp"] == "D" and (cfg.use_10b5_1_sells or not r.get("is_10b5_1")):
            kind = "sell"
        else:
            continue
        owner = r.get("owner_cik") or r.get("owner_name") or "?"
        g = groups.setdefault((kind, r["accession"], owner),
                              {"value": 0.0, "fd": fd, "role": role_of(r), "routine": True})
        g["value"] += value
        if not (routine and (r["accession"], r["idx"]) in routine):
            g["routine"] = False

    def strength(kind: str) -> float:
        total, owners = 0.0, set()
        for (k, _acc, owner), g in groups.items():
            if k != kind:
                continue
            decay = 0.5 ** ((asof - g["fd"]).days / cfg.half_life_days)
            mult = cfg.routine_multiplier if g["routine"] else (1.0 + cfg.opportunistic_bonus)
            total += cfg.role_weights.get(g["role"], 0.5) * mult * decay * math.log1p(g["value"] / cfg.buy_scale_usd)
            owners.add(owner)
        if not owners:
            return 0.0
        return total * min(1.0 + cfg.cluster_step * (len(owners) - 1), cfg.cluster_cap)

    score = math.tanh(cfg.tanh_scale * strength("buy")) - cfg.sell_weight * math.tanh(cfg.tanh_scale * strength("sell"))
    return max(-1.0, min(1.0, score))


# ----------------------------------------------------------------------------------
# institutions (13F)
# ----------------------------------------------------------------------------------
def institution_scores(rows: list[dict], cusip_map: dict[str, str], asof: date,
                       cfg: InstitutionCfg) -> dict[str, float]:
    """Net accumulation by the tracked funds between their two most recent PUBLISHED 13F periods."""
    by_filer: dict[str, dict[str, dict[str, dict]]] = defaultdict(lambda: defaultdict(dict))
    for r in rows:
        if _d(r["filing_date"]) <= asof:
            by_filer[r["filer_cik"]][r["period"]][r["cusip"]] = r
    acc: dict[str, float] = defaultdict(float)
    n_funds = 0
    for _cik, periods in by_filer.items():
        ps = sorted(periods)
        if len(ps) < 2:
            continue
        new, old = periods[ps[-1]], periods[ps[-2]]
        fdate = max(_d(r["filing_date"]) for r in new.values())
        age = (asof - fdate).days
        if age > cfg.lookback_days:
            continue
        decay = 0.5 ** (age / cfg.half_life_days)
        tot_new = sum(r["value"] for r in new.values()) or 1.0
        tot_old = sum(r["value"] for r in old.values()) or 1.0
        n_funds += 1
        for cusip in set(new) | set(old):
            sym = cusip_map.get(cusip)
            if not sym:
                continue
            sn = new[cusip]["shares"] if cusip in new else 0.0
            so = old[cusip]["shares"] if cusip in old else 0.0
            if sn + so <= 0:
                continue
            w = max(new[cusip]["value"] / tot_new if cusip in new else 0.0,
                    old[cusip]["value"] / tot_old if cusip in old else 0.0)
            if w < cfg.min_pos_pct:
                continue
            flow = (sn - so) / (sn + so)
            sig = math.sqrt(min(w, cfg.full_weight_pct) / cfg.full_weight_pct)
            acc[sym] += decay * flow * sig
    if n_funds == 0:
        return {}
    return {s: math.tanh(cfg.scale * v / n_funds) for s, v in acc.items()}


# ----------------------------------------------------------------------------------
# options
# ----------------------------------------------------------------------------------
@dataclass
class OptionQuote:
    underlying: str
    expiry: date
    strike: float
    right: str                 # "C" or "P"
    volume: float
    open_interest: float
    bid: float
    ask: float
    last: float
    underlying_price: float
    iv: float = 0.0            # implied volatility (0 = unknown)


@dataclass
class OptionsFlow:
    score: float = 0.0
    net_signed_premium: float = 0.0
    flagged_premium: float = 0.0
    call_volume: float = 0.0
    put_volume: float = 0.0
    n_flagged: int = 0
    flagged: list | None = None


def detect_unusual(chain: list[OptionQuote], asof: date, cfg: OptionsCfg,
                   hist_net: list[float] | None = None) -> OptionsFlow:
    """Flag contracts with unusually heavy, large-premium, near-the-money, short-dated trading and
    sign the premium by the likely aggressor (price vs mid). Direction is an ESTIMATE: snapshots do
    not say who initiated the trade, so unknown aggression gets a small bullish-for-calls /
    bearish-for-puts weight (``unknown_aggressor``)."""
    flow = OptionsFlow(flagged=[])
    for q in chain:
        nums = (q.volume, q.open_interest, q.bid, q.ask, q.last, q.strike, q.underlying_price)
        if not all(math.isfinite(x) for x in nums):
            continue                    # free feeds leave gaps (NaN); a gap must not poison the totals
        flow.call_volume += q.volume if q.right == "C" else 0.0
        flow.put_volume += q.volume if q.right == "P" else 0.0
        dte = (q.expiry - asof).days
        if dte < cfg.min_dte or dte > cfg.max_dte or q.underlying_price <= 0:
            continue
        if abs(q.strike / q.underlying_price - 1.0) > cfg.max_moneyness:
            continue
        if q.volume < cfg.min_volume or q.volume / max(q.open_interest, 1.0) < cfg.min_vol_oi:
            continue
        mid = (q.bid + q.ask) / 2.0 if q.bid > 0 and q.ask > 0 else q.last
        if mid <= 0:
            continue
        premium = q.volume * mid * 100.0
        if premium < cfg.min_premium_usd:
            continue
        if q.ask > q.bid > 0 and q.last > 0:
            half = (q.ask - q.bid) / 2.0
            agg = max(-1.0, min(1.0, (q.last - mid) / half)) if half > 0 else cfg.unknown_aggressor
        else:
            agg = cfg.unknown_aggressor
        sign = 1.0 if q.right == "C" else -1.0
        flow.net_signed_premium += premium * agg * sign
        flow.flagged_premium += premium
        flow.n_flagged += 1
        flow.flagged.append({"strike": q.strike, "expiry": str(q.expiry), "right": q.right,
                             "volume": q.volume, "oi": q.open_interest, "premium": round(premium),
                             "aggressor": round(agg, 2)})
    if flow.n_flagged >= cfg.min_flagged_contracts:
        scale = cfg.score_scale_usd
        if hist_net and len(hist_net) >= 10:
            mu = sum(hist_net) / len(hist_net)
            sd = math.sqrt(sum((x - mu) ** 2 for x in hist_net) / (len(hist_net) - 1))
            scale = max(scale, 2.0 * sd)
        flow.score = math.tanh(flow.net_signed_premium / scale)
    return flow


class OptionsProvider(Protocol):
    def chain(self, symbol: str, asof: date) -> list[OptionQuote]: ...


class CsvOptionsProvider:
    """Columns: asof,underlying,expiry,strike,right,volume,open_interest,bid,ask,last,underlying_price
    (export from any vendor: Polygon, Tradier, ORATS, CBOE DataShop, your broker ...)."""

    def __init__(self, path: str | Path):
        self.df = pd.read_csv(path, parse_dates=["asof", "expiry"])

    def chain(self, symbol: str, asof: date) -> list[OptionQuote]:
        d = self.df[(self.df["underlying"] == symbol) & (self.df["asof"] == pd.Timestamp(asof))]
        return [OptionQuote(r.underlying, r.expiry.date(), float(r.strike), str(r.right).upper()[0],
                            float(r.volume), float(r.open_interest), float(r.bid), float(r.ask),
                            float(r.last), float(r.underlying_price)) for r in d.itertuples()]


def _f(x) -> float:
    """float, with None / NaN / junk as 0 (Yahoo leaves volume and open interest empty on quiet contracts)."""
    try:
        v = float(x)
    except (TypeError, ValueError):
        return 0.0
    return v if math.isfinite(v) else 0.0


class YFinanceOptionsProvider:
    """Free but unofficial and rate-limited; fine for experiments, not for production."""

    def __init__(self, max_dte: int = 60):
        self.max_dte = max_dte

    def chain(self, symbol: str, asof: date) -> list[OptionQuote]:
        import yfinance as yf  # lazy

        t = yf.Ticker(symbol)
        px = float(t.fast_info["last_price"])
        out: list[OptionQuote] = []
        for exp in t.options:
            e = date.fromisoformat(exp)
            if (e - asof).days > self.max_dte:
                break
            oc = t.option_chain(exp)
            for right, df in (("C", oc.calls), ("P", oc.puts)):
                for r in df.itertuples():
                    out.append(OptionQuote(symbol, e, _f(r.strike), right, _f(r.volume), _f(r.openInterest),
                                           _f(r.bid), _f(r.ask), _f(r.lastPrice), px,
                                           _f(getattr(r, "impliedVolatility", 0.0))))
        return out


# ----------------------------------------------------------------------------------
# engine
# ----------------------------------------------------------------------------------
class OverlayEngine:
    """Collect (network) and score (pure, as-of) the three smart-money signals."""

    def __init__(self, cfg: Config, store: Store, edgar=None, options: OptionsProvider | None = None):
        self.cfg, self.store, self.edgar, self.options = cfg, store, edgar, options
        self._cusip: dict[str, str] | None = None
        self._cache: dict[tuple, dict[str, OverlayScore]] = {}

    # ---- collectors
    def refresh_insiders(self, symbols: list[str], since_days: int = 60) -> int:
        from .edgar import collect_form4

        if self.edgar is None:
            raise RuntimeError("EDGAR client not configured (general.sec_user_agent)")
        since = date.today() - timedelta(days=since_days)
        n = 0
        for s in symbols:
            try:
                n += collect_form4(self.edgar, self.store, s, since)
            except Exception as exc:  # noqa: BLE001
                log.warning("insider refresh %s failed: %s", s, exc)
        return n

    def refresh_institutions(self) -> int:
        from .edgar import OpenFigiMapper, collect_13f

        if self.edgar is None:
            raise RuntimeError("EDGAR client not configured")
        n = 0
        for cik in self.cfg.overlay.institution.tracked_ciks:
            try:
                n += collect_13f(self.edgar, self.store, cik)
            except Exception as exc:  # noqa: BLE001
                log.warning("13F refresh %s failed: %s", cik, exc)
        csv = self.cfg.overlay.institution.cusip_map_csv
        if csv and Path(csv).exists():
            df = pd.read_csv(csv)
            self.store.set_cusip_map(dict(zip(df["cusip"].astype(str).str.upper(), df["symbol"].astype(str))))
        known = self.store.cusip_map()
        missing = sorted({r["cusip"] for r in self.store.inst_rows("9999-12-31", [str(c) for c in
                          self.cfg.overlay.institution.tracked_ciks])} - set(known))
        if missing and not csv:
            self.store.set_cusip_map(OpenFigiMapper().map(missing[:500]))
        self._cusip = None
        return n

    def refresh_options(self, symbols: list[str], asof: date) -> int:
        if self.options is None:
            return 0
        ocfg = self.cfg.overlay.options
        rows = []
        for s in symbols:
            try:
                hist = [r["net_signed_premium"] for r in self.store.options_history(s, asof.isoformat(), ocfg.history_days)]
                f = detect_unusual(self.options.chain(s, asof), asof, ocfg, hist)
            except Exception as exc:  # noqa: BLE001
                log.warning("options refresh %s failed: %s", s, exc)
                continue
            rows.append({"asof": asof.isoformat(), "symbol": s, "net_signed_premium": f.net_signed_premium,
                         "flagged_premium": f.flagged_premium, "call_volume": f.call_volume,
                         "put_volume": f.put_volume, "n_flagged": f.n_flagged, "score": f.score})
        return self.store.upsert_options_daily(rows)

    # ---- as-of scoring (no network)
    def scores(self, symbols: list[str], asof: date) -> dict[str, OverlayScore]:
        key = (tuple(symbols), asof)
        if key in self._cache:
            return self._cache[key]
        oc = self.cfg.overlay
        ins_rows = self.store.insider_rows(
            symbols, (asof - timedelta(days=365 * (oc.insider.routine_years + 1) + 30)).isoformat(), asof.isoformat())
        by_sym: dict[str, list[dict]] = defaultdict(list)
        for r in ins_rows:
            by_sym[r["symbol"]].append(r)
        routine = classify_routine(ins_rows, oc.insider.routine_years) if ins_rows else set()
        if self._cusip is None:
            self._cusip = self.store.cusip_map()
        inst = {}
        if oc.institution.tracked_ciks and self._cusip:
            inst = institution_scores(self.store.inst_rows(asof.isoformat(), [str(c) for c in oc.institution.tracked_ciks]),
                                      self._cusip, asof, oc.institution)
        out: dict[str, OverlayScore] = {}
        for s in symbols:
            ins = insider_score(by_sym.get(s, []), asof, oc.insider, routine) if s in by_sym else 0.0
            opt = self.store.options_score(s, asof.isoformat()) or 0.0
            ist = inst.get(s, 0.0)
            comb = oc.w_insider * ins + oc.w_options * opt + oc.w_institutional * ist
            out[s] = OverlayScore(max(-1.0, min(1.0, comb)), ins, opt, ist)
        if len(self._cache) > 64:
            self._cache.clear()
        self._cache[key] = out
        return out

    def overlay_fn(self, symbols: list[str]) -> Callable[[pd.Timestamp], dict[str, OverlayScore]]:
        """For backtests: score from whatever history is in the store (use ``edgar-backfill`` first)."""
        return lambda ts: self.scores(symbols, ts.date())
