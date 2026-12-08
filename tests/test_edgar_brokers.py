import json
import os
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from quantbot.brokers import AlpacaBroker, CcxtBroker, PaperBroker, make_broker
from quantbot.config import CostCfg, GeneralCfg, VenueCfg
from quantbot.edgar import (MIN_INTERVAL, EdgarClient, EdgarError, OpenFigiMapper, collect_13f, collect_form4)
from quantbot.models import Order, Side
from quantbot.store import Store

from .helpers import FakeResponse, FakeSession
from .test_smartmoney import FORM4, INFO_TABLE

UA = "Test Runner test@example.com"


def js(obj, status=200):
    return FakeResponse(status, text=json.dumps(obj))


def edgar_routes():
    sub = {"name": "Big Fund LP", "filings": {"recent": {
        "accessionNumber": ["0000012345-24-000001", "0000012345-24-000002", "0000012345-23-000009"],
        "form": ["4", "8-K", "13F-HR"],
        "filingDate": ["2024-06-12", "2024-06-01", "2024-05-10"],
        "reportDate": ["2024-06-10", "", "2024-03-31"],
        "primaryDocument": ["xslF345X05/form4.xml", "x.htm", "primary_doc.xml"]}}}
    return {
        ("GET", "company_tickers.json"): js({"0": {"cik_str": 12345, "ticker": "EXMP", "title": "Example"},
                                             "1": {"cik_str": 777, "ticker": "BRK-B", "title": "Berkshire"}}),
        ("GET", "CIK0000012345.json"): js(sub),
        ("GET", "000001234524000001/form4.xml"): FakeResponse(200, text=FORM4),
        ("GET", "000001234523000009/index.json"): js({"directory": {"item": [{"name": "primary_doc.xml"},
                                                                               {"name": "form13fInfoTable.xml"}]}}),
        ("GET", "000001234523000009/form13fInfoTable.xml"): FakeResponse(200, text=INFO_TABLE),
    }


class TestEdgarClient(unittest.TestCase):
    def setUp(self):
        p = mock.patch("quantbot.edgar.time.sleep")
        p.start()
        self.addCleanup(p.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def client(self, routes=None):
        sess = FakeSession(routes if routes is not None else edgar_routes())
        return EdgarClient(UA, Path(self.tmp.name) / "cache", session=sess, min_interval=0), sess

    def test_fair_access_rules(self):
        for bad in ("", "just-a-name", "Name Surname"):
            with self.assertRaises(ValueError):
                EdgarClient(bad, session=FakeSession({}))
        c, sess = self.client()
        self.assertIn("test@example.com", sess.headers["User-Agent"])
        self.assertLessEqual(1.0 / MIN_INTERVAL, 10.0, "default pacing must stay under the SEC limit of 10 requests/s")

    def test_ticker_lookup_handles_class_share_punctuation(self):
        c, _ = self.client()
        self.assertEqual(c.cik_for("exmp"), 12345)
        self.assertEqual(c.cik_for("BRK.B"), 777)
        self.assertIsNone(c.cik_for("NOPE"))

    def test_filings_filter_and_form4_url_strips_the_xsl_folder(self):
        c, sess = self.client()
        f4 = c.filings(12345, ("4", "4/A"))
        self.assertEqual([f.accession for f in f4], ["0000012345-24-000001"])
        self.assertEqual(c.filings(12345, ("4",), since=date(2024, 7, 1)), [])
        self.assertIn("<ownershipDocument>", c.form4_xml(12345, f4[0]))
        self.assertTrue(any(u.endswith("/data/12345/000001234524000001/form4.xml") for _, u, _ in sess.calls))

    def test_collect_form4_stores_rows_and_is_idempotent(self):
        c, sess = self.client()
        store = Store(Path(self.tmp.name) / "q.sqlite")
        self.addCleanup(store.close)
        n = collect_form4(c, store, "EXMP", date(2024, 1, 1))
        self.assertEqual(n, 3)
        rows = store.insider_rows(["EXMP"], "2024-01-01", "2024-12-31")
        self.assertEqual({r["code"] for r in rows}, {"P", "A", "S"})
        calls = len(sess.calls)
        self.assertEqual(collect_form4(c, store, "EXMP", date(2024, 1, 1)), 0)
        self.assertFalse(any(u.endswith("form4.xml") for _, u, _ in sess.calls[calls:]),
                         "an accession that is already stored must not be downloaded again")
        self.assertEqual(collect_form4(c, store, "UNKNOWN", date(2024, 1, 1)), 0)

    def test_collect_13f(self):
        c, _ = self.client()
        store = Store(Path(self.tmp.name) / "q.sqlite")
        self.addCleanup(store.close)
        self.assertEqual(collect_13f(c, store, "12345"), 1)
        r = store.inst_rows("2024-12-31", ["12345"])[0]
        self.assertEqual((r["cusip"], r["period"], r["filing_date"], r["shares"]), ("AAA111", "2024-03-31", "2024-05-10", 900.0))

    def test_http_errors_and_retry(self):
        hits = {"n": 0}

        def flaky(_kw):
            hits["n"] += 1
            return FakeResponse(429) if hits["n"] == 1 else FakeResponse(200, text="ok")
        c, _ = self.client({("GET", "/flaky"): flaky, ("GET", "/forbidden"): FakeResponse(403), ("GET", "/down"): FakeResponse(503)})
        self.assertEqual(c._get("https://www.sec.gov/flaky"), "ok")
        self.assertEqual(hits["n"], 2)
        with self.assertRaises(EdgarError) as e:
            c._get("https://www.sec.gov/forbidden")
        self.assertIn("User-Agent", str(e.exception))
        with self.assertRaises(EdgarError):
            c._get("https://www.sec.gov/down")

    def test_cache_avoids_repeat_downloads(self):
        c, sess = self.client({("GET", "/doc"): FakeResponse(200, text="body")})
        c._get("https://www.sec.gov/doc", cache=True)
        c._get("https://www.sec.gov/doc", cache=True)
        self.assertEqual(len(sess.calls), 1)


class TestOpenFigi(unittest.TestCase):
    def test_mapping_handles_misses_and_http_errors(self):
        def resp(kw):
            jobs = json.loads(kw["data"])
            return js([{"data": [{"ticker": "exmp"}]} if j["idValue"] == "AAA111" else {"warning": "No identifier found."}
                       for j in jobs])
        m = OpenFigiMapper(session=FakeSession({("POST", "/v3/mapping"): resp}))
        m.pause = 0
        self.assertEqual(m.map(["AAA111", "ZZZ999"]), {"AAA111": "EXMP"})
        bad = OpenFigiMapper(session=FakeSession({("POST", "/v3/mapping"): FakeResponse(429)}))
        bad.pause = 0
        self.assertEqual(bad.map(["AAA111"]), {})


class TestAlpaca(unittest.TestCase):
    def setUp(self):
        p = mock.patch("quantbot.brokers.time.sleep")
        p.start()
        self.addCleanup(p.stop)

    def broker(self, routes, **kw):
        sess = FakeSession(routes)
        return AlpacaBroker("alp", "k", "s", session=sess, **kw), sess

    ACCOUNT = {"equity": "100000", "cash": "40000", "status": "ACTIVE", "trading_blocked": False,
               "shorting_enabled": True, "multiplier": "2"}

    def routes(self):
        return {("GET", "/v2/account"): FakeResponse(200, self.ACCOUNT),
                ("GET", "/v2/positions"): FakeResponse(200, [{"symbol": "AAA", "qty": "10", "side": "long"},
                                                              {"symbol": "BRK.B", "qty": "-5", "side": "short"}]),
                ("GET", "/v2/orders"): FakeResponse(200, [{"symbol": "AAA", "qty": "10", "filled_qty": "4", "side": "buy"},
                                                           {"symbol": "BBB", "qty": "3", "filled_qty": "0", "side": "sell"}]),
                ("POST", "/v2/orders"): FakeResponse(200, {"id": "oid", "status": "accepted", "filled_qty": "0"}),
                ("GET", "/v2/clock"): FakeResponse(200, {"is_open": True, "next_open": "x"})}

    def test_snapshot_signed_positions_pending_and_symbol_mapping(self):
        b, sess = self.broker(self.routes(), symbol_map={"BRK-B": "BRK.B"})
        s = b.snapshot()
        self.assertTrue(s.ok)
        self.assertEqual((s.equity, s.cash), (100_000.0, 40_000.0))
        self.assertEqual(s.positions, {"AAA": 10.0, "BRK-B": -5.0})
        self.assertEqual(s.pending, {"AAA": 6.0, "BBB": -3.0})
        self.assertTrue(b.is_paper)
        self.assertTrue(all("paper-api" in u or "data.alpaca" in u for _, u, _ in sess.calls))
        self.assertEqual(sess.headers["APCA-API-KEY-ID"], "k")

    def test_live_endpoint_only_when_paper_false(self):
        b, _ = self.broker(self.routes(), paper=False)
        self.assertFalse(b.is_paper)
        self.assertEqual(b.base, "https://api.alpaca.markets")

    def test_snapshot_failure_blocked_account_and_http_errors_are_not_ok(self):
        b, _ = self.broker({("GET", "/v2/account"): FakeResponse(500)})
        s = b.snapshot()
        self.assertFalse(s.ok)
        r = self.routes()
        r[("GET", "/v2/account")] = FakeResponse(200, dict(self.ACCOUNT, trading_blocked=True))
        b, _ = self.broker(r)
        self.assertFalse(b.snapshot().ok)

    def test_order_body(self):
        b, sess = self.broker(self.routes(), symbol_map={"BRK-B": "BRK.B"})
        res = b.submit(Order("alp", "BRK-B", Side.SELL, 12.5, client_id="qb123", ref_price=400.0))
        self.assertTrue(res.ok)
        body = [kw["json"] for m, u, kw in sess.calls if m == "POST"][0]
        self.assertEqual((body["symbol"], body["qty"], body["side"], body["type"], body["time_in_force"]),
                         ("BRK.B", "12.5", "sell", "market", "day"))
        self.assertEqual(body["client_order_id"], "qb123")
        b.submit(Order("alp", "AAA", Side.BUY, 10.0, order_type="limit", limit_price=99.123456))
        body = [kw["json"] for m, u, kw in sess.calls if m == "POST"][1]
        self.assertEqual((body["qty"], body["limit_price"]), ("10", "99.12"))

    def test_duplicate_client_order_id_counts_as_success_other_rejections_do_not(self):
        r = self.routes()
        r[("POST", "/v2/orders")] = FakeResponse(422, {}, text='{"message":"client_order_id must be unique"}')
        b, _ = self.broker(r)
        self.assertTrue(b.submit(Order("alp", "AAA", Side.BUY, 1.0, client_id="x")).ok)
        r[("POST", "/v2/orders")] = FakeResponse(403, {}, text="forbidden")
        b, _ = self.broker(r)
        res = b.submit(Order("alp", "AAA", Side.BUY, 1.0, client_id="x"))
        self.assertFalse(res.ok)
        r[("POST", "/v2/orders")] = FakeResponse(503, {}, text="unavailable")
        b, _ = self.broker(r)
        self.assertFalse(b.submit(Order("alp", "AAA", Side.BUY, 1.0)).ok)

    def test_latest_prices_and_diagnostics(self):
        r = self.routes()
        r[("GET", "/v2/stocks/trades/latest")] = FakeResponse(200, {"trades": {"AAA": {"p": 101.5}}})
        b, _ = self.broker(r)
        self.assertEqual(b.latest_prices(["AAA", "BBB"]), {"AAA": 101.5})
        d = " ".join(b.diagnostics())
        self.assertIn("shorting_enabled=True", d)


class FakeEx:
    def __init__(self, fail=False):
        self.created, self.margin, self.lev, self.cancelled, self.fail = [], [], [], [], fail

    def fetch_balance(self):
        if self.fail:
            raise RuntimeError("boom")
        return {"total": {"USDT": 1000.0}, "free": {"USDT": 800.0}}

    def fetch_positions(self):
        return [{"symbol": "BTC/USDT:USDT", "contracts": 2, "contractSize": 0.001, "side": "short", "unrealizedPnl": -5.0},
                {"symbol": "ETH/USDT:USDT", "contracts": 0, "contractSize": 0.01, "side": "long"}]

    def fetch_open_orders(self):
        return [{"symbol": "BTC/USDT:USDT", "remaining": 3, "side": "buy", "id": "1"}]

    def market(self, s):
        return {"contractSize": 0.001}

    def set_margin_mode(self, m, s):
        self.margin.append((m, s))
        raise RuntimeError("already set")      # exchanges raise when nothing changes: must be tolerated

    def set_leverage(self, lev, s):
        self.lev.append((lev, s))

    def amount_to_precision(self, s, a):
        return f"{a:.0f}"

    def create_order(self, symbol, typ, side, amount, price, params):
        self.created.append((symbol, typ, side, amount, price, params))
        return {"status": "open", "id": "9", "filled": 0, "average": None}

    def fetch_ticker(self, s):
        if s == "BAD":
            raise RuntimeError("no ticker")
        return {"last": 65_000.0}

    def cancel_order(self, oid, sym):
        self.cancelled.append(oid)


class TestCcxt(unittest.TestCase):
    def broker(self, ex=None, **kw):
        return CcxtBroker("perp", "binance", "k", "s", exchange=ex or FakeEx(), symbol_map={"BTC": "BTC/USDT:USDT"},
                          leverage=2, **kw), (ex or None)

    def test_snapshot_contract_size_signs_and_pending(self):
        b, _ = self.broker()
        s = b.snapshot()
        self.assertTrue(s.ok)
        self.assertAlmostEqual(s.positions["BTC"], -0.002)
        self.assertNotIn("ETH/USDT:USDT", s.positions)
        self.assertAlmostEqual(s.pending["BTC"], 0.003)
        self.assertEqual((s.equity, s.cash), (1000.0, 800.0))
        self.assertAlmostEqual(CcxtBroker("p", "x", "k", "s", exchange=FakeEx(), add_unrealized=True).snapshot().equity, 995.0)

    def test_failure_is_reported_not_raised(self):
        s = CcxtBroker("p", "x", "k", "s", exchange=FakeEx(fail=True)).snapshot()
        self.assertFalse(s.ok)

    def test_submit_converts_to_contracts_sets_params_and_tolerates_prepare_errors(self):
        ex = FakeEx()
        b = CcxtBroker("perp", "binance", "k", "s", exchange=ex, symbol_map={"BTC": "BTC/USDT:USDT"}, leverage=3)
        res = b.submit(Order("perp", "BTC", Side.SELL, 0.01, reduce_only=True, client_id="qb1"))
        self.assertTrue(res.ok)
        sym, typ, side, amount, price, params = ex.created[0]
        self.assertEqual((sym, typ, side, amount), ("BTC/USDT:USDT", "market", "sell", 10.0))   # 0.01 BTC / 0.001
        self.assertEqual(params, {"reduceOnly": True, "clientOrderId": "qb1"})
        self.assertEqual(ex.lev, [(3, "BTC/USDT:USDT")])
        b.submit(Order("perp", "BTC", Side.BUY, 0.01))
        self.assertEqual(len(ex.lev), 1, "margin/leverage are prepared once per symbol")
        self.assertEqual(ex.created[1][5], {})
        tiny = b.submit(Order("perp", "BTC", Side.BUY, 0.0001))
        self.assertFalse(tiny.ok)

    def test_prices_and_cancel(self):
        ex = FakeEx()
        b = CcxtBroker("perp", "binance", "k", "s", exchange=ex, symbol_map={"BTC": "BTC/USDT:USDT"})
        self.assertEqual(b.latest_prices(["BTC"]), {"BTC": 65_000.0})
        self.assertEqual(b.latest_prices(["BAD"]), {})
        self.assertEqual(b.cancel_all(), 1)

    def test_sandbox_flag_decides_is_paper(self):
        self.assertTrue(CcxtBroker("p", "x", "k", "s", sandbox=True, exchange=FakeEx()).is_paper)
        self.assertFalse(CcxtBroker("p", "x", "k", "s", sandbox=False, exchange=FakeEx()).is_paper)


class TestMakeBroker(unittest.TestCase):
    G = GeneralCfg(initial_equity=100_000.0)

    def test_paper_default_capital_follows_weight(self):
        b = make_broker(VenueCfg(name="a", weight=0.25), self.G, CostCfg())
        self.assertIsInstance(b, PaperBroker)
        self.assertEqual(b.snapshot().equity, 25_000.0)
        b = make_broker(VenueCfg(name="a", weight=0.25, params={"initial_cash": 5000}), self.G, CostCfg())
        self.assertEqual(b.snapshot().equity, 5_000.0)

    def test_credentials_only_from_environment(self):
        v = VenueCfg(name="my-alpaca", kind="alpaca")
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(RuntimeError) as e:
                make_broker(v, self.G, CostCfg())
            self.assertIn("MY_ALPACA_API_KEY", str(e.exception))
        with mock.patch.dict(os.environ, {"MY_ALPACA_API_KEY": "k", "MY_ALPACA_API_SECRET": "s"}, clear=True):
            b = make_broker(v, self.G, CostCfg())
            self.assertIsInstance(b, AlpacaBroker)
            self.assertTrue(b.is_paper, "alpaca defaults to the paper endpoint")
            live = make_broker(VenueCfg(name="my-alpaca", kind="alpaca", params={"paper": False}), self.G, CostCfg())
            self.assertFalse(live.is_paper)
        with mock.patch.dict(os.environ, {"X_K": "k", "X_S": "s"}, clear=True):
            b = make_broker(VenueCfg(name="v", kind="alpaca", params={"key_env": "X_K", "secret_env": "X_S"}), self.G, CostCfg())
            self.assertIsInstance(b, AlpacaBroker)

    def test_unknown_kind_is_rejected(self):
        with mock.patch.dict(os.environ, {"V_API_KEY": "k", "V_API_SECRET": "s"}, clear=True):
            with self.assertRaises(ValueError):
                make_broker(VenueCfg(name="v", kind="nope"), self.G, CostCfg())


class TestPaperBroker(unittest.TestCase):
    def test_round_trip_costs_and_shorting(self):
        b = PaperBroker("p", 100_000.0, CostCfg(commission_bps=1, slippage_bps=5), max_leverage=2.0)
        b.set_prices({"AAA": 100.0})
        r = b.submit(Order("p", "AAA", Side.SELL, 100.0, ref_price=100.0))
        self.assertTrue(r.ok)
        self.assertAlmostEqual(b.snapshot().positions["AAA"], -100.0)
        c = b.submit(Order("p", "AAA", Side.BUY, 100.0, reduce_only=True, ref_price=100.0))
        self.assertTrue(c.ok)
        self.assertEqual(b.snapshot().positions, {})
        # flat round trip at an unchanged price loses exactly slippage + commission on both legs
        expected_cost = 2 * 100 * 100.0 * (5e-4 + 1e-4)
        self.assertAlmostEqual(100_000.0 - b.snapshot().equity, expected_cost, delta=0.5)

    def test_reduce_only_leverage_and_persistence(self):
        with tempfile.TemporaryDirectory() as tmp:
            st = Store(Path(tmp) / "q.sqlite")
            self.addCleanup(st.close)
            b = PaperBroker("p", 10_000.0, CostCfg(), max_leverage=1.0, store=st)
            b.set_prices({"AAA": 100.0})
            self.assertFalse(b.submit(Order("p", "AAA", Side.BUY, 200.0, ref_price=100.0)).ok, "20k on 10k equity at 1x")
            self.assertFalse(b.submit(Order("p", "AAA", Side.BUY, 1.0, reduce_only=True, ref_price=100.0)).ok)
            self.assertTrue(b.submit(Order("p", "AAA", Side.BUY, 50.0, ref_price=100.0)).ok)
            b.save()
            again = PaperBroker("p", 999.0, CostCfg(), store=st)
            self.assertEqual(again.snapshot().positions, {"AAA": 50.0})
            self.assertAlmostEqual(again.snapshot().equity, b.snapshot().equity)


if __name__ == "__main__":
    unittest.main()
