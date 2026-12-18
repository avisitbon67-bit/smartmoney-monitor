"""Default monitoring universe: every S&P 500 and Nasdaq-100 company (US domestic filers), by GICS sector.

Each sector starts with its 15 largest companies (approximate, mid-2026), which the overview's per-sector
views lead with; the rest of the index members follow. Constituents as of December 2026; tickers SEC and Yahoo no longer list (acquired or
renamed) are left out. Market caps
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
    "technology": [
        "NVDA", "MSFT", "AAPL", "AVGO", "ORCL", "PLTR", "AMD", "MU", "CSCO", "IBM", "CRM", "AMAT",
        "LRCX", "INTU", "QCOM", "ACN", "ADBE", "AKAM", "APH", "ADI", "APP", "ANET", "ADSK", "CDNS",
        "CDW", "CIEN", "CTSH", "COHR", "GLW", "CRWD", "DDOG", "DELL", "FFIV", "FICO", "FSLR", "FLEX",
        "FTNT", "IT", "GEN", "GDDY", "HPE", "HPQ", "INTC", "JBL", "KEYS", "KLAC", "LITE", "MRVL",
        "MCHP", "MPWR", "MSI", "NTAP", "NXPI", "ON", "PANW", "PTC", "Q", "ROP", "SNDK", "STX",
        "NOW", "SWKS", "SMCI", "SNPS", "TEL", "TDY", "TER", "TXN", "TRMB", "TYL", "VRSN", "WDC",
        "WDAY", "ZBRA", "ALAB", "CRWV", "MSTR", "NBIS",
    ],
    "communication": [
        "GOOGL", "META", "NFLX", "TMUS", "DIS", "T", "VZ", "CMCSA", "CHTR", "TKO", "TTWO", "FOXA",
        "RBLX", "LYV", "OMC", "ECHO", "NWSA", "TTD", 
    ],
    "consumer_discretionary": [
        "AMZN", "TSLA", "HD", "MCD", "BKNG", "TJX", "LOW", "SBUX", "NKE", "ABNB", "ORLY", "DASH",
        "MAR", "GM", "HLT", "APTV", "AZO", "BBY", "CCL", "CVNA", "CMG", "DRI", "DECK", "DPZ",
        "DHI", "EBAY", "EXPE", "F", "GRMN", "GPC", "HAS", "LVS", "LEN", "LULU", "MGM", "NCLH",
        "NVR", "PHM", "RL", "ROST", "RCL", "TPR", "TSCO", "ULTA", "WSM", "WYNN", "YUM", "MELI",
    ],
    "consumer_staples": [
        "WMT", "COST", "PG", "KO", "PEP", "PM", "MO", "MDLZ", "CL", "MNST", "TGT", "KMB",
        "KDP", "KR", "GIS", "ADM", "BF-B", "BG", "CASY", "CHD", "CLX", "STZ", "DG", "DLTR",
        "EL", "HSY", "HRL", "KHC", "MKC", "TAP", "SJM", "SYY", "TSN",
    ],
    "energy": [
        "XOM", "CVX", "COP", "WMB", "EOG", "KMI", "OKE", "SLB", "MPC", "PSX", "LNG", "VLO",
        "BKR", "OXY", "FANG", "APA", "DVN", "EQT", "EXE", "HAL", "TRGP", "TPL",
    ],
    "financials": [
        "BRK-B", "JPM", "V", "MA", "BAC", "WFC", "GS", "MS", "AXP", "C", "SCHW", "BLK",
        "SPGI", "PGR", "COF", "AFL", "ALL", "AIG", "AMP", "AON", "APO", "ACGL", "ARES", "AJG",
        "AIZ", "BX", "XYZ", "BNY", "BRO", "CBOE", "CB", "CINF", "CFG", "CME", "COIN", "CPAY",
        "ERIE", "EG", "FDS", "FIS", "FITB", "FISV", "BEN", "GPN", "GL", "HIG", "HBAN", "IBKR",
        "ICE", "IVZ", "JKHY", "KEY", "KKR", "L", "MTB", "MRSH", "MET", "MCO", "MSCI", "NDAQ",
        "NTRS", "PYPL", "PNC", "PFG", "PRU", "RJF", "RF", "HOOD", "STT", "SYF", "TROW", "TRV",
        "TFC", "USB", "WRB", "WTW",
    ],
    "health_care": [
        "LLY", "JNJ", "ABBV", "UNH", "MRK", "ABT", "TMO", "ISRG", "AMGN", "BSX", "PFE", "GILD",
        "DHR", "SYK", "VRTX", "A", "ALGN", "BAX", "BDX", "BIIB", "BMY", "CAH", "COR",
        "CNC", "CRL", "CI", "COO", "CVS", "DVA", "DXCM", "EW", "ELV", "GEHC", "HCA", "HSIC",
        "HUM", "IDXX", "INCY", "PODD", "IQV", "LH", "MCK", "MDT", "MTD", "MRNA", "DGX", "REGN",
        "RMD", "RVTY", "SOLV", "STE", "UHS", "VEEV", "VTRS", "WAT", "WST", "ZBH", "ZTS", "ALNY",
    ],
    "industrials": [
        "GE", "CAT", "RTX", "UBER", "HON", "BA", "UNP", "ETN", "DE", "LMT", "GEV", "ADP",
        "PH", "TT", "WM", "MMM", "AOS", "ALLE", "AME", "AXON", "BR", "BLDR", "CHRW", "CARR",
        "CTAS", "FIX", "CPRT", "CSX", "CMI", "DAL", "DOV", "EME", "EMR", "EFX", "EXPD", "FAST",
        "FDX", "FDXF", "FTV", "GNRC", "GD", "HONA", "HWM", "HUBB", "HII", "IEX", "ITW", "IR",
        "JBHT", "J", "JCI", "LHX", "LDOS", "LII", "MAS", "NDSN", "NSC", "NOC", "ODFL", "OTIS",
        "PCAR", "PAYX", "PNR", "PWR", "RSG", "ROK", "ROL", "SNA", "LUV", "SWK", "TXT", "TDG",
        "UAL", "UPS", "URI", "VLTO", "VRSK", "VRT", "GWW", "WAB", "XYL", "RKLB",
    ],
    "materials": [
        "LIN", "SHW", "NEM", "ECL", "APD", "FCX", "CTVA", "MLM", "VMC", "NUE", "DD", "PPG",
        "IP", "DOW", "IFF", "ALB", "AMCR", "AVY", "BALL", "CF", "CRH", "LYB", "MOS", "PKG",
        "SW", "STLD",
    ],
    "real_estate": [
        "PLD", "AMT", "WELL", "EQIX", "SPG", "O", "PSA", "DLR", "CCI", "CBRE", "VICI", "EXR",
        "SBAC", "IRM", "VTR", "ARE", "BXP", "CPT", "CSGP", "ESS", "FRT", "DOC",
        "HST", "INVH", "KIM", "MAA", "REG", "UDR", "WY",
    ],
    "utilities": [
        "NEE", "SO", "DUK", "CEG", "VST", "AEP", "SRE", "D", "EXC", "XEL", "PEG", "ETR",
        "ED", "PCG", "WEC", "LNT", "AEE", "AWK", "ATO", "CNP", "CMS", "DTE", "EIX",
        "EVRG", "ES", "FE", "NI", "NRG", "PNW", "PPL",
    ],
}

# Wider pools for refresh-universe (re-ranked by market cap, top N kept).
EXTRA_CANDIDATES: dict[str, list[str]] = {
    "technology": ["ACN", "ADBE", "TXN", "NOW", "KLAC", "ADI", "ANET", "PANW", "CRWD", "APP", "INTC", "SNPS", "CDNS", "DELL"],
    "communication": ["EA", "WBD", "NWSA", "PINS", "SNAP", "MTCH", "IPG"],
    "consumer_discretionary": ["CMG", "AZO", "ROST", "F", "RCL", "YUM", "DHI", "LEN", "LULU", "EBAY"],
    "consumer_staples": ["KHC", "SYY", "HSY", "STZ", "ADM", "KVUE", "CHD", "EL", "DG", "DLTR"],
    "energy": ["HAL", "DVN", "TRGP", "EQT", "CTRA", "EXE"],
    "financials": ["CB", "MMC", "ICE", "CME", "PNC", "USB", "KKR", "BX", "APO", "AON", "MCO", "TRV", "AIG"],
    "health_care": ["MDT", "CVS", "ELV", "CI", "BMY", "ZTS", "HCA", "REGN", "MCK", "COR", "BDX", "IDXX"],
    "industrials": ["ITW", "GD", "NOC", "EMR", "CSX", "NSC", "FDX", "UPS", "MMM", "CTAS", "PWR", "TDG", "HWM"],
    "materials": ["CRH", "ALB", "LYB", "STLD", "BALL", "AMCR", "PKG", "MOS", "CF"],
    "real_estate": ["EQR", "AVB", "MAA", "WY", "ARE", "INVH", "ESS", "KIM"],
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
