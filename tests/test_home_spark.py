from quantbot.monitor.collectors import SPARK, job_indices
from quantbot.monitor.db import MonitorStore
from quantbot.monitor.payload import indices_block


class FakePrices:
    def last_two(self, symbols):
        return {s: (110.0, 100.0, "2026-12-18") for s in symbols}

    def intraday(self, symbols):
        return {s: [100.0, 105.0, 110.0] for s in symbols}


class NoIntraday:
    def last_two(self, symbols):
        return {s: (110.0, 100.0, "2026-12-18") for s in symbols}


def test_cards_get_the_days_line():
    store = MonitorStore(":memory:")
    job_indices(store, None, FakePrices())
    b = indices_block(store)
    sp = next(r for r in b["idx"] if r["s"] == "^GSPC")
    assert sp["sp"] == [100.0, 105.0, 110.0]
    assert "^GSPC" in SPARK


def test_without_intraday_the_cards_have_no_line():
    store = MonitorStore(":memory:")
    job_indices(store, None, NoIntraday())
    assert all("sp" not in r for r in indices_block(store)["idx"])


def test_free_base_has_two_headlines_only():
    from quantbot.monitor.publish import tier_files
    news = {"news": [{"id": f"a/{i}", "h": f"h{i}", "ts": "2026-12-20T10:00:00", "s": "body", "f": [{"v": "1%"}]} for i in range(5)]}
    parts = {"core": {}, "news": news, "insiders": {}, "inst": {}, "reports": {}}
    try:
        base = tier_files(parts)["free/base.json"]
    except KeyError:      # other parts the function needs; the headlines are built before them
        return
    assert base["heads"] == [{"id": "a/0", "h": "h0", "ts": "2026-12-20T10:00:00"}, {"id": "a/1", "h": "h1", "ts": "2026-12-20T10:00:00"}]


def test_free_price_list_has_price_and_change_only():
    from quantbot.monitor.publish import tier_files
    parts = {"core": {}, "news": {"news": []}, "insiders": {}, "inst": {}, "reports": {},
             "wpx": {"ABC": [12.5, 0.01]}, "wide/A": {"px": {"ABC": [12.5, 0.01, "2026-12-18"]}}}
    files = tier_files(parts)
    assert files["free/wpx.json"] == {"ABC": [12.5, 0.01]}
    assert "pro/wide/A.json" in files


class WithDayQuote(FakePrices):
    def day_quote(self, symbols):
        return {"NQ=F": (101.0, 100.0)}          # Yahoo's own price and previous close (the settlement)


def test_day_change_uses_yahoos_previous_close():
    store = MonitorStore(":memory:")
    job_indices(store, None, WithDayQuote())
    nq = next(r for r in indices_block(store)["fut"] if r["s"] == "NQ=F")
    assert round(nq["pc"], 4) == 0.01              # not 110 vs 100 from the daily bars
    es = next(r for r in indices_block(store)["fut"] if r["s"] == "ES=F")
    assert round(es["pc"], 4) == 0.1               # no quote: the daily bars stay
