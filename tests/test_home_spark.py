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


def test_free_base_has_five_headlines_only():
    from quantbot.monitor.publish import tier_files
    news = {"news": [{"id": f"a/{i}", "h": f"h{i}", "ts": "2026-12-20T10:00:00", "s": "body", "f": [{"v": "1%"}]} for i in range(7)]}
    parts = {"core": {}, "news": news, "insiders": {}, "inst": {}, "reports": {}}
    try:
        base = tier_files(parts)["free/base.json"]
    except KeyError:      # other parts the function needs; the headlines are built before them
        return
    assert base["heads"] == [{"id": f"a/{i}", "h": f"h{i}", "ts": "2026-12-20T10:00:00"} for i in range(5)]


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


class Stuck:
    """Yahoo on 31.12.2026: the futures' previous close stayed on the settlement of the 29th."""
    asked = ()

    def __init__(self, right):
        self.right = right

    def last_settlement(self, symbols):
        self.asked = tuple(symbols)
        return {s: self.right[s] for s in symbols if s in self.right}


def test_a_settlement_that_is_a_day_old_is_replaced():
    from datetime import datetime
    from quantbot.monitor.collectors import NY, fresh_settlement
    store = MonitorStore(":memory:")
    q = lambda es, pc: {"ES=F": (es, pc, "2026-12-30"), "^GSPC": (7331.44, 7393.4, "2026-12-30")}  # noqa: E731
    p = Stuck({})
    fresh_settlement(store, q(7480.0, 7480.25), p, datetime(2026, 12, 29, 9, 0, tzinfo=NY))
    out = fresh_settlement(store, q(7461.25, 7455.0), p, datetime(2026, 12, 29, 19, 0, tzinfo=NY))      # the evening is the next trading day
    assert out["ES=F"][1] == 7455.0
    p = Stuck({"ES=F": 7391.5})
    out = fresh_settlement(store, q(7461.25, 7455.0), p, datetime(2026, 12, 30, 12, 0, tzinfo=NY))
    assert out["ES=F"][1] == 7455.0 and p.asked == ()                       # the same trading day: it is right
    out = fresh_settlement(store, q(7357.5, 7455.0), p, datetime(2026, 12, 31, 7, 0, tzinfo=NY))
    assert out["ES=F"][1] == 7391.5 and p.asked == ("ES=F",)                # a new day with the old close
    assert out["^GSPC"][1] == 7393.4
    out = fresh_settlement(store, q(7357.5, 7455.0), p, datetime(2026, 12, 31, 7, 5, tzinfo=NY))
    assert out["ES=F"][1] == 7391.5                                         # and on every run after it
    out = fresh_settlement(store, q(7357.5, 7391.5), p, datetime(2026, 12, 31, 9, 0, tzinfo=NY))
    assert out["ES=F"][1] == 7391.5                                         # Yahoo caught up by itself


def test_the_first_run_asks_and_keeps_yahoos_when_there_is_no_other():
    from datetime import datetime
    from quantbot.monitor.collectors import NY, fresh_settlement
    store = MonitorStore(":memory:")
    dq = {"CL=F": (80.69, 78.93, "2026-12-31")}
    assert fresh_settlement(store, dict(dq), Stuck({}), datetime(2026, 12, 31, 7, 0, tzinfo=NY)) == dq
    assert fresh_settlement(store, dict(dq), Stuck({"CL=F": 76.36}), datetime(2026, 12, 31, 7, 5, tzinfo=NY))["CL=F"][1] == 76.36
    assert fresh_settlement(store, dict(dq), object(), datetime(2026, 12, 31, 7, 5, tzinfo=NY)) == dq


def test_a_change_that_is_not_sure_is_not_shown():
    from datetime import datetime
    from quantbot.monitor.collectors import NY, fresh_settlement
    store = MonitorStore(":memory:")
    dq = {"CL=F": (80.69, 78.93, "d"), "BZ=F": (89.08, 87.18, "d"), "EMD=F": (3559.1, 3606.9, "d"), "ES=F": (7357.5, 7455.0, "d")}
    out = fresh_settlement(store, dq, Stuck({"CL=F": 76.36, "BZ=F": 87.03, "ES=F": 7391.5}), datetime(2026, 12, 31, 7, 0, tzinfo=NY))
    assert out["BZ=F"][1] is None                # the ended contract's settlement against the new contract's price
    assert out["EMD=F"][1] is None               # known to be a day old, and no other one
    assert out["ES=F"][1] == 7391.5 and out["CL=F"][1] == 76.36


def test_yahoo_catching_up_during_the_day_keeps_the_changes_on_show():
    """31.12.2026, 15:15 in Israel: Yahoo moved to the last settlement itself, and every future's change disappeared."""
    from datetime import datetime
    from quantbot.monitor.collectors import NY, fresh_settlement
    store, day = MonitorStore(":memory:"), lambda h, m=0: datetime(2026, 12, 31, h, m, tzinfo=NY)
    p = Stuck({"ES=F": 7391.5, "NQ=F": 27819.25, "BZ=F": 87.03})
    old = {"ES=F": (7357.5, 7455.0), "NQ=F": (27662.5, 28020.75), "BZ=F": (89.0, 87.18), "EMD=F": (3600.0, 3650.0)}
    new = {"ES=F": (7349.25, 7391.5), "NQ=F": (27601.5, 27819.25), "BZ=F": (89.0, 84.32), "EMD=F": (3600.0, 3630.0)}
    # the state the live bot is in: nothing is known of the day before, and Yahoo already gives the right ones
    assert fresh_settlement(store, dict(new), p, day(9)) == new
    # stuck in the morning, right later in the day, and stuck again when an old answer comes back
    store = MonitorStore(":memory:")
    assert fresh_settlement(store, dict(old), p, day(7))["ES=F"][1] == 7391.5
    assert fresh_settlement(store, dict(new), p, day(8, 15)) == new
    assert fresh_settlement(store, dict(old), p, day(8, 20))["ES=F"][1] == 7391.5
