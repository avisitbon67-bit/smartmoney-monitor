from quantbot.monitor.feargreed import fear_greed, label


class FakeStore:
    def __init__(self, frames):
        self.frames = frames

    def closes(self, symbols=None, since="0000"):
        return {s: f for s, f in self.frames.items() if not symbols or s in symbols}


def _frame(values):
    import pandas as pd
    idx = pd.bdate_range("2025-01-01", periods=len(values))
    return pd.DataFrame({"close": values}, index=idx)


def test_rising_market_low_vix_reads_greed():
    n = 400
    import math
    spy = _frame([100 * math.exp(0.00001 * i * i) for i in range(n)])      # gains that speed up
    vix = _frame([30 - i * 0.03 for i in range(n)])
    tlt = _frame([100.0] * n)
    hyg = _frame([80 * math.exp(0.000005 * i * i) for i in range(n)])
    lqd = _frame([95.0] * n)
    fg = fear_greed(FakeStore({"SPY": spy, "^VIX": vix, "TLT": tlt, "HYG": hyg, "LQD": lqd}),
                    {"all": {"bull": 3.0, "bear": 1.0}})
    assert fg["score"] >= 55 and fg["label"] in ("חמדנות", "חמדנות קיצונית")
    assert {p["k"] for p in fg["parts"]} >= {"momentum", "volatility", "junk", "safe_haven"}
    assert 0 <= fg["prev"] <= 100


def test_labels_and_empty():
    assert label(10) == "פחד קיצוני" and label(50) == "ניטרלי" and label(90) == "חמדנות קיצונית"
    assert fear_greed(FakeStore({}), {}) == {}


def test_putcall_from_collected_ratios():
    import pandas as pd
    from quantbot.monitor.feargreed import _putcall_score
    s = pd.Series([0.8] * 5, index=pd.bdate_range("2026-12-01", periods=5))
    assert _putcall_score(s).iloc[-1] == 100            # few puts = greed
    s = pd.Series([2.0] * 5, index=pd.bdate_range("2026-12-01", periods=5))
    assert _putcall_score(s).iloc[-1] == 0              # many puts = fear


def test_trial_scoring_runs_and_stays_in_range():
    import math
    from quantbot.monitor.feargreed import fear_greed_trial
    n = 400
    fr = {"SPY": _frame([100 * math.exp(0.00001 * i * i) for i in range(n)]),
          "^VIX": _frame([30 - i * 0.03 for i in range(n)]), "TLT": _frame([100.0 + (i % 7) for i in range(n)]),
          "HYG": _frame([80 + (i % 5) for i in range(n)]), "LQD": _frame([95.0 + (i % 3) for i in range(n)])}
    t = fear_greed_trial(FakeStore(fr))
    assert 0 <= t["score"] <= 100 and all(0 <= v <= 100 for v in t["parts"].values())
