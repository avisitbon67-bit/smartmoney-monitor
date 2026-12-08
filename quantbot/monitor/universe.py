"""Default monitoring universe: the 11 GICS sectors x 15 large US-listed companies.

The lists are a snapshot of the largest companies by market cap (approximate, mid-2026). Market caps
move, so run ``python3 -m quantbot.monitor refresh-universe`` (needs yfinance) to re-rank each sector
from a wider candidate pool, or edit ``[universe]`` in monitor.toml. Only US domestic filers are
listed: foreign private issuers do not file Form 4 or 10-Q.
"""
from __future__ import annotations

SECTOR_NAMES_HE = {
    "technology": "טכנולוגיה",
    "communication": "תקשורת",
    "consumer_discretionary": "צריכה מחזורית",
    "consumer_staples": "צריכה בסיסית",
    "energy": "אנרגיה",
    "financials": "פיננסים",
    "health_care": "בריאות",
    "industrials": "תעשייה",
    "materials": "חומרים",
    "real_estate": "נדל\"ן",
    "utilities": "תשתיות",
}

DEFAULT_UNIVERSE: dict[str, list[str]] = {
    "technology": ["NVDA", "MSFT", "AAPL", "AVGO", "ORCL", "PLTR", "AMD", "MU", "CSCO", "IBM",
                   "CRM", "AMAT", "LRCX", "INTU", "QCOM"],
    "communication": ["GOOGL", "META", "NFLX", "TMUS", "DIS", "T", "VZ", "CMCSA", "CHTR", "EA",
                      "TTWO", "WBD", "RBLX", "LYV", "OMC"],
    "consumer_discretionary": ["AMZN", "TSLA", "HD", "MCD", "BKNG", "TJX", "LOW", "SBUX", "NKE", "ABNB",
                               "ORLY", "DASH", "MAR", "GM", "HLT"],
    "consumer_staples": ["WMT", "COST", "PG", "KO", "PEP", "PM", "MO", "MDLZ", "CL", "MNST",
                         "TGT", "KMB", "KDP", "KR", "GIS"],
    "energy": ["XOM", "CVX", "COP", "WMB", "EOG", "KMI", "OKE", "SLB", "MPC", "PSX",
               "LNG", "VLO", "BKR", "OXY", "FANG"],
    "financials": ["BRK-B", "JPM", "V", "MA", "BAC", "WFC", "GS", "MS", "AXP", "C",
                   "SCHW", "BLK", "SPGI", "PGR", "COF"],
    "health_care": ["LLY", "JNJ", "ABBV", "UNH", "MRK", "ABT", "TMO", "ISRG", "AMGN", "BSX",
                    "PFE", "GILD", "DHR", "SYK", "VRTX"],
    "industrials": ["GE", "CAT", "RTX", "UBER", "HON", "BA", "UNP", "ETN", "DE", "LMT",
                    "GEV", "ADP", "PH", "TT", "WM"],
    "materials": ["LIN", "SHW", "NEM", "ECL", "APD", "FCX", "CTVA", "MLM", "VMC", "NUE",
                  "DD", "PPG", "IP", "DOW", "IFF"],
    "real_estate": ["PLD", "AMT", "WELL", "EQIX", "SPG", "O", "PSA", "DLR", "CCI", "CBRE",
                    "VICI", "EXR", "AVB", "IRM", "VTR"],
    "utilities": ["NEE", "SO", "DUK", "CEG", "VST", "AEP", "SRE", "D", "EXC", "XEL",
                  "PEG", "ETR", "ED", "PCG", "WEC"],
}

# Wider pools for refresh-universe (re-ranked by market cap, top N kept).
EXTRA_CANDIDATES: dict[str, list[str]] = {
    "technology": ["ACN", "ADBE", "TXN", "NOW", "KLAC", "ADI", "ANET", "PANW", "CRWD", "APP", "INTC", "SNPS", "CDNS", "DELL"],
    "communication": ["CHTR", "FOXA", "NWSA", "TKO", "PINS", "SNAP", "MTCH", "IPG"],
    "consumer_discretionary": ["CMG", "AZO", "ROST", "F", "RCL", "YUM", "DHI", "LEN", "LULU", "EBAY"],
    "consumer_staples": ["KHC", "SYY", "HSY", "STZ", "ADM", "KVUE", "CHD", "EL", "DG", "DLTR"],
    "energy": ["HAL", "DVN", "TRGP", "EQT", "CTRA", "EXE"],
    "financials": ["CB", "MMC", "ICE", "CME", "PNC", "USB", "KKR", "BX", "APO", "AON", "MCO", "TRV", "AIG"],
    "health_care": ["MDT", "CVS", "ELV", "CI", "BMY", "ZTS", "HCA", "REGN", "MCK", "COR", "BDX", "IDXX"],
    "industrials": ["ITW", "GD", "NOC", "EMR", "CSX", "NSC", "FDX", "UPS", "MMM", "CTAS", "PWR", "TDG", "HWM"],
    "materials": ["CRH", "ALB", "LYB", "STLD", "BALL", "AMCR", "PKG", "MOS", "CF"],
    "real_estate": ["SBAC", "EQR", "MAA", "WY", "ARE", "INVH", "ESS", "KIM"],
    "utilities": ["PPL", "EIX", "AWK", "DTE", "AEE", "FE", "ES", "CNP", "NRG", "ATO"],
}


def all_symbols(universe: dict[str, list[str]]) -> list[str]:
    seen: list[str] = []
    for syms in universe.values():
        for s in syms:
            if s not in seen:
                seen.append(s)
    return seen


def sector_of(universe: dict[str, list[str]]) -> dict[str, str]:
    return {s: sec for sec, syms in universe.items() for s in syms}


def refresh_universe(universe: dict[str, list[str]], top_n: int = 15, cap_fn=None) -> dict[str, list[str]]:
    """Re-rank every sector by market cap. ``cap_fn(symbol) -> float | None`` (default: yfinance)."""
    if cap_fn is None:
        import yfinance as yf  # lazy, optional

        def cap_fn(sym: str):
            try:
                return float(yf.Ticker(sym).fast_info["market_cap"])
            except Exception:  # noqa: BLE001
                return None
    out: dict[str, list[str]] = {}
    for sec, syms in universe.items():
        pool = list(dict.fromkeys(syms + EXTRA_CANDIDATES.get(sec, [])))
        caps = {s: cap_fn(s) for s in pool}
        ranked = sorted((s for s in pool if caps.get(s)), key=lambda s: -caps[s])
        out[sec] = (ranked or syms)[:top_n]
    return out
