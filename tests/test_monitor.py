"""Offline tests for the SmartMoney monitor (fake SEC, fake options provider, local HTTP server)."""
from __future__ import annotations

import contextlib
import io
import json
import os
from unittest import mock
import tempfile
import threading
import unittest
import urllib.request
from datetime import date, datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path

from quantbot.edgar import EdgarClient
from quantbot.monitor import collectors as C
from quantbot.monitor.config import MonitorConfig, load_monitor_config
from quantbot.monitor.db import MonitorStore
from quantbot.monitor.demo import build_demo
from quantbot.monitor.parsing import (classify_report, fund_changes, match_cusips, norm_name, parse_schedule13,
                                      quarterly_series, yoy)
from quantbot.monitor.payload import build_payload
from quantbot.monitor.server import Scheduler, make_handler, render_html
from quantbot.monitor.universe import DEFAULT_UNIVERSE, all_symbols, refresh_universe
from quantbot.smartmoney import OptionQuote

from .helpers import FakeResponse, FakeSession
from .test_smartmoney import FORM4

TODAY = date.today()
D = lambda n: (TODAY - timedelta(days=n)).isoformat()  # noqa: E731


def js(obj):
    return FakeResponse(200, text=json.dumps(obj))


SCHED13G = """<?xml version="1.0"?>
<edgarSubmission xmlns="http://www.sec.gov/edgar/schedule13g">
 <formData><coverPageHeader><securitiesClassTitle>Common</securitiesClassTitle></coverPageHeader>
  <coverPageHeaderReportingPersonDetails><reportingPersonName>Big Holder LLC</reportingPersonName>
   <reportingPersonBeneficiallyOwnedAggregateNumberOfShares>1,250,000</reportingPersonBeneficiallyOwnedAggregateNumberOfShares>
   <classPercent>6.4</classPercent></coverPageHeaderReportingPersonDetails></formData>
</edgarSubmission>"""


def facts(rows):
    return {"units": {"USD": [{"start": s, "end": e, "val": v, "filed": f, "form": "10-Q"} for s, e, v, f in rows]}}


REV = facts([("2024-01-01", "2024-03-31", 80, "2024-05-01"), ("2024-04-01", "2024-06-30", 85, "2024-08-01"),
             ("2024-07-01", "2024-09-30", 85, "2024-11-01"), ("2024-01-01", "2024-09-30", 250, "2024-11-01"),
             ("2024-01-01", "2024-12-31", 340, "2025-02-01"),
             ("2025-01-01", "2025-03-31", 90, "2025-05-01"), ("2025-04-01", "2025-06-30", 100, "2025-08-01"),
             ("2025-07-01", "2025-09-30", 100, "2025-11-01"), ("2025-01-01", "2025-09-30", 290, "2025-11-01"),
             ("2025-01-01", "2025-12-31", 400, "2026-02-01"),
             ("2025-07-01", "2025-09-30", 101, "2026-11-01")])   # later restatement wins


def info_table(rows):
    body = "".join(f"<infoTable><nameOfIssuer>{n}</nameOfIssuer><cusip>{c}</cusip><value>{v}</value>"
                   f"<shrsOrPrnAmt><sshPrnamt>{s}</sshPrnamt><sshPrnamtType>SH</sshPrnamtType></shrsOrPrnAmt></infoTable>"
                   for n, c, v, s in rows)
    return f'<?xml version="1.0"?><informationTable>{body}</informationTable>'


def routes():
    issuer = {"name": "EXAMPLE CORP", "filings": {"recent": {
        "accessionNumber": ["0000012345-26-000001", "0000012345-26-000002", "0000012345-26-000003",
                            "0000012345-26-000004", "0000012345-26-000005"],
        "form": ["4", "SCHEDULE 13G", "10-Q", "8-K", "8-K"],
        "filingDate": [D(5), D(10), D(3), D(4), D(2)],
        "reportDate": ["", "", D(40), "", ""],
        "items": ["", "", "", "2.02,9.01", "5.02"],
        "primaryDocument": ["xslF345X05/form4.xml", "xslSCHEDULE_13G_X01/primary_doc.xml", "q.htm", "ex.htm", "y.htm"]}}}
    fund = {"name": "BIG FUND LP", "filings": {"recent": {
        "accessionNumber": ["0000000999-26-000002", "0000000999-26-000001"], "form": ["13F-HR", "13F-HR"],
        "filingDate": [D(20), D(110)], "reportDate": ["2026-09-30", "2026-06-30"],
        "primaryDocument": ["primary_doc.xml", "primary_doc.xml"]}}}
    r = {
        ("GET", "company_tickers.json"): js({"0": {"cik_str": 12345, "ticker": "EXMP", "title": "Example Corp"}}),
        ("GET", "CIK0000012345.json"): js(issuer),
        ("GET", "CIK0000000999.json"): js(fund),
        ("GET", "000001234526000001/form4.xml"): FakeResponse(200, text=FORM4),
        ("GET", "000001234526000002/primary_doc.xml"): FakeResponse(200, text=SCHED13G),
        ("GET", "us-gaap/RevenueFromContractWithCustomerExcludingAssessedTax.json"): js(REV),
    }
    for acc, shares in (("000000099926000002", 3000), ("000000099926000001", 1000)):
        r[("GET", f"{acc}/index.json")] = js({"directory": {"item": [{"name": "primary_doc.xml"}, {"name": "infotable.xml"}]}})
        r[("GET", f"{acc}/infotable.xml")] = FakeResponse(200, text=info_table(
            [("EXAMPLE CORP", "EX0001", shares * 50, shares), ("UNRELATED INC", "UN0001", 10, 10)]))
    return r


class FakeOptions:
    def chain(self, symbol, asof):
        e = asof + timedelta(days=20)
        return [OptionQuote(symbol, e, 100, "C", 5000, 500, 2.0, 2.2, 2.2, 100.0),
                OptionQuote(symbol, e, 105, "C", 4000, 300, 1.0, 1.2, 1.2, 100.0),
                OptionQuote(symbol, e, 90, "P", 10, 5000, 0.5, 0.6, 0.55, 100.0)]


class FakePrices:
    """Deterministic bars: EXMP trends up, ETFs/SPY flat-ish, VIX ~15."""

    def __init__(self, days: int = 320):
        self.days = days

    def fetch(self, symbols, period):
        import numpy as np
        import pandas as pd
        idx = pd.bdate_range(end=pd.Timestamp(TODAY) - pd.Timedelta(days=1), periods=self.days)
        out = {}
        for k, s in enumerate(symbols):
            drift = 0.002 if s == "EXMP" else 0.0003
            c = 100 * np.exp(np.cumsum(np.full(len(idx), drift) + 0.001 * np.sin(np.arange(len(idx)) + k)))
            if s == "^VIX":
                c = np.full(len(idx), 15.0)
            out[s] = pd.DataFrame({"open": c, "high": c * 1.01, "low": c * 0.99, "close": c, "volume": 1e6}, index=idx)
        return out

    def calendar(self, symbol):
        return (TODAY + timedelta(days=10)).isoformat()

    def quotes(self, symbols):
        return {s: (110.0, f"{TODAY.isoformat()}T15:55:00-05:00") for s in symbols}


def make_cfg(tmp: Path) -> MonitorConfig:
    cfg = MonitorConfig(sec_user_agent="Test test@example.com", db_path=str(tmp / "m.sqlite"), cache_dir=str(tmp / "cache"))
    cfg.universe = {"technology": ["EXMP"]}
    cfg.funds = {"999": "Big Fund"}
    cfg.alerts.fund_min_value_usd = 1
    cfg.alerts.options_premium_usd = 100_000
    return cfg


class TestParsing(unittest.TestCase):
    def test_default_universe_is_sp500_and_nasdaq100_by_sector(self):
        self.assertEqual(len(DEFAULT_UNIVERSE), 11)
        syms = all_symbols(DEFAULT_UNIVERSE)
        self.assertEqual(len(syms), len(set(syms)))                       # each company once
        self.assertGreaterEqual(len(syms), 500)
        for s in ("NVDA", "TSLA", "JPM", "XOM", "MELI", "RKLB", "BRK-B"):
            self.assertIn(s, syms)
        for s in ("ASML", "ARM", "PDD", "GOOG"):                          # foreign filers, second share classes
            self.assertNotIn(s, syms)

    def test_rotation_resumes_where_the_last_run_stopped(self):
        from quantbot.monitor.collectors import _rotation
        st = MonitorStore(":memory:")
        items = list(range(10))
        first = list(_rotation(st, "t", items, budget_s=-1))               # budget spent: one item per run
        second = list(_rotation(st, "t", items, budget_s=-1))
        self.assertEqual((first, second), ([0], [1]))
        self.assertEqual(list(_rotation(st, "t", items, budget_s=60)), [2, 3, 4, 5, 6, 7, 8, 9, 0, 1])

    def test_refresh_universe_ranks_by_cap_and_keeps_list_on_failure(self):
        caps = {"AAA": 1, "BBB": 5, "CCC": 3}
        out = refresh_universe({"technology": ["AAA", "BBB", "CCC"]}, top_n=2, cap_fn=caps.get)
        self.assertEqual(out["technology"], ["BBB", "CCC"])
        self.assertEqual(refresh_universe({"x": ["A", "B"]}, cap_fn=lambda s: None)["x"], ["A", "B"])

    def test_quarters_q4_derivation_restatement_and_yoy(self):
        s = quarterly_series(REV["units"]["USD"])
        self.assertEqual(s["2025-12-31"]["value"], 110)       # 400 - 290
        self.assertTrue(s["2025-12-31"]["derived"])
        self.assertEqual(s["2024-12-31"]["value"], 90)
        self.assertEqual(s["2025-09-30"]["value"], 101)       # restated value, latest filing wins
        self.assertAlmostEqual(yoy(s, "2025-12-31"), 110 / 90 - 1)
        self.assertIsNone(yoy(s, "2024-03-31"))

    def test_classify_reports(self):
        self.assertEqual(classify_report("10-Q", ""), "quarterly")
        self.assertEqual(classify_report("10-K/A", ""), "annual")
        self.assertEqual(classify_report("8-K", "2.02,9.01"), "earnings")
        self.assertIsNone(classify_report("8-K", "5.02,9.01"))
        self.assertIsNone(classify_report("8-K", "12.02"))

    def test_schedule13_parse_and_xxe_refusal(self):
        d = parse_schedule13(SCHED13G)
        self.assertEqual(d["holder"], "Big Holder LLC")
        self.assertAlmostEqual(d["pct"], 6.4)
        self.assertEqual(d["shares"], 1_250_000)
        with self.assertRaises(Exception):
            parse_schedule13('<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><x>&a;</x>')

    def test_name_matching(self):
        self.assertEqual(norm_name("Alphabet Inc. Class A"), "ALPHABET")
        m = match_cusips({"1": "APPLE INC", "2": "JOHNSON & JOHNSON", "3": "EXXON MOBIL CORP", "4": "APPLIED MATLS INC",
                          "5": "META PLATFORMS INC CL A", "6": "UNKNOWN THING"},
                         {"AAPL": "Apple Inc.", "JNJ": "JOHNSON & JOHNSON", "XOM": "EXXON MOBIL CORP",
                          "AMAT": "APPLIED MATERIALS INC", "META": "Meta Platforms, Inc."})
        self.assertEqual(m, {"1": "AAPL", "2": "JNJ", "3": "XOM", "5": "META"})   # truncated AMAT stays unmapped (CSV fix)

    def test_fund_change_kinds(self):
        base = {"filer_cik": "1", "filer_name": "F", "issuer": "x", "value": 1.0}
        rows = [dict(base, period="2026-06-30", filing_date="a", cusip=c, shares=s) for c, s in (("A", 100), ("B", 100), ("C", 100))]
        rows += [dict(base, period="2026-09-30", filing_date="b", cusip=c, shares=s) for c, s in (("A", 150), ("C", 100), ("D", 10))]
        ch = {r["symbol"]: r for r in fund_changes(rows, {"A": "AA", "B": "BB", "C": "CC", "D": "DD"})}
        self.assertEqual((ch["AA"]["kind"], ch["AA"]["change_pct"]), ("add", 0.5))
        self.assertEqual(ch["BB"]["kind"], "exit")
        self.assertEqual(ch["CC"]["kind"], "hold")
        self.assertEqual(ch["DD"]["kind"], "new")

    def test_config_file_and_unknown_keys(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "m.toml"
            p.write_text('sec_user_agent = "a a@b.c"\n[intervals]\ninsiders = 5\n[universe]\ntech = ["aapl"]\n[funds]\n"1" = "X"\n')
            cfg = load_monitor_config(p)
            self.assertEqual((cfg.intervals.insiders, cfg.universe, cfg.funds), (5, {"tech": ["AAPL"]}, {"1": "X"}))
            p.write_text('typo_key = 1\n')
            with self.assertRaises(ValueError):
                load_monitor_config(p)
        ex = Path(__file__).resolve().parents[1] / "monitor.example.toml"
        self.assertEqual(len(load_monitor_config(ex).funds), 15)


class TestEndToEnd(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = make_cfg(Path(self.tmp.name))
        self.session = FakeSession(routes())
        self.client = EdgarClient(self.cfg.sec_user_agent, cache_dir=self.cfg.cache_dir, session=self.session, min_interval=0)
        self.store = MonitorStore(self.cfg.db_path)
        self.sched = Scheduler(self.cfg, client=self.client, options_provider=FakeOptions(), price_provider=FakePrices())

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def run_all(self):
        for job in ("prices", "insiders", "holders", "funds_13f", "options", "reports"):
            self.sched.run_job(self.store, job, force=True)

    def test_all_jobs_fill_the_panel(self):
        self.run_all()
        jobs = {j["job"]: j for j in self.store.jobs()}
        self.assertTrue(all(j["ok"] for j in jobs.values()), jobs)
        p = build_payload(self.store, self.cfg)
        self.assertEqual(p["companies"]["EXMP"]["cik"], 12345)
        self.assertTrue(any(r["code"] == "P" for r in p["insiders"]))
        self.assertEqual(p["holders"][0]["holder"], "Big Holder LLC")
        self.assertIn("-index.htm", p["holders"][0]["url"])
        self.assertEqual(sorted(r["kind"] for r in p["reports"]), ["earnings", "quarterly"])   # 8-K 5.02 skipped
        f = [x for x in p["funds"] if x["symbol"] == "EXMP"][0]
        self.assertEqual((f["kind"], f["change_pct"], f["fund"]), ("add", 2.0, "Big Fund"))
        self.assertEqual(p["fundamentals"]["EXMP"]["revenue"], 110)
        self.assertGreater(p["options"][0]["n_flagged"], 1)
        types = {a["type"] for a in p["alerts"]}
        for t in ("holder_13g", "options", "report_quarterly", "report_earnings"):
            self.assertIn(t, types)

    def test_jobs_are_idempotent(self):
        self.run_all()
        before = {t: self.store.db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                  for t in ("insider_txn", "holders13", "reports", "inst_holding", "fundamentals")}
        n_calls = len(self.session.calls)
        self.run_all()
        after = {t: self.store.db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in before}
        self.assertEqual(before, after)
        refetched = [u for _m, u, _k in self.session.calls[n_calls:] if "infotable" in u or "form4.xml" in u]
        self.assertEqual(refetched, [])       # same 13F / Form 4 are not downloaded twice

    def test_failing_source_marks_job_not_bot(self):
        self.sched.options_provider = None
        self.cfg.options.provider = "csv"
        self.cfg.options.csv_path = str(Path(self.tmp.name) / "missing.csv")
        self.sched.run_job(self.store, "options", force=True)
        j = {x["job"]: x for x in self.store.jobs()}["options"]
        self.assertEqual(j["ok"], 0)
        self.assertTrue(j["message"])

    def test_options_skip_outside_market_hours_unless_forced(self):
        from datetime import datetime
        self.assertFalse(C.market_open(datetime(2026, 12, 6, 12, 0, tzinfo=C.NY)))    # Sunday
        self.assertTrue(C.market_open(datetime(2026, 12, 8, 10, 0, tzinfo=C.NY)))
        self.assertFalse(C.market_open(datetime(2026, 12, 8, 8, 0, tzinfo=C.NY)))

    def test_server_serves_panel_and_json_and_blocks_cross_origin_posts(self):
        self.run_all()
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.cfg, self.sched))
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        try:
            html = urllib.request.urlopen(base + "/").read().decode()
            self.assertIn("const EMBED = null", html)
            data = json.loads(urllib.request.urlopen(base + "/api/data").read())
            self.assertIn("EXMP", data["companies"])
            self.assertIn("next_run", data)
            req = urllib.request.Request(base + "/api/run/insiders", method="POST", headers={"Origin": "http://evil.example"})
            with self.assertRaises(urllib.error.HTTPError) as cm:
                urllib.request.urlopen(req)
            self.assertEqual(cm.exception.code, 403)
            ok = urllib.request.urlopen(urllib.request.Request(base + "/api/run/insiders", method="POST")).read()
            self.assertTrue(json.loads(ok)["ok"])
        finally:
            httpd.shutdown()
            httpd.server_close()


class TestPhoneApp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = make_cfg(Path(self.tmp.name))
        self.cfg.access_token = "s3cret-code-123456789"
        MonitorStore(self.cfg.db_path).close()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.cfg, None))
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.tmp.cleanup()

    def get(self, path, cookie=None):
        req = urllib.request.Request(self.base + path, headers={"Cookie": cookie} if cookie else {})
        opener = urllib.request.build_opener(NoRedirect)
        try:
            r = opener.open(req)
            return r.status, r.headers, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read()

    def test_app_files_are_public_and_valid(self):
        st, h, body = self.get("/static/manifest.webmanifest")
        self.assertEqual(st, 200)
        m = json.loads(body)
        self.assertEqual((m["display"], m["dir"], m["start_url"], m["scope"]), ("standalone", "rtl", "../", "../"))
        sizes = {i["sizes"] for i in m["icons"]}
        self.assertTrue({"192x192", "512x512"} <= sizes)
        for icon in m["icons"]:
            self.assertFalse(icon["src"].startswith("/"))          # relative: works under a Pages sub-path
            st, h, body = self.get("/static/" + icon["src"])
            self.assertEqual((st, h["Content-Type"], body[:4]), (200, "image/png", b"\x89PNG"))
        st, h, body = self.get("/sw.js")
        self.assertEqual(st, 200)
        self.assertIn(b"/api/", body)
        self.assertEqual(self.get("/static/../server.py")[0], 404)
        self.assertEqual(self.get("/static/%2e%2e/server.py")[0], 404)

    def test_access_code_gates_data_and_sets_cookie(self):
        st, _h, body = self.get("/")
        self.assertEqual(st, 401)
        self.assertIn("קוד גישה".encode(), body)
        self.assertEqual(self.get("/api/data")[0], 401)
        self.assertEqual(self.get("/?token=wrong")[0], 401)
        st, h, _ = self.get("/?token=" + self.cfg.access_token)
        self.assertEqual(st, 302)
        cookie = h["Set-Cookie"].split(";")[0]
        self.assertIn("HttpOnly", h["Set-Cookie"])
        st, _h, body = self.get("/api/data", cookie=cookie)
        self.assertEqual(st, 200)
        self.assertIn("companies", json.loads(body))
        st, _h, body = self.get("/", cookie=cookie)
        self.assertIn(b'rel="manifest"', body)

    def test_refuses_to_open_to_network_without_code(self):
        from quantbot.monitor.server import serve
        cfg = make_cfg(Path(self.tmp.name))
        cfg.host = "0.0.0.0"
        with self.assertRaises(SystemExit):
            serve(cfg, run_bot=False)

    def test_phone_code_is_generated_once_and_rotates(self):
        from quantbot.monitor.cli import phone_token
        cfg = make_cfg(Path(self.tmp.name))
        a = phone_token(cfg)
        self.assertGreaterEqual(len(a), 20)
        self.assertEqual(phone_token(cfg), a)
        self.assertNotEqual(phone_token(cfg, rotate=True), a)
        cfg.access_token = "from-config-0123456789"
        self.assertEqual(phone_token(cfg), "from-config-0123456789")


class TestOptionsGaps(unittest.TestCase):
    def test_nan_quotes_are_skipped_not_fatal(self):
        from quantbot.config import OptionsCfg
        from quantbot.smartmoney import _f, detect_unusual
        nan = float("nan")
        asof = date(2026, 12, 8)
        e = asof + timedelta(days=20)
        chain = [OptionQuote("X", e, 100, "C", nan, 10, 1.0, 1.2, 1.1, 100.0),       # Yahoo gap
                 OptionQuote("X", e, 100, "C", 5000, 500, 2.0, 2.2, 2.2, 100.0),
                 OptionQuote("X", e, 105, "C", 4000, 300, 1.0, 1.2, 1.2, 100.0)]
        flow = detect_unusual(chain, asof, OptionsCfg())
        self.assertEqual(flow.n_flagged, 2)
        self.assertTrue(all(c["premium"] > 0 for c in flow.flagged))
        self.assertEqual((_f(nan), _f(None), _f("x"), _f("3.5")), (0.0, 0.0, 0.0, 3.5))


class TestCloud(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = make_cfg(Path(self.tmp.name))
        self.session = FakeSession(routes())
        client = EdgarClient(self.cfg.sec_user_agent, cache_dir=self.cfg.cache_dir, session=self.session, min_interval=0)
        self.store = MonitorStore(self.cfg.db_path)
        self.sched = Scheduler(self.cfg, client=client, options_provider=FakeOptions(), price_provider=FakePrices())

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_cloud_run_respects_intervals(self):
        from datetime import datetime, timezone
        from quantbot.monitor.cli import cloud_run
        t0 = datetime(2026, 12, 8, 15, 0, tzinfo=timezone.utc)          # 10:00 New York: market open
        self.assertEqual(cloud_run(self.cfg, self.store, self.sched, now=t0),
                         ["quotes", "prices", "insiders", "holders", "funds_13f", "options", "reports", "wide", "videos", "course", "news", "writers", "indices", "econ", "earn", "events", "ratings", "ai"])
        self.assertEqual(cloud_run(self.cfg, self.store, self.sched, now=t0 + timedelta(minutes=10)), ["videos", "course", "news", "writers", "indices", "econ", "earn", "events"])  # every run
        ran = cloud_run(self.cfg, self.store, self.sched, now=t0 + timedelta(minutes=31))
        self.assertEqual(ran, ["quotes", "insiders", "options", "wide", "videos", "course", "news", "writers", "indices", "econ", "earn", "events"])   # 15/30-minute jobs only
        self.assertEqual(cloud_run(self.cfg, self.store, self.sched, now=t0 + timedelta(minutes=35), force={"reports"}), ["reports", "videos", "course", "news", "writers", "indices", "econ"])
        nxt = self.store.kv_get("cloud_next_run")
        self.assertEqual(set(nxt), {"quotes", "prices", "insiders", "holders", "funds_13f", "options", "reports", "wide", "videos", "course", "news", "writers", "indices", "econ", "earn", "events", "ratings", "ai"})

    def test_export_site_is_static_relative_and_installable(self):
        from quantbot.monitor.cli import export_site
        for job in ("insiders", "reports"):
            self.sched.run_job(self.store, job, force=True)
        out = export_site(self.store, self.cfg, Path(self.tmp.name) / "site")
        names = {p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file()}
        for f in ("index.html", "data.json", "sw.js", ".nojekyll", "static/manifest.webmanifest",
                  "static/icon-192.png", "static/icon-512.png", "static/apple-touch-icon.png"):
            self.assertIn(f, names)
        html = (out / "index.html").read_text(encoding="utf-8")
        self.assertIn('const MODE = "static"', html)
        self.assertNotIn('href="/', html)                                  # no root-absolute links
        data = json.loads((out / "data.json").read_text(encoding="utf-8"))
        self.assertIn("EXMP", data["companies"])

    def test_env_overrides_keep_secrets_out_of_the_repo(self):
        import os
        from unittest import mock
        with mock.patch.dict(os.environ, {"SEC_USER_AGENT": "Dana dana@example.com", "MONITOR_DB_PATH": "x.sqlite"}):
            cfg = load_monitor_config(Path(__file__).resolve().parents[1] / "monitor.example.toml")
        self.assertEqual((cfg.sec_user_agent, cfg.db_path), ("Dana dana@example.com", "x.sqlite"))


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


class TestPanel(unittest.TestCase):
    def test_demo_payload_is_labelled_and_embeds_safely(self):
        cfg = MonitorConfig()
        store = MonitorStore(":memory:")
        build_demo(store, cfg)
        p = build_payload(store, cfg, demo=True)
        self.assertTrue(p["demo"])
        self.assertEqual(len(p["companies"]), len(all_symbols(DEFAULT_UNIVERSE)))
        self.assertTrue(p["alerts"])
        p["insiders"][0]["owner"] = "</script><script>alert(1)</script>"
        html = render_html(p)
        self.assertNotIn("</script><script>alert(1)", html)
        self.assertEqual(html.count("</script>"), 1)
        store.close()


if __name__ == "__main__":
    unittest.main()


class TestSignals(unittest.TestCase):
    """Technicals, regime, fundamentals, options context, insider enrichment, track record, Telegram."""

    def test_technicals_trend_relative_strength_and_regime(self):
        from quantbot.monitor.prices import market_regime, tech_score, technicals
        bars = FakePrices().fetch(["EXMP", "XLK", "SPY", "^VIX"], "5y")
        t = technicals(bars["EXMP"], bars["XLK"]["close"], bars["SPY"]["close"])
        self.assertEqual(t["trend"], "up")
        self.assertTrue(t["above200"])
        self.assertGreater(t["rs_sector_3m"], 0)
        self.assertAlmostEqual(t["from_high"], 0.0, places=2)
        self.assertGreater(tech_score(t), 0.5)
        reg = market_regime({"SPY": bars["SPY"]["close"], "^VIX": bars["^VIX"]["close"]}, {"EXMP": t},
                            {"technology": technicals(bars["XLK"], None, bars["SPY"]["close"])})
        self.assertEqual((reg["label"], reg["breadth_200"]), ("risk_on", 1.0))
        self.assertEqual(technicals(bars["EXMP"].iloc[:10]), {})          # too short: nothing, not nonsense

    def test_last_complete_session(self):
        from datetime import datetime
        from quantbot.monitor.prices import last_complete_session
        self.assertEqual(last_complete_session(datetime(2026, 12, 8, 15, 0, tzinfo=C.NY)), date(2026, 12, 7))
        self.assertEqual(last_complete_session(datetime(2026, 12, 8, 17, 0, tzinfo=C.NY)), date(2026, 12, 8))
        self.assertEqual(last_complete_session(datetime(2026, 12, 7, 9, 0, tzinfo=C.NY)), date(2026, 12, 4))  # Mon -> Fri
        self.assertEqual(last_complete_session(datetime(2026, 12, 24, 13, 29, tzinfo=C.NY)), date(2026, 12, 23))
        self.assertEqual(last_complete_session(datetime(2026, 12, 24, 13, 31, tzinfo=C.NY)), date(2026, 12, 24))  # closed at 13:00

    def test_ytd_cash_flow_becomes_quarters_and_metrics(self):
        from quantbot.monitor.fundamentals import fund_score, metrics, valuation
        ocf = facts([("2025-01-01", "2025-03-31", 30, "a"), ("2025-01-01", "2025-06-30", 70, "b"),
                     ("2025-01-01", "2025-09-30", 100, "c"), ("2025-01-01", "2025-12-31", 140, "d")])
        q = quarterly_series(ocf["units"]["USD"])
        self.assertEqual([round(v["value"]) for v in q.values()], [30, 40, 30, 40])
        ends = ["2024-03-31", "2024-06-30", "2024-09-30", "2024-12-31", "2025-03-31", "2025-06-30", "2025-09-30", "2025-12-31"]
        ser = lambda vals: {e: {"value": v} for e, v in zip(ends, vals)}           # noqa: E731
        m = {"revenue": ser([100] * 4 + [110] * 4), "operating_income": ser([10] * 4 + [15] * 4),
             "net_income": ser([8] * 4 + [12] * 4), "ocf": ser([9] * 4 + [13] * 4), "capex": ser([2] * 8),
             "da": ser([3] * 8), "diluted_shares": ser([100] * 4 + [97] * 4),
             "cash": {"2025-12-31": {"value": 50}}, "debt_lt": {"2025-12-31": {"value": 150}}}
        met = metrics(m, "technology")
        self.assertAlmostEqual(met["op_margin"], 60 / 440)
        self.assertAlmostEqual(met["op_margin_chg"], 60 / 440 - 0.1)
        self.assertAlmostEqual(met["revenue_growth_ttm"], 0.1)
        self.assertAlmostEqual(met["fcf_ttm"], 44)
        self.assertAlmostEqual(met["nd_ebitda"], 100 / 72)
        self.assertAlmostEqual(met["shares_chg_yoy"], -0.03)
        fin = metrics(m, "financials")
        self.assertNotIn("nd_ebitda", fin)                                         # not meaningful for banks
        self.assertIsNone(fin["cash_conversion"])
        self.assertIsNone(fin["fcf_ttm"])
        val = valuation(m, met, lambda d: 10.0, 10.0, "technology")
        self.assertAlmostEqual(val["pe"], 970 / 48)
        self.assertGreater(fund_score(met, val), 0)

    def test_option_context(self):
        from quantbot.monitor.options_extra import atm_iv, confirm_flagged, implied_move, iv_rank
        asof = date(2026, 12, 8)
        e1, e2 = asof + timedelta(days=9), asof + timedelta(days=30)
        chain = [OptionQuote("X", e1, 100, "C", 10, 1000, 2.0, 2.2, 2.1, 100.0, 0.30),
                 OptionQuote("X", e1, 100, "P", 10, 900, 1.8, 2.0, 1.9, 100.0, 0.32),
                 OptionQuote("X", e2, 100, "C", 10, 400, 4.0, 4.2, 4.1, 100.0, 0.28),
                 OptionQuote("X", e2, 102, "P", 10, 300, 5.0, 5.2, 5.1, 100.0, 0.30)]
        self.assertAlmostEqual(atm_iv(chain, asof), 0.29)
        mv, exp = implied_move(chain, asof)
        self.assertAlmostEqual(mv, 0.04)
        self.assertEqual(exp, e1.isoformat())
        prev = [{"expiry": e1.isoformat(), "strike": 100, "right": "C", "volume": 600, "oi": 600, "premium": 1e5},
                {"expiry": e1.isoformat(), "strike": 100, "right": "P", "volume": 800, "oi": 850, "premium": 2e5}]
        c = confirm_flagged(prev, chain)                                           # C: OI +400 >= 300 ok; P: +50 no
        self.assertEqual((c["n"], c["n_confirmed"], c["premium_confirmed"]), (2, 1, 1e5))
        self.assertIsNone(iv_rank([0.2] * 5, 0.3))
        self.assertAlmostEqual(iv_rank([0.2, 0.4] * 10, 0.3), 0.5)

    def test_insider_enrichment(self):
        import pandas as pd
        from quantbot.monitor.scoring import composite, enrich_insiders
        base = {"symbol": "X", "owner_cik": "1", "owner_name": "A", "code": "P", "accession": "a", "idx": 0,
                "filing_date": "2026-11-02", "value": 1e6, "price": 50.0}
        rows = [dict(base, txn_date="2026-11-01", shares=2000, owned_after=10000),
                dict(base, txn_date="2025-06-01", shares=100, owned_after=8000),
                dict(base, owner_cik="2", txn_date="2026-11-01", shares=500, owned_after=500)]
        idx = pd.bdate_range("2026-07-01", "2026-11-05")
        closes = {"X": pd.DataFrame({"close": [100.0 if d < pd.Timestamp("2026-09-01") else 70.0 for d in idx]}, index=idx)}
        e = enrich_insiders(rows, closes)
        self.assertAlmostEqual(e[0]["stake_pct"], 0.25)
        self.assertTrue(e[0]["first_in_12m"])                    # the 2025-06 buy is more than a year earlier
        self.assertAlmostEqual(e[0]["ret_3m_before"], -0.30)
        self.assertIsNone(e[2]["stake_pct"])                     # brand-new holder
        self.assertAlmostEqual(composite({"insider": 1.0, "technical": None, "fundamental": -1.0,
                                          "options": None, "institutional": None}), (0.30 - 0.25) / 0.55)
        self.assertIsNone(composite({"insider": None}))

    def test_track_record_uses_next_close_and_sector_excess(self):
        import pandas as pd
        from quantbot.monitor.trackrecord import evaluate, log_alerts
        st = MonitorStore(":memory:")
        a = {"date": "2026-01-02", "symbol": "X", "sector": "technology", "type": "insider_buy", "severity": "high", "text": "t", "url": "u"}
        self.assertEqual(log_alerts(st, [a, a]), 1)
        self.assertEqual(log_alerts(st, [a]), 0)                 # logged once, ever
        idx = pd.bdate_range("2026-01-01", periods=80)
        x = pd.DataFrame({"close": [100.0] * 2 + [110.0] + [121.0] * 77}, index=idx)   # 01-02 close 100, 01-05 = 110
        etf = pd.DataFrame({"close": [100.0] * 80}, index=idx)
        r = evaluate(st, {"X": x, "XLK": etf})
        s5 = r["by_type"]["insider_buy"]["5"]
        self.assertAlmostEqual(s5["mean"], 0.10)                 # entry 110 (next close), exit 121; sector flat
        self.assertEqual((s5["n"], s5["hit"]), (1, 1.0))
        self.assertIsNotNone(r["by_type"]["insider_buy"]["60"])
        st.close()

    def test_telegram_finds_chat_sends_once_and_skips_old(self):
        from quantbot.monitor.notify import notify_new
        from quantbot.monitor.trackrecord import log_alerts
        st = MonitorStore(":memory:")
        cfg = MonitorConfig(telegram_token="T")
        mk = lambda d, sev, sym: {"date": d, "symbol": sym, "sector": "", "type": "x", "severity": sev, "text": "<b>", "url": sym}  # noqa: E731
        log_alerts(st, [mk(TODAY.isoformat(), "high", "NEW"), mk(TODAY.isoformat(), "low", "LOW"),
                        mk((TODAY - timedelta(days=30)).isoformat(), "high", "OLD")])
        sent_bodies = []

        def send(kw):
            sent_bodies.append(kw["json"])
            return FakeResponse(200, {"ok": True})
        sess = FakeSession({("GET", "/getUpdates"): js({"result": [{"message": {"chat": {"id": 42}}}]}),
                            ("POST", "/sendMessage"): send})
        self.assertEqual(notify_new(cfg, st, session=sess, today=TODAY), 1)
        self.assertEqual(sent_bodies[0]["chat_id"], "42")
        self.assertIn("NEW", sent_bodies[0]["text"])
        self.assertNotIn("OLD", sent_bodies[0]["text"])
        self.assertIn("&lt;b&gt;", sent_bodies[0]["text"])      # alert text is escaped for Telegram HTML
        self.assertEqual(notify_new(cfg, st, session=sess, today=TODAY), 0)   # nothing twice
        self.assertEqual(notify_new(MonitorConfig(), st, session=sess), 0)    # no token: silent
        st.close()

    def test_parts_are_small_and_complete(self):
        from quantbot.monitor.payload import build_parts
        cfg = MonitorConfig()
        st = MonitorStore(":memory:")
        build_demo(st, cfg)
        parts = build_parts(st, cfg, demo=True)
        self.assertEqual({"core", "insiders", "inst", "reports"} <= set(parts), True)
        self.assertEqual(sum(1 for k in parts if k.startswith("px/")), len(all_symbols(DEFAULT_UNIVERSE)))
        core = parts["core"]
        for k in ("market", "scores", "tech", "fundamentals", "options", "alerts", "track", "sector_medians"):
            self.assertIn(k, core)
        self.assertNotIn("insiders", core)
        json.dumps(parts, allow_nan=False)                       # no NaN reaches the phone
        self.assertLess(sum(1 for a in core["alerts"] if a["type"] == "funds_flow"), 100)
        st.close()


class TestMembers(unittest.TestCase):
    """Subscriptions: tiered files, members-mode site holds no data, billing logic (node, if present)."""

    def setUp(self):
        from quantbot.monitor.payload import build_parts
        self.cfg = MonitorConfig()
        self.st = MonitorStore(":memory:")
        build_demo(self.st, self.cfg)
        self.parts = build_parts(self.st, self.cfg, demo=True)

    def tearDown(self):
        self.st.close()

    def test_tier_files_put_each_dataset_in_its_plan_folder(self):
        from quantbot.monitor.publish import tier_files
        files = tier_files(self.parts, {"prices": "x"})
        folders = {p.split("/")[0] for p in files}
        self.assertEqual(folders, {"free", "news", "insiders", "pro", "owner"})
        base = files["free/base.json"]
        for leak in ("scores", "alerts", "options", "fundamentals", "insiders", "tech"):
            self.assertNotIn(leak, base)                     # the free file carries no paid data
        self.assertIn("market", base)
        ins = files["insiders/insiders.json"]
        self.assertTrue(ins["insiders"])
        self.assertTrue(all(a["type"].startswith("insider_") for a in ins["alerts"]))
        self.assertNotIn("holders", ins)                     # institutions are pro only
        self.assertEqual(sum(1 for p in files if p.startswith("free/px/")), len(all_symbols(DEFAULT_UNIVERSE)))
        self.assertEqual(files["pro/core.json"]["next_run"], {"prices": "x"})
        px = next(v for k, v in files.items() if k.startswith("free/px/"))
        self.assertTrue(px["w"]["c"] and len(px["w"]["d"]) == len(px["w"]["c"]) <= 261)   # 5 years, weekly
        self.assertGreaterEqual(px["h52"], max(px["c"][-252:]))                            # the 52-week high
        self.assertLessEqual(px["l52"], min(px["c"][-252:]))

    def test_widget_file_is_small_and_holds_only_what_is_free(self):
        from quantbot.monitor.publish import tier_files, widget_file
        w = tier_files(self.parts, None)["free/widget.json"]
        self.assertEqual(set(w), {"v", "at", "idx", "px", "econ", "heads"})
        self.assertLess(len(json.dumps(w, ensure_ascii=False).encode()), 60_000)
        self.assertGreater(w["at"], 1_700_000_000_000)                       # milliseconds
        self.assertTrue(w["px"] and all(len(v) == 2 and v[0] > 0 for v in w["px"].values()))
        core = {"generated_at": "2026-12-23T10:00:00+00:00", "tech": {"A": {"close": 10.0, "ret_1d": 0.1}, "B": {"close": 5.0, "ret_1d": None}},
                "quotes": {"A": {"p": 11.0, "c": 0.2, "ts": "x"}}, "jobs": [{"job": "indices", "finished": "2026-12-23T09:55:00+00:00"}],
                "indices": {"idx": [{"s": "^GSPC", "v": 1.0, "pc": None}, {"s": "^VIX", "v": 1.0}]},
                "econ": {"events": [{"t": "2099-01-01T13:30:00Z", "he": "", "en": "GDP", "imp": "high"}, {"t": "2020-01-01T13:30:00Z", "he": "x", "imp": "high"},
                                    {"t": "2099-01-01T13:30:00Z", "he": "y", "imp": "low"}]}}
        w = widget_file(core, [{"h": "כותרת", "ts": "2026-12-23T09:00:00"}])
        self.assertEqual(w["px"], {"A": [11.0, 0.2], "B": [5.0, None]})      # the day's quote first, else the last close
        self.assertEqual((w["at"], w["heads"][0]["t"]), (1798019700000, 1798016400000))
        self.assertEqual([e["he"] for e in w["econ"]], ["GDP"])
        self.assertEqual(list(w["idx"]), ["^GSPC"])

    def test_the_widgets_know_the_same_holidays_as_the_page(self):
        import re
        root = Path(__file__).resolve().parents[1]
        page = (root / "quantbot/monitor/dashboard.html").read_text(encoding="utf-8")
        days = lambda s: re.findall(r"20\d\d-\d\d-\d\d", s)
        want = [days(re.search(n + r" = new Set\(\[(.*?)\]\)", page, re.S)[1]) for n in ("NYSE_OFF", "NYSE_HALF")]
        java = (root / "mobile/native/android/java/com/lordinvesting/alerts/MarketClock.java").read_text(encoding="utf-8")
        swift = (root / "mobile/native/ios/LordWidget/MarketClock.swift").read_text(encoding="utf-8")
        self.assertEqual([days(re.search(n + r" = new HashSet.*?\(Arrays.asList\((.*?)\)\)", java, re.S)[1]) for n in ("OFF", "HALF")], want)
        self.assertEqual([days(re.search(n + r": Set<String> = \[(.*?)\]", swift, re.S)[1]) for n in ("off", "half")], want)

    def test_upload_uses_service_key_and_upsert(self):
        from quantbot.monitor.publish import SupabaseCfg, upload
        calls = []

        class S:
            def post(self, url, data, headers, timeout):
                calls.append((url, headers))
                return FakeResponse(200, {"Key": "ok"})
        n = upload(SupabaseCfg("https://p.supabase.co", "anon", "svc"), {"free/base.json": {"a": 1}, "pro/core.json": {}}, S())
        self.assertEqual(n, 2)
        self.assertEqual(calls[0][0], "https://p.supabase.co/storage/v1/object/data/free/base.json")
        self.assertEqual((calls[0][1]["Authorization"], calls[0][1]["x-upsert"]), ("Bearer svc", "true"))

        class Bad:
            def post(self, *a, **k):
                return FakeResponse(403, {"error": "denied"})
        with self.assertRaises(RuntimeError):
            upload(SupabaseCfg("https://p", "a", "s"), {"x/y.json": {}}, Bad())

    def test_members_site_is_shell_only_and_never_holds_the_service_key(self):
        from quantbot.monitor.cli import export_site
        from quantbot.monitor.publish import SupabaseCfg
        with tempfile.TemporaryDirectory() as t:
            out = Path(t) / "site"
            export_site(self.st, self.cfg, out)                                   # public mode first
            self.assertTrue((out / "data.json").exists())
            export_site(self.st, self.cfg, out, members=SupabaseCfg("https://p.supabase.co", "anon-key", "SERVICE-SECRET"))
            names = {p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file()}
            self.assertFalse([n for n in names if n.endswith(".json") and not n.startswith("static/")])   # stale data removed
            html = (out / "index.html").read_text(encoding="utf-8")
            self.assertIn('const MODE = "members"', html)
            self.assertIn("anon-key", html)
            self.assertNotIn("SERVICE-SECRET", html)

    def test_migration_protects_paid_folders(self):
        sql = (Path(__file__).resolve().parents[1] / "supabase/migrations/20261209000000_subscriptions.sql").read_text()
        self.assertIn("values ('data', 'data', false)", sql)                    # private bucket
        self.assertIn("enable row level security", sql)
        self.assertIn("public.plan_level() >= public.folder_level", sql)
        self.assertNotIn("plan_level(uid", sql)                                 # nobody can query another user's plan

    def test_billing_logic_with_node(self):
        import shutil
        import subprocess
        node, tsc = shutil.which("node"), shutil.which("tsc")
        if not node or not tsc:
            self.skipTest("node/tsc not installed")
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as t:
            subprocess.run([tsc, "--target", "es2022", "--module", "es2022", "--lib", "es2022", "--outDir", t,
                            str(root / "supabase/functions/_shared/billing.ts")], check=True, capture_output=True)
            Path(t, "billing.js").rename(Path(t, "billing.mjs"))
            test = (root / "tests/billing.test.mjs").read_text().replace("../supabase/functions/_shared/billing.ts", "./billing.mjs")
            Path(t, "t.mjs").write_text(test)
            r = subprocess.run([node, str(Path(t, "t.mjs"))], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)


class TestLiveQuotes(unittest.TestCase):
    def test_quotes_only_in_session_and_change_vs_previous_close(self):
        from datetime import datetime
        from quantbot.monitor.payload import live_quotes
        cfg = MonitorConfig()
        cfg.universe = {"technology": ["EXMP"]}
        st = MonitorStore(":memory:")
        st.set_companies([{"symbol": "EXMP", "sector": "technology", "cik": None, "title": "x"}])
        closed = datetime(2026, 12, 8, 20, 0, tzinfo=C.NY)
        self.assertEqual(C.job_quotes(st, cfg, FakePrices(), now=closed), 0)          # market closed: nothing
        open_ = datetime(2026, 12, 8, 11, 0, tzinfo=C.NY)
        n = C.job_quotes(st, cfg, FakePrices(), now=open_)
        self.assertEqual(n, 1 + 11 + 6)                                               # company + sector ETFs + SPY, VIX, Nasdaq, TLT, HYG, IEF
        import pandas as pd
        idx = pd.to_datetime(["2026-12-04", "2026-12-07"])
        closes = {"EXMP": pd.DataFrame({"close": [90.0, 100.0]}, index=idx)}
        q = live_quotes(st, closes)
        self.assertAlmostEqual(q["EXMP"]["p"], 110.0)
        self.assertAlmostEqual(q["EXMP"]["c"], 0.10)                                  # vs 12-07 close, not 12-04
        self.assertEqual(q["EXMP"]["session"], "2026-12-08")
        st.close()


class TestFocusSheets(unittest.TestCase):
    """Tapping a stock in a section opens that section's information, not the whole profile."""
    def test_dashboard_has_section_sheets(self):
        from pathlib import Path
        h = (Path(__file__).resolve().parents[1] / "quantbot/monitor/dashboard.html").read_text()
        for key in ("focusSheet", "focusBody", "data-alert", "data-arec", "data-full", "drawer(t.dataset.sym, tab)",
                    "כל דיווחי Form 4 ב-SEC", "לידיעה המלאה במקור", "stockPage"):
            self.assertIn(key, h)

    def test_stock_page(self):
        """One stock page: range chart, 52-week high, star, price alerts, and the free chart file."""
        from pathlib import Path
        h = (Path(__file__).resolve().parents[1] / "quantbot/monitor/dashboard.html").read_text()
        for key in ('["1d","יום"]', '["5y","5 שנים"]', "/functions/v1/chart", "מרחק מהשיא השנתי", "price_alerts",
                    "data-pasave", 'n.startsWith("px/") ? "free/"', 'h.startsWith("s=")', '["price","התראות מחיר'):
            self.assertIn(key, h)
        self.assertNotIn("fullProfile(", h)
        mig = (Path(__file__).resolve().parents[1] / "supabase/migrations/20261221000000_price_alerts.sql").read_text()
        self.assertIn("enable row level security", mig); self.assertIn("< 50", mig)


class TestNasdaqHeat(unittest.TestCase):
    def test_nasdaq_in_regime_and_panel(self):
        import pandas as pd
        from pathlib import Path
        from quantbot.monitor.prices import MARKET, market_regime
        self.assertIn("QQQ", MARKET)
        idx = pd.bdate_range("2025-01-01", periods=260)
        spy = pd.Series(range(400, 660), index=idx, dtype=float)
        ndx = pd.Series(range(18000, 18260), index=idx, dtype=float)
        m = market_regime({"SPY": spy, "QQQ": ndx}, {}, {})
        self.assertAlmostEqual(m["nasdaq"], 18259.0)
        self.assertGreater(m["nasdaq_ret_1d"], 0)
        h = (Path(__file__).resolve().parents[1] / "quantbot/monitor/dashboard.html").read_text()
        self.assertIn('data-heat="chg"', h)
        self.assertIn("QQQ", h)


class TestDesignPreview(unittest.TestCase):
    """The approved design is the app; preview.html now only forwards old links to it."""
    def test_app_has_new_design_and_preview_redirects(self):
        import tempfile
        from quantbot.monitor import cli
        from quantbot.monitor.config import load_monitor_config
        from quantbot.monitor.db import MonitorStore
        from quantbot.monitor.demo import build_demo
        cfg = load_monitor_config(None)
        st = MonitorStore(":memory:")
        build_demo(st, cfg, seed=3)
        with tempfile.TemporaryDirectory() as d:
            out = cli.export_site(st, cfg, d)
            idx = (out / "index.html").read_text(encoding="utf-8")
            prev = (out / "preview.html").read_text(encoding="utf-8")
        self.assertIn("smartPanel", idx)
        self.assertNotIn('const UI = ""', idx)                 # the app keeps its auto-update
        for key in ("data-tab", "data-sec", "data-alert", "data-full", "focusSheet", "initAuth", "async function watch()"):
            self.assertIn(key, idx)
        from quantbot.monitor.server import HTML_NEXT
        if HTML_NEXT.exists():                                      # a new design waiting for approval
            self.assertIn('const UI = ""', prev)                    # the preview never reloads into the app
            self.assertIn("data-tab", prev)
        else:
            self.assertIn('location.replace("./")', prev)


class TestWatchlist(unittest.TestCase):
    """Personal portfolio: a section in both designs, stored per device and per member (own row only)."""
    def test_watchlist_wired_in_both_templates(self):
        from pathlib import Path
        root = Path(__file__).resolve().parents[1]
        for name in ("dashboard.html",):
            h = (root / "quantbot/monitor" / name).read_text()
            for key in ('["watch","התיק שלי"]', "async function watch()", "data-wstar", "lord_watchlist", 'from("watchlists")', "watch:0"):
                self.assertIn(key, h, name)
        sql = (root / "supabase/migrations/20261218000000_watchlists.sql").read_text()
        self.assertIn("enable row level security", sql)
        self.assertIn("auth.uid() = user_id", sql)


class TestWideScan(unittest.TestCase):
    """Light scan of every listed stock: SEC lists in, small files by letter out."""
    IDX = ("Form Type   Company Name                                                  CIK         Date Filed  File Name\n"
           "---------------------------------------------------------------------------------------------------------\n"
           "4           Acme Widgets Inc                                              1111111     20261217    edgar/data/1111111/0001111111-26-000001.txt\n"
           "4           Smith John                                                    2222222     20261217    edgar/data/1111111/0001111111-26-000001.txt\n"
           "10-Q        Acme Widgets Inc                                              1111111     20261217    edgar/data/1111111/0001111111-26-000002.txt\n"
           "SCHEDULE 13G  Acme Widgets Inc                                            1111111     20261217    edgar/data/1111111/0009999999-26-000003.txt\n"
           "4           Tracked Corp                                                  3333333     20261217    edgar/data/3333333/0003333333-26-000004.txt\n")
    FORM4 = """<?xml version="1.0"?><ownershipDocument><issuer><issuerCik>1111111</issuerCik><issuerTradingSymbol>ACME</issuerTradingSymbol></issuer>
      <reportingOwner><reportingOwnerId><rptOwnerCik>2222222</rptOwnerCik><rptOwnerName>Smith John</rptOwnerName></reportingOwnerId>
      <reportingOwnerRelationship><isOfficer>1</isOfficer><officerTitle>CEO</officerTitle></reportingOwnerRelationship></reportingOwner>
      <nonDerivativeTable><nonDerivativeTransaction><transactionDate><value>2026-12-16</value></transactionDate>
      <transactionCoding><transactionCode>P</transactionCode></transactionCoding><transactionAmounts><transactionShares><value>1000</value></transactionShares>
      <transactionPricePerShare><value>12.5</value></transactionPricePerShare><transactionAcquiredDisposedCode><value>A</value></transactionAcquiredDisposedCode></transactionAmounts>
      </nonDerivativeTransaction><nonDerivativeTransaction><transactionDate><value>2026-12-16</value></transactionDate>
      <transactionCoding><transactionCode>M</transactionCode></transactionCoding><transactionAmounts><transactionShares><value>50</value></transactionShares>
      <transactionPricePerShare><value>1</value></transactionPricePerShare></transactionAmounts></nonDerivativeTransaction></nonDerivativeTable></ownershipDocument>"""

    def setUp(self):
        from quantbot.monitor import wide
        self.w = wide
        self.st = MonitorStore(":memory:")
        wide.ensure_schema(self.st)
        self.st.set_companies([{"symbol": "TRK", "sector": "technology", "cik": 3333333, "title": "Tracked"}])
        self.st.upsert("wide_index", ["ticker", "cik", "name", "exchange"],
                       [{"ticker": "ACME", "cik": 1111111, "name": "Acme Widgets Inc", "exchange": "Nasdaq"},
                        {"ticker": "TRK", "cik": 3333333, "name": "Tracked Corp", "exchange": "NYSE"}])

    def test_daily_index_keeps_issuer_rows_of_listed_untracked_companies(self):
        cmap = self.w._cik_map(self.st, {"TRK"})
        self.assertEqual(cmap, {1111111: "ACME"})
        rows = self.w.parse_daily_index(self.IDX, cmap)
        self.assertEqual([(r["kind"], r["form"]) for r in rows], [("ins", "4"), ("rep", "10-Q"), ("hold", "SCHEDULE 13G")])
        self.assertEqual(rows[0]["date"], "2026-12-17")

    def test_current_feed_skips_reporting_owner_entries(self):
        feed = """<feed><entry><title>4 - Acme Widgets Inc (0001111111) (Issuer)</title>
          <link rel="alternate" type="text/html" href="https://www.sec.gov/Archives/edgar/data/1111111/000111111126000009/0001111111-26-000009-index.htm"/>
          <updated>2026-12-18T10:01:02-05:00</updated></entry>
          <entry><title>4 - Smith John (0002222222) (Reporting)</title>
          <link rel="alternate" type="text/html" href="https://www.sec.gov/Archives/edgar/data/2222222/000111111126000009/0001111111-26-000009-index.htm"/></entry></feed>"""
        rows = self.w.parse_current_feed(feed, {1111111: "ACME"})
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["accession"], rows[0]["ticker"], rows[0]["date"]), ("0001111111-26-000009", "ACME", "2026-12-18"))

    def test_queue_opens_form4_and_keeps_open_market_trades_only(self):
        cmap = self.w._cik_map(self.st, {"TRK"})
        self.w._queue(self.st, self.w.parse_daily_index(self.IDX, cmap))
        self.assertEqual(len(self.st.rows("SELECT * FROM wide_rep")), 1)          # reports need no download

        class Client:
            def _get(_, url):
                if url.endswith("0001111111-26-000001.txt"):
                    return "<SEC-DOCUMENT><XML>\n" + self.FORM4 + "\n</XML></SEC-DOCUMENT>"
                return "<SEC-DOCUMENT>SCHEDULE 13G no xml</SEC-DOCUMENT>"
        self.w.process_queue(Client(), self.st, budget_s=60)
        ins = self.st.rows("SELECT * FROM wide_ins WHERE idx >= 0")
        self.assertEqual([(r["ticker"], r["code"], r["value"]) for r in ins], [("ACME", "P", 12500.0)])
        self.assertEqual(self.st.rows("SELECT form FROM wide_hold")[0]["form"], "13G")
        self.assertFalse(self.st.rows("SELECT * FROM wide_queue"))

    def test_parts_search_and_letter_files(self):
        self.st.upsert("wide_px", ["ticker", "close", "prev", "date"], [{"ticker": "ACME", "close": 11.0, "prev": 10.0, "date": "2026-12-17"}])
        parts = self.w.build_wide_parts(self.st)
        self.assertEqual([r[0] for r in parts["search"]["rows"]], ["ACME", "TRK"])
        self.assertEqual(parts["wide/A"]["px"]["ACME"][:2], [11.0, 0.1])
        self.assertNotIn("TRK", parts.get("wide/T", {}).get("px", {}))          # tracked stocks keep their full data


class TestWidePrices(unittest.TestCase):
    def test_daily_prices_once_per_session(self):
        from quantbot.monitor import wide
        st = MonitorStore(":memory:")
        wide.ensure_schema(st)
        st.upsert("wide_index", ["ticker", "cik", "name", "exchange"], [{"ticker": "ACME", "cik": 1, "name": "Acme", "exchange": "NYSE"}])

        class P:
            calls = 0
            def last_two(self, syms):
                P.calls += 1
                return {s: (11.0, 10.0, "2026-12-17") for s in syms}
        self.assertEqual(wide.refresh_prices(st, P(), set()), 1)          # no explicit time: uses now in New York
        self.assertEqual(wide.refresh_prices(st, P(), set()), 0)          # same session: not again
        self.assertEqual(P.calls, 1)


class TestVideos(unittest.TestCase):
    """The owner's Instagram videos: videos only, embed links, token refresh written for the workflow."""
    def setUp(self):
        from quantbot.monitor import videos
        self.v = videos
        self.st = MonitorStore(":memory:")

    def test_videos_only_with_embed_links(self):
        rows = self.v.parse_media([
            {"id": "1", "media_type": "VIDEO", "permalink": "https://www.instagram.com/reel/AbC-1_x/", "caption": "שוק", "timestamp": "2026-12-18T10:00:00+0000", "thumbnail_url": "https://t/1.jpg", "media_url": "https://v/1.mp4"},
            {"id": "2", "media_type": "IMAGE", "permalink": "https://www.instagram.com/p/XYZ/"},
            {"id": "3", "media_type": "VIDEO", "permalink": "https://www.instagram.com/lord/p/Q1w2/"}])
        self.assertEqual([r["embed"] for r in rows], ["https://www.instagram.com/reel/AbC-1_x/embed/", "https://www.instagram.com/p/Q1w2/embed/"])
        self.assertEqual(rows[0]["ts"], "2026-12-18T10:00:00")
        self.assertEqual((rows[0]["src"], rows[1]["src"]), ("https://v/1.mp4", ""))   # the file plays full screen; no file: embed

    def test_no_token_does_nothing(self):
        with mock.patch.dict(os.environ, {"IG_ACCESS_TOKEN": ""}):
            self.assertEqual(self.v.job_videos(self.st), 0)
        self.assertIsNone(self.v.build_video_part(self.st))

    def test_job_pages_and_refreshes_token_for_the_workflow(self):
        import tempfile
        calls = []
        def fetch(url):
            calls.append(url)
            if "refresh_access_token" in url:
                return {"access_token": "NEW", "expires_in": 5184000}
            if "after=p2" in url:
                return {"data": [{"id": "9", "media_type": "VIDEO", "permalink": "https://www.instagram.com/reel/Z9/", "timestamp": "2026-12-17T08:00:00+0000"}]}
            return {"data": [{"id": "8", "media_type": "VIDEO", "permalink": "https://www.instagram.com/reel/Z8/", "timestamp": "2026-12-18T08:00:00+0000"}],
                    "paging": {"next": "https://graph.instagram.com/me/media?after=p2"}}
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"IG_ACCESS_TOKEN": "OLD", "MONITOR_SECRETS_OUT": d + "/out/x"}):
            self.assertEqual(self.v.job_videos(self.st, fetch=fetch), 2)
            self.assertEqual(open(d + "/out/IG_ACCESS_TOKEN").read(), "NEW")
            self.assertIn("access_token=NEW", calls[1])                     # the fresh token is used right away
            self.v.job_videos(self.st, fetch=fetch)                          # within a week: no second refresh
        self.assertEqual(sum("refresh_access_token" in c for c in calls), 1)
        part = self.v.build_video_part(self.st)
        self.assertEqual([v["id"] for v in part["videos"]], ["ig:8", "ig:9"])
        self.assertNotIn("OLD", json.dumps(part)); self.assertNotIn("NEW", json.dumps(part))

    def test_facebook_page_token_finds_the_linked_instagram_account(self):
        calls = []
        def fetch(url):
            calls.append(url)
            if "/me?" in url:
                return {"instagram_business_account": {"id": "1784"}, "id": "page1"}
            if "/1784/media?" in url:
                return {"data": [{"id": "5", "media_type": "VIDEO", "permalink": "https://www.instagram.com/reel/F5/", "timestamp": "2026-12-18T09:00:00+0000"}]}
            raise AssertionError(url)
        with mock.patch.dict(os.environ, {"IG_ACCESS_TOKEN": "EAAxyz"}):
            self.assertEqual(self.v.job_videos(self.st, fetch=fetch), 1)
        self.assertFalse(any("refresh_access_token" in c for c in calls))   # page tokens are not refreshed
        self.assertTrue(all(c.startswith("https://graph.facebook.com/") for c in calls))
        self.assertNotIn("EAAxyz", json.dumps(self.v.build_video_part(self.st)))

    def test_facebook_user_token_looks_through_pages(self):
        def fetch(url):
            if "/me?" in url:
                return {"id": "user1"}
            if "/me/accounts?" in url:
                return {"data": [{"id": "p0"}, {"id": "p1", "instagram_business_account": {"id": "77"}}]}
            if "/77/media?" in url:
                return {"data": []}
            raise AssertionError(url)
        with mock.patch.dict(os.environ, {"IG_ACCESS_TOKEN": "EAAuser"}):
            self.assertEqual(self.v.job_videos(self.st, fetch=fetch), 0)
        self.assertEqual(self.st.kv_get("ig_user_id"), "77")


class TestCourse(unittest.TestCase):
    """The course folder on Vimeo: new uploads locked to the app and named; the public part has no IDs."""
    def setUp(self):
        from quantbot.monitor import course
        self.c = course
        self.st = MonitorStore(":memory:")

    def test_names_number_up_after_the_last_lesson_in_file_order(self):
        self.assertEqual(self.c.plan_names(["שיעור 1", "1000507415", "1000507413", "שיעור 2", "x"]),
                         {"1000507413": "שיעור 3", "1000507415": "שיעור 4"})

    def test_job_locks_names_and_publishes_without_ids(self):
        calls = []
        def call(method, path, body=None, token=""):
            calls.append((method, path, body))
            if path.startswith("/me/projects?"):
                return {"data": [{"uri": "/users/1/projects/9", "name": "קורס האפליקציה"}]}
            if path.startswith("/users/1/projects/9/videos"):
                return {"data": [
                    {"uri": "/videos/111", "name": "1000507414", "duration": 1491, "status": "available", "player_embed_url": "https://player.vimeo.com/video/111", "privacy": {"view": "anybody", "embed": "public"}},
                    {"uri": "/videos/222", "name": "שיעור 1", "duration": 1045, "status": "available", "player_embed_url": "https://player.vimeo.com/video/222", "privacy": {"view": "disable", "embed": "whitelist"}},
                    {"uri": "/videos/333", "name": "1000507415", "duration": 0, "status": "uploading", "privacy": {"view": "disable", "embed": "whitelist"}}]}
            return {}
        with mock.patch.dict(os.environ, {"VIMEO_TOKEN": "t"}):
            self.assertEqual(self.c.job_course(self.st, call=call), 3)
        patches = {p: b for m, p, b in calls if m == "PATCH"}
        self.assertEqual(patches["/videos/111"], {"privacy": {"view": "disable", "embed": "whitelist"}, "name": "שיעור 2"})
        self.assertEqual(patches["/videos/333"], {"name": "שיעור 3"})
        self.assertNotIn("/videos/222", patches)                                  # already locked and named
        self.assertIn(("PUT", "/videos/111/privacy/domains/avisitbon67-bit.github.io", None), calls)
        with mock.patch.object(self.c, "OPEN", False):
            part = self.c.build_course_part(self.st)
        self.assertEqual([(l["n"], l["r"]) for l in part["lessons"]], [(1, True), (2, True), (3, False)])
        self.assertNotIn("/videos/", json.dumps(part)); self.assertNotIn("player.vimeo", json.dumps(part))
        self.assertFalse(part["open"])
        with mock.patch.object(self.c, "OPEN", True):
            part = self.c.build_course_part(self.st)
        self.assertEqual([l.get("v") for l in part["lessons"]], ["https://player.vimeo.com/video/222", "https://player.vimeo.com/video/111", None])

    def test_no_token_does_nothing(self):
        with mock.patch.dict(os.environ, {"VIMEO_TOKEN": ""}):
            self.assertEqual(self.c.job_course(self.st), 0)
        self.assertEqual(self.c.build_course_part(self.st)["lessons"], [])


class TestTelegramNews(unittest.TestCase):
    """Channel posts become news cards: headline, tickers, figures, link back; AI summary once per post."""
    PAGE = ('<div class="tgme_widget_message js-widget_message" data-post="interactiveil/101" x>'
            '<div class="tgme_widget_message_text js-message_text" dir="auto"><b>אנבידיה (NVDA) זינקה אחרי הדוחות</b><br/>'
            'המניה עלתה 6.4% במסחר המוקדם. <a href="https://www.interactive.co.il/x">לכתבה</a></div>'
            '<a class="tgme_widget_message_date" href="https://t.me/interactiveil/101"><time datetime="2026-12-18T15:40:00+00:00">15:40</time></a></div>'
            '<div class="tgme_widget_message" data-post="interactiveil/102" x><div class="tgme_widget_message_video"></div></div>')

    def setUp(self):
        from quantbot.monitor import tgnews
        self.n = tgnews
        self.st = MonitorStore(":memory:")

    def test_parse_and_extract(self):
        posts = self.n.parse_channel(self.PAGE)
        self.assertEqual([p["id"] for p in posts], [101])                       # video-only post skipped
        self.assertEqual(posts[0]["headline"], "אנבידיה (NVDA) זינקה אחרי הדוחות")
        self.assertEqual(posts[0]["link"], "https://www.interactive.co.il/x")
        self.assertEqual(self.n.tickers(posts[0]["text"]), ["NVDA"])
        self.assertEqual(self.n.figures(posts[0]["text"]), [{"v": "+6.4%", "l": "", "d": "pos"}])

    def test_ai_summary_once_per_post_and_key_never_published(self):
        calls = []
        def summ(post, key, judge=False):
            calls.append(post["id"])
            return {"headline": "שבבים: זינוק אחרי דוחות", "summary": "סיכום במילים שלנו.", "tickers": ["NVDA", "bad ticker"],
                    "figures": [{"v": "+6.4%", "l": "במסחר המוקדם", "d": "pos"}]}
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-secret"}):
            self.assertEqual(self.n.job_tgnews(self.st, fetch=lambda u: self.PAGE, summ=summ), 1)
            self.assertEqual(self.n.job_tgnews(self.st, fetch=lambda u: self.PAGE, summ=summ), 0)
        self.assertEqual(calls, [101])
        part = self.n.build_news_part(self.st)
        self.assertEqual(part["news"][0]["h"], "שבבים: זינוק אחרי דוחות")
        self.assertEqual(part["news"][0]["tk"], ["NVDA"])
        self.assertNotIn("sk-secret", json.dumps(part))

    def test_without_key_uses_extracted_fields(self):
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": ""}):
            self.n.job_tgnews(self.st, fetch=lambda u: self.PAGE, summ=lambda *a: self.fail("no AI without a key"))
        x = self.n.build_news_part(self.st)["news"][0]
        self.assertFalse(x["ai"]); self.assertEqual(x["f"][0]["v"], "+6.4%"); self.assertEqual(x["url"], "https://t.me/interactiveil/101"); self.assertEqual(x["src"], "אינטראקטיב ישראל")


class TestTradingILFilter(unittest.TestCase):
    """The mixed channel: promotions dropped by the AI check, never shown without a key."""
    PAGE = ('<div class="tgme_widget_message" data-post="TradingIL/7" x><div class="tgme_widget_message_text js-message_text">'
            '<b>מבצע: פתחו חשבון וקבלו 500 ש"ח</b><br/>הטבה בלעדית למצטרפים החודש, לפרטים בקישור</div>'
            '<time datetime="2026-12-18T10:00:00+00:00"></time></div>'
            '<div class="tgme_widget_message" data-post="TradingIL/8" x><div class="tgme_widget_message_text js-message_text">'
            '<b>מדד המחירים לצרכן עלה 0.4% בנובמבר</b><br/>הנתון גבוה מהצפי של הכלכלנים</div>'
            '<time datetime="2026-12-18T11:00:00+00:00"></time></div>')

    def setUp(self):
        from quantbot.monitor import tgnews
        self.n = tgnews
        self.st = MonitorStore(":memory:")
        self.ch = (("TradingIL", "TradingIL", True),)

    def test_promotions_dropped_news_kept(self):
        seen = []
        def summ(post, key, judge=False):
            seen.append((post["id"], judge))
            if post["id"] == 7:
                return {"news": False, "headline": "-"}
            return {"news": True, "headline": "המדד עלה מעל הצפי", "summary": "סיכום.", "tickers": [], "figures": [{"v": "+0.4%", "l": "מדד נובמבר", "d": "pos"}]}
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "k"}):
            self.n.job_tgnews(self.st, fetch=lambda u: self.PAGE, summ=summ, channels=self.ch)
            self.n.job_tgnews(self.st, fetch=lambda u: self.PAGE, summ=summ, channels=self.ch)
        self.assertEqual(sorted(seen), [(7, True), (8, True)])                      # each post checked once
        news = self.n.build_news_part(self.st)["news"]
        self.assertEqual([x["h"] for x in news], ["המדד עלה מעל הצפי"])
        self.assertEqual(news[0]["id"], "TradingIL/8")

    def test_no_key_no_mixed_channel(self):
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": ""}):
            self.n.job_tgnews(self.st, fetch=lambda u: self.PAGE, summ=lambda *a: self.fail("no AI"), channels=self.ch)
        self.assertEqual(self.n.build_news_part(self.st)["news"], [])

    def test_old_table_moves_over(self):
        self.n.ensure_schema(self.st)
        self.st.upsert("tg_news", ["id", "ts", "headline", "summary", "tickers", "figures", "url", "link", "ai"],
                       [{"id": 5, "ts": "2026-12-18T09:00:00", "headline": "ישן", "summary": "", "tickers": "[]", "figures": "[]",
                         "url": "https://t.me/interactiveil/5", "link": "", "ai": 0}])
        self.assertEqual(self.n.build_news_part(self.st)["news"][0]["id"], "interactiveil/5")


class TestAnalyses(unittest.TestCase):
    """The owner's analyses: read from content/analyses, newest first, images copied into the site."""
    def test_load_and_export(self):
        import tempfile
        from pathlib import Path
        from quantbot.monitor import payload
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "index.json").write_text(json.dumps({"analyses": [
                {"id": "a", "ts": "2026-12-18T10:00:00Z", "sym": "TSLA", "img": "analyses/a.jpg"},
                {"id": "b", "ts": "2026-12-19T10:00:00Z", "sym": "SPX", "img": "analyses/b.jpg"}, {"no": "id"}]}), encoding="utf-8")
            (d / "a.jpg").write_bytes(b"jpg")
            with mock.patch.object(payload, "ANALYSES_DIR", d):
                self.assertEqual([a["id"] for a in payload.load_analyses()["analyses"]], ["b", "a"])
            with mock.patch.object(payload, "ANALYSES_DIR", d / "missing"):
                self.assertEqual(payload.load_analyses(), {"analyses": []})


class TestPush(unittest.TestCase):
    """Push: per plan and per switch, videos/analyses always, one message per category, gone devices removed."""
    def setUp(self):
        from quantbot.monitor import push, publish
        self.p = push
        self.st = MonitorStore(":memory:")
        self.cfg = publish.SupabaseCfg("https://x.supabase.co", "anon", "service-secret")

    def test_keys_are_stable_and_public(self):
        a, b = self.p.vapid_public("k1"), self.p.vapid_public("k1")
        self.assertEqual(a, b); self.assertNotEqual(a, self.p.vapid_public("k2")); self.assertEqual(len(a), 87)
        self.assertEqual(self.cfg.public()["push"], self.p.vapid_public("service-secret"))
        self.assertNotIn("service-secret", json.dumps(self.cfg.public()))

    def test_send_rules(self):
        st = self.st
        self.p.run_push(st, self.cfg, [], rest=lambda *a: self.fail("first run sends nothing"))
        since = st.kv_get("push_since")
        today = date.today().isoformat()                               # alerts older than a week are never sent
        st.db.execute("INSERT INTO alert_log (key,date,symbol,sector,type,severity,text,url,logged_at) VALUES "
                      f"('k1','{today}','NVDA','','insider_buy','high','מנכ\"ל קנה',  '', '2999-01-01T00:00:00+00:00'),"
                      f"('k2','{today}','AAPL','','options','medium','פעילות', '', '2999-01-01T00:00:00+00:00')")
        st.db.commit()
        analyses = [{"id": "a", "ts": "2999-01-01T00:00:00Z", "sym": "NBIS", "title": "פריצה"}]
        subs = [{"endpoint": "e-pro", "user_id": "u1", "sub": {"endpoint": "e-pro"}, "prefs": {"insiders": False}},
                {"endpoint": "e-ins", "user_id": "u2", "sub": {"endpoint": "e-ins"}, "prefs": {"analyses": False}},
                {"endpoint": "e-gone", "user_id": "u3", "sub": {"endpoint": "e-gone"}, "prefs": {}}]
        plans = [{"user_id": "u1", "plan": "pro", "status": "active", "current_period_end": "2999-01-01"},
                 {"user_id": "u2", "plan": "insiders", "status": "active", "current_period_end": "2999-01-01"},
                 {"user_id": "u3", "plan": "news", "status": "active", "current_period_end": "2999-01-01"}]
        deleted, sent = [], []
        def rest(url, key, path, method="GET"):
            if method == "DELETE": deleted.append(path); return None
            return subs if path.startswith("push_subs") else plans if path.startswith("subscriptions") else [{"user_id": "u1", "symbols": ["AAPL"]}]
        def send(sub, msg, priv):
            sent.append((sub["endpoint"], msg["tag"])); return 410 if sub["endpoint"] == "e-gone" else 201
        st.kv_set("push_since", since)
        self.p.run_push(st, self.cfg, analyses, rest=rest, send=send)
        got = {e: sorted(t for x, t in sent if x == e) for e in ("e-pro", "e-ins", "e-gone")}
        self.assertEqual(got["e-pro"], ["analyses", "watch"])          # insiders switched off; AAPL in portfolio
        self.assertEqual(got["e-ins"], ["analyses", "insiders"])       # analyses cannot be switched off; no options on this plan
        self.assertEqual(got["e-gone"], ["analyses"])
        self.assertEqual(len(deleted), 1)
        # the owner has no plan row, yet is told about everything (like Pro)
        subs[:] = [{"endpoint": "e-own", "user_id": "u9", "sub": {"endpoint": "e-own"}, "prefs": {}}]
        sent.clear(); st.kv_set("push_since", since)
        self.p.run_push(st, self.cfg, analyses, rest=rest, send=send, owners_fn=lambda u, k: {"u9"})
        self.assertEqual(sorted(t for _, t in sent), ["analyses", "insiders"])


class TestEconCalendar(unittest.TestCase):
    """The official economic calendar: real formats of each agency, one push per event, figures only for their own period."""
    BEA_FULL = """<table><tr><th>Year 2026</th><th></th><th>Release</th></tr>
      <tr><td><div>November 25</div><small>8:30 AM</small></td><td>News</td><td>Personal Income and Outlays, October 2026</td></tr>
      <tr><td><div>December 23</div><small>8:30 AM</small></td><td>News</td><td>GDP (Third Estimate), Industries, Corporate Profits, State GDP, and State Personal Income, 3rd Quarter 2026</td></tr>
      <tr><td><div>December 23</div><small>8:30 AM</small></td><td>News</td><td>Personal Income and Outlays, November 2026</td></tr></table>"""
    BEA_NEXT = """<table><tr><th>Year 2027</th></tr><tr><td>January 28 <small>8:30 AM</small></td><td>News</td><td>GDP (Advance Estimate), 4th Quarter and Year 2026</td></tr></table>"""
    CENSUS = """<table><tr><th>Indicator</th><th>Release Date</th><th>Time</th><th>Period Covered</th></tr>
      <tr><td><a>Advance Report on Durable Goods--Manufacturers' Shipments, Inventories, and Orders</a></td><td>December 23, 2026</td><td>8:30 AM</td><td>November 2026</td></tr>
      <tr><td><a>Preliminary U.S. Imports for Consumption of Steel Products</a></td><td>December 22, 2026</td><td>10:00 AM</td><td>November 2026</td></tr></table>"""
    DOL = "<p>published on a day other than Thursday:</p><td>Release Date</td><td>Release Time</td><td>Wednesday, December 23rd, 2026</td><td>8:30 AM EST</td>"
    FED = json.dumps({"events": [
        {"title": "FOMC Minutes", "time": "2:00 p.m.", "month": "2026-12", "days": "30", "type": "FOMC"},
        {"title": "Holiday - Christmas Day", "time": "", "month": "2026-12", "days": "25", "type": "Other"},
        {"title": "Holiday - Columbus Day", "time": "", "month": "2027-10", "days": "11", "type": "Other"},
        {"title": "Speech - Chair Dana Example", "time": "1:00 p.m.", "month": "2026-12", "days": "22", "type": "Speeches"},
        {"title": "G.17 - Industrial Production and Capacity Utilization", "time": "9:15 a.m.", "month": "2027-01", "days": "15", "type": "Stat"},
        {"title": "H.8 - Assets and Liabilities", "time": "4:15 p.m.", "month": "2026-12", "days": "4, 11", "type": "Stat"}]})
    FOMC = "<h4>2027 FOMC Meetings</h4><b>January</b><div>26-27</div><b>March</b><div>16-17*</div><p>Last Update: December 09, 2026</p>"
    PIO = """<table><tr><td>[Percent change from preceding month]</td></tr><tr><td>{a}</td><td>{b}</td></tr>
      <tr><td>Current-dollar personal income</td><td>0.3</td><td>0.7</td></tr><tr><td>Current-dollar PCE</td><td>0.6</td><td>0.3</td></tr>
      <tr><td>PCE price index</td><td>0.5</td><td>0.3</td></tr><tr><td>PCE price index excluding food and energy</td><td>0.3</td><td>{c}</td></tr></table>
      <p>From the same month one year ago, the <strong>PCE price index</strong> for {b} increased 3.8 percent. Excluding food and energy, the PCE price index increased 3.3 percent from one year ago.</p>"""
    GLANCE = """<h3>GDP (Second Estimate) and Corporate Profits, 3rd Quarter 2026</h3><b>Q3 2026 (2nd)</b><b>+4.3%</b><b>Q2 2026</b><b>+2.2%</b><p>x</p>"""
    M3 = """CATEGORIES\ncat_idx,cat_code,cat_desc,cat_indent\n1,MDM,"Durable Goods",0\n2,DXT,"ex transportation",0\n\nDATA TYPES\ndt_idx,dt_code,dt_desc,dt_unit\n6,MPCNO,"New Orders",PCT\n
TIME PERIODS\nper_idx,per_name\n417,Sep-2026\n418,Oct-2026\n\nNOTES\n"a note"\n\nDATA\nper_idx,cat_idx,dt_idx,geo_idx,is_adj,val\n418,1,6,1,0,9.9\n417,1,6,1,1,2.0\n418,1,6,1,1,0.2\n418,2,6,1,1,0.5\n"""
    CLAIMS = """8:30 A.M. (Eastern) Thursday, December 17, 2026 text WEEK ENDING December 12 December 5 Change November 28 Prior Year1
Initial Claims (SA) 181,000 195,000 -14,000 181,000 224,000 WEEK ENDING December 5 November 28 Change November 21 Prior Year1
Insured Unemployment (SA) 1,683,000 1,653,000 +30,000 1,712,000 1,887,000 """
    NOW = datetime(2026, 12, 21, 21, 0, tzinfo=timezone.utc)

    def setUp(self):
        self.st = MonitorStore(":memory:")
        self.asked, self.down, self.pio_out = [], set(), False

    def net(self, url, data=None):
        import io, zipfile
        self.asked.append(url)
        if any(d in url for d in self.down):
            raise OSError("down")
        for k, v in (("schedule/full", self.BEA_FULL), ("schedule/next-year", self.BEA_NEXT), ("calendar-listview", self.CENSUS), ("claims_arch", self.DOL),
                     ("calendar.json", self.FED), ("fomccalendars", self.FOMC), ("news/glance", self.GLANCE), ("outlays-october-2026", self.PIO.format(a="September", b="October", c="0.3"))):
            if k in url:
                return v.encode()
        if "outlays-november-2026" in url and self.pio_out:
            return self.PIO.format(a="October", b="November", c="0.2").encode()
        if "programCode=M3ADV" in url:
            b = io.BytesIO()
            with zipfile.ZipFile(b, "w") as z:
                z.writestr("M3ADV-mf.csv", self.M3)
            return b.getvalue()
        raise OSError("404")

    def run_job(self, now=None):
        from quantbot.monitor import econ, econ_sources
        with mock.patch.object(econ_sources, "pdf_text", lambda raw: self.CLAIMS), contextlib.redirect_stdout(io.StringIO()):
            econ.job_econ(self.st, fetch=lambda u, d=None: b"%PDF" if "data.pdf" in u else self.net(u, d), now=now or self.NOW)
        return {e["en"]: e for e in econ.econ_block(self.st)["events"]}

    def test_dictionary_covers_every_release(self):
        from quantbot.monitor.econ import translate
        from quantbot.monitor.econ_info import info
        from quantbot.monitor.econ_sources import RELEASES
        self.assertEqual(translate("Core PPI m/m"), "מדד המחירים ליצרן, ליבה (Core PPI), שינוי חודשי")
        for _, url, ms in RELEASES.values():
            self.assertRegex(url, r"^https://[a-z.]+\.gov/")
            for title, imp, _, _ in ms:
                self.assertTrue(translate(title), title)
                self.assertTrue(info(title), title)                     # a tap on the event always explains it
                self.assertIn(imp, ("high", "medium", "low"))

    def test_dates_previous_and_free_tier(self):
        from quantbot.monitor.publish import BASE_KEYS
        ev = self.run_job()
        gdp, pce, dur = ev["GDP Third Estimate"], ev["Core PCE Price Index m/m"], ev["Durable Goods Orders m/m"]
        self.assertEqual((gdp["t"], gdp["p"], gdp["a"], gdp["imp"]), ("2026-12-23T13:30:00Z", "4.3%", "", "medium"))   # against the second estimate
        self.assertEqual((pce["p"], pce["imp"], pce["per"]), ("0.3%", "high", "2026-11"))
        self.assertEqual(ev["Core PCE Price Index y/y"]["p"], "3.3%")
        self.assertEqual((dur["p"], ev["Core Durable Goods Orders m/m"]["p"]), ("0.2%", "0.5%"))       # the adjusted row, not 9.9
        self.assertEqual(ev["FOMC Meeting Minutes"]["t"], "2026-12-30T19:00:00Z")
        self.assertEqual((ev["Speech - Chair Dana Example"]["imp"], ev["Bank Holiday: Christmas Day"]["imp"]), ("high", "holiday"))
        self.assertNotIn("GDP Advance Estimate", ev)                    # a month away: not in this week or the next
        self.assertTrue(all(e["f"] == "" for e in ev.values()))         # no forecast without a licensed source
        self.assertFalse(any("forex" in u.lower() or "faireconomy" in u for u in self.asked))
        self.assertIn("econ", BASE_KEYS)                                # free for everyone

    def test_claims_move_with_the_holiday(self):
        from quantbot.monitor import econ
        self.run_job()
        t = [(e["t"], e["per"], e["p"]) for e in econ.econ_block(self.st)["events"] if e["en"] == "Unemployment Claims"]
        self.assertEqual(t, [("2026-12-17T13:30:00Z", "2026-12-12", "195K"), ("2026-12-23T13:30:00Z", "2026-12-19", "181K"), ("2026-12-31T13:30:00Z", "2026-12-26", "")])

    def test_actual_appears_after_the_release_and_downloads_stop(self):
        self.run_job()
        n = len(self.asked)
        self.run_job(self.NOW + timedelta(minutes=5))
        self.assertEqual(len(self.asked), n)                            # nothing due: not one request
        at = datetime(2026, 12, 23, 13, 31, tzinfo=timezone.utc)
        ev = self.run_job(at)
        self.assertEqual((ev["Core PCE Price Index m/m"]["a"], ev["Core PCE Price Index m/m"].get("wait")), ("", 1))
        self.pio_out = True
        ev = self.run_job(at + timedelta(minutes=5))
        self.assertEqual((ev["Core PCE Price Index m/m"]["a"], ev["Core PCE Price Index m/m"]["p"]), ("0.2%", "0.3%"))
        self.assertEqual(ev["GDP Third Estimate"]["a"], "")             # the page still shows the second estimate: never shown as the third
        self.asked.clear(); self.run_job(at + timedelta(minutes=10))
        self.assertFalse(any("outlays" in u for u in self.asked))

    def test_nothing_is_shown_before_its_time(self):
        self.pio_out = True
        from quantbot.monitor import econ
        self.run_job()
        state = self.st.kv_get(econ.STATE)
        state["vals"]["cpce_mm"]["2026-11"] = 0.2                       # even if the figure is already in our hands
        ev = {e["en"]: e for e in econ.build(state, datetime(2026, 12, 23, 13, 29, tzinfo=timezone.utc))[0]}
        self.assertEqual(ev["Core PCE Price Index m/m"]["a"], "")

    def test_one_source_down_keeps_its_events(self):
        self.run_job()
        self.down = {"bea.gov", "census.gov"}
        ev = self.run_job(self.NOW + timedelta(hours=7))
        self.assertIn("GDP Third Estimate", ev); self.assertIn("Durable Goods Orders m/m", ev)

    def test_everything_down_keeps_the_last_calendar(self):
        from quantbot.monitor import econ
        self.down = {"http"}
        with self.assertRaises(RuntimeError):
            self.run_job()
        self.assertEqual(econ.econ_block(self.st), {})

    def test_bls_figures(self):
        from quantbot.monitor import econ_sources as S
        ser = lambda i, *d: {"seriesID": i, "data": [{"year": y, "period": p, "value": v, "footnotes": [{"code": c} if c else {}]} for y, p, v, c in d]}
        v = S.bls_values(json.dumps({"status": "REQUEST_SUCCEEDED", "Results": {"series": [
            ser("CUSR0000SA0", ("2026", "M11", "337.196", ""), ("2026", "M10", "337.476", ""), ("2026", "M09", "-", "")),
            ser("CUUR0000SA0", ("2026", "M11", "336.040", ""), ("2025", "M11", "324.122", "")),
            ser("CES0000000001", ("2026", "M11", "159209", "P"), ("2026", "M10", "159215", "P")),
            ser("PRS85006092", ("2026", "Q03", "4.9", "R"), ("2026", "Q04", "2.0", "P"))]}}))
        self.assertEqual((v["cpi_mm"], v["cpi_yy"]["2026-11"], v["nfp"]), ({"2026-11": -0.1}, 3.7, {"2026-11": -6}))
        self.assertEqual(v["prod"], {"2026Q3-R": 4.9, "2026Q4-P": 2.0})
        self.assertEqual((S.fmt(-6, "k"), S.fmt(-0.0, "pct"), S.fmt(1191, "ku"), S.fmt(-120.267, "b")), ("-6K", "0.0%", "1.19M", "-120.3B"))

    def test_bls_table_is_sane(self):
        from quantbot.monitor import econ_sources as S
        ev = S.bls_dates()
        for e in ev:
            d = datetime.fromisoformat(e["t"].replace("Z", "+00:00")).astimezone(S.ET)
            self.assertLess(d.weekday(), 5, e); self.assertIn((d.hour, d.minute), ((8, 30), (10, 0)))
        for rel in ("jobs", "cpi", "ppi", "impexp", "jolts"):
            self.assertEqual(len([e for e in ev if e["rel"] == rel and e["t"] >= "2027"]), 12, rel)
            self.assertEqual(len({e["per"] for e in ev if e["rel"] == rel}), len([e for e in ev if e["rel"] == rel]), rel)
        self.assertEqual([e["per"] for e in ev if e["rel"] == "cpi" and e["t"].startswith("2027-01")], ["2026-12"])

    def test_fed_pages(self):
        from quantbot.monitor import econ_sources as S
        f = {(e["rel"], e["t"]): e for e in S.fomc_dates(self.FOMC)}
        self.assertIn(("fomc", "2027-01-27T19:00:00Z"), f); self.assertIn(("fomcsep", "2027-03-17T18:00:00Z"), f)
        self.assertNotIn(("fomcsep", "2027-01-27T19:00:00Z"), f)
        st = "<p>The Committee decided to raise the target range for the federal funds rate by 1/4 percentage point to 4 to 4-1/4 percent, in support.</p>"
        self.assertEqual(S.fomc_value(st, "monetary20261209a.htm"), {"ffr": {"2026-12-09": "4.00%–4.25%"}})
        self.assertEqual(S.fomc_value("<p>maintain the target range for the federal funds rate at 3-1/2 to 3-3/4 percent.</p>", "monetary20260128a.htm")["ffr"]["2026-01-28"], "3.50%–3.75%")
        self.assertIn("הבורסה פתוחה", next(e for e in S.fed_dates(self.FED) if "Columbus" in e.get("en", ""))["he"])

    def test_weeks_and_previous_periods(self):
        from quantbot.monitor import econ, econ_sources as S
        lo, hi = econ.window(datetime(2026, 12, 26, 21, 30, tzinfo=timezone.utc))       # Saturday 23:30 in Israel: still this week
        self.assertEqual((lo.date().isoformat(), hi.date().isoformat()), ("2026-12-13", "2027-01-03"))
        self.assertEqual(econ.window(datetime(2026, 12, 26, 22, 30, tzinfo=timezone.utc))[0].date().isoformat(), "2026-12-20")
        self.assertEqual((S.shift("2027-01"), S.shift("2027Q1"), S.before("gdp", "2027Q1-1", {}), S.before("prod", "2026Q4-R", {})), ("2026-12", "2026Q4", "2026Q4-3", "2026Q4-P"))

    def test_a_treasury_site_that_is_down_leaves_the_others(self):
        from quantbot.monitor import econ_sources as S
        cal = json.dumps([{"datasetId": S.MTS_ID, "date": "2027-01-13", "time": "19:00"}])

        def get(url):
            if "fiscaldata" in url:
                return cal
            raise OSError("Network is unreachable")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            ev = S.fetch_dates("treasury", datetime(2026, 12, 23, tzinfo=timezone.utc), get)
        self.assertEqual(ev, [{"rel": "budget", "t": "2027-01-13T19:00:00Z", "per": "2026-12"}])
        self.assertIn("partly missing", out.getvalue())

    def test_treasury_energy_housing_and_money(self):
        from quantbot.monitor import econ_sources as S
        x = lambda **k: {"cashManagementBill": "No", "securityTerm": "", "originalSecurityTerm": "", "highRate": "", "highYield": "", "highDiscountMargin": "", "competitiveAuctionCloseTime": "", **k}
        held = json.dumps([x(type="Bond", securityTerm="19-Year 11-Month", originalSecurityTerm="20-Year", competitiveAuctionCloseDate="2026-12-22T00:00:00", competitiveAuctionCloseTime="01:00 PM", highYield="5.440"),
                           x(type="Bill", securityTerm="13-Week", originalSecurityTerm="52-Week", competitiveAuctionCloseDate="2026-12-14T00:00:00", highRate="4.280"),
                           x(type="Bill", securityTerm="4-Week", originalSecurityTerm="17-Week", competitiveAuctionCloseDate="2026-12-17T00:00:00", highRate="4.135")])
        xml = "".join(f"<AuctionCalendarDate><SecurityTermWeekYear>{t}</SecurityTermWeekYear><SecurityType>{k}</SecurityType><TIPS>{p}</TIPS><FloatingRate>N</FloatingRate><AuctionDate>{d}</AuctionDate></AuctionCalendarDate>"
                      for t, k, p, d in (("20-Year", "BOND", "N", "2026-12-22"), ("5-Year", "NOTE", "Y", "2026-12-23"), ("2-Year", "NOTE", "N", "2026-12-28")))
        got = {e["en"]: (e["t"], e["he"], e["imp"]) for e in S.auction_dates(xml, held)}
        self.assertEqual(got["20-Year Bond Auction"], ("2026-12-22T18:00:00Z", 'מכרז אג"ח ממשלתיות ל-20 שנה', "medium"))
        self.assertEqual(got["2-Year Note Auction"][:2], ("2026-12-28T18:00:00Z", 'מכרז אג"ח ממשלתיות לשנתיים'))
        self.assertEqual(sorted(got), ["13-Week Bill Auction", "2-Year Note Auction", "20-Year Bond Auction", "5-Year TIPS Auction"])
        self.assertEqual(S.auction_values(held), {"auc:Bond:20-Year": {"2026-12-22": 5.44}, "auc:Bill:13-Week": {"2026-12-14": 4.28}})
        rows = [("FY 2026", "null"), ("November", "173277175122.92"), ("April", "-215024135197.77"), ("FY 2027", "null"), ("November", "182577698476.92"), ("Year-to-Date", "1")]
        self.assertEqual(S.mts_values(json.dumps({"data": [{"record_date": "2026-11-30", "classification_desc": a, "current_month_dfct_sur_amt": b} for a, b in rows]})),
                         {"budget": {"2025-11": -173.3, "2026-04": 215.0, "2026-11": -182.6}})
        oil = "<p>standard release time</p><td>January 15, 2027</td><td>January 21, 2027</td><td>Thursday</td><td>12:00 p.m.</td>"
        d = {e["per"]: e["t"] for e in S.crude_dates(oil, date(2027, 1, 12))}
        self.assertEqual((d["2027-01-08"], d["2027-01-15"]), ("2027-01-13T15:30:00Z", "2027-01-21T17:00:00Z"))
        gas = "<p>standard release time</p><td>December 23, 2026 -</td><td>(Updated)</td><td>Wednesday</td><td>12:00 p.m.</td>"
        d = {e["per"]: e["t"] for e in S.natgas_dates(gas, date(2026, 12, 22))}
        self.assertEqual((d["2026-12-11"], d["2026-12-18"]), ("2026-12-17T15:30:00Z", "2026-12-23T17:00:00Z"))
        self.assertEqual(S.crude_values("<td>2026-Nov</td><td>11/27</td><td>422,194</td><td>2026-Dec</td><td>12/04</td><td>424,555</td><td>12/11</td><td>422,481</td><td>-</td>"),
                         {"crude": {"2026-12-04": 2.361, "2026-12-11": -2.074}})
        pdf = "Table 1. U.S. Petroleum Balance Sheet, Week Ending 12/18/2026 Crude Oil 682.8 685.6 -2.8 -0.4 Commercial (Excluding SPR)1 423.3 422.5 0.8 0.2 424.8 -1.5"
        self.assertEqual(S.crude_overview(pdf), {"crude": {"2026-12-18": 0.8}})
        self.assertRaises(ValueError, S.crude_overview, pdf.replace("0.8 0.2", "5.8 0.2"))
        self.assertEqual((S.fmt(-2.074, "mb"), S.fmt(-55.0, "bcf"), S.fmt(23.6234, "t"), S.fmt(5.44, "pct3")), ("-2.1M", "-55 Bcf", "23.62T", "5.440%"))
        self.assertEqual(S.h6_values("Money Stock Measures<td>Oct. 2026</td><td>20,167.2</td><td>23,532.1</td><td>2</td><td>Nov. 2026</td><td>20,243.7</td><td>23,623.4</td><td>2</td>")["m2"], {"2026-10": 23.5321, "2026-11": 23.6234})
        self.assertEqual(S.hpi_dates("<h3>2026 HPI Release Dates</h3><td>Tuesday, December 29</td><td>Monthly Index</td><td>October 2026</td><h3>2027 HPI Release Dates</h3><p>x</p>"),
                         [{"rel": "hpi", "t": "2026-12-29T14:00:00Z", "per": "2026-10"}])
        head = "hpi_type,hpi_flavor,frequency,level,place_name,place_id,yr,period,index_nsa,index_sa\n"
        self.assertEqual(S.hpi_values(head + "".join(f"traditional,purchase-only,monthly,USA or Census Division,United States,USA,2026,{m},1,{v}\n" for m, v in ((8, 400), (9, 402)))), {"hpi": {"2026-09": 0.5}})

    def test_push_once_before_high_impact(self):
        from quantbot.monitor import econ
        self.run_job()
        t = datetime(2026, 12, 30, 18, 35, tzinfo=timezone.utc)         # 25 minutes before the FOMC minutes
        got = econ.due_alerts(self.st, now=t)
        self.assertEqual(len(got), 1)
        self.assertIn("21:00", got[0][1]); self.assertIn("בעוד 25", got[0][1])
        self.assertEqual(econ.due_alerts(self.st, now=t), [])           # never twice
        self.assertEqual(econ.due_alerts(self.st, now=datetime(2026, 12, 31, 13, 5, tzinfo=timezone.utc)), [])  # claims, medium: no push


class TestGrantTesters(unittest.TestCase):
    """Testers get Pro (not the course) by email; paying members and unregistered emails are left alone."""
    def test_grant_and_revoke(self):
        import importlib.util, sys
        spec = importlib.util.spec_from_file_location("grant_testers", Path(__file__).resolve().parents[1] / "scripts" / "grant_testers.py")
        gt = importlib.util.module_from_spec(spec); spec.loader.exec_module(gt)
        self.assertEqual(gt.parse_emails("A@x.com, b@y.co\nnot-an-email a@x.com"), ["a@x.com", "b@y.co"])
        calls = []
        def call(method, path, body=None, headers=None):
            calls.append((method, path, body))
            if path.startswith("/auth/v1/admin/users"):
                return {"users": [{"email": "a@x.com", "id": "u1"}, {"email": "pay@x.com", "id": "u2"}]}
            if path.startswith("/rest/v1/subscriptions?select"):
                return [{"user_id": "u2", "direct_debit_id": "dd-123", "status": "active"}]
            return None
        done, missing, paying = gt.run(["a@x.com", "pay@x.com", "new@x.com"], "grant", 30, call=call)
        self.assertEqual((done, missing, paying), (["a@x.com"], ["new@x.com"], ["pay@x.com"]))
        row = next(b for m, p, b in calls if m == "POST")[0]
        self.assertEqual((row["user_id"], row["plan"], row["direct_debit_id"], row["status"]), ("u1", "pro", "tester", "active"))
        self.assertFalse(any(m in ("POST", "PATCH") and "u2" in json.dumps(b or {}) + p for m, p, b in calls))   # the payer is untouched
        calls.clear()
        def call2(method, path, body=None, headers=None):
            calls.append((method, path, body))
            if path.startswith("/auth/v1/admin/users"):
                return {"users": [{"email": "a@x.com", "id": "u1"}]}
            if path.startswith("/rest/v1/subscriptions?select"):
                return [{"user_id": "u1", "direct_debit_id": "tester", "status": "active"}]
            return None
        gt.run(["a@x.com"], "revoke", 0, call=call2)
        patch = next((p, b) for m, p, b in calls if m == "PATCH")
        self.assertIn("direct_debit_id=eq.tester", patch[0]); self.assertEqual(patch[1]["status"], "canceled")

    def test_delete_account_sql_is_in_the_one_paste_setup(self):
        root = Path(__file__).resolve().parents[1] / "supabase"
        sql = (root / "setup_all.sql").read_text(encoding="utf-8")
        self.assertIn("delete_my_account", sql)
        self.assertIn("'owner'", sql.split("function public.delete_my_account")[1])           # the owner cannot delete itself
        self.assertIn('sb.rpc("delete_my_account")', (Path(__file__).resolve().parents[1] / "quantbot/monitor/dashboard.html").read_text(encoding="utf-8"))


class TestPriceAlerts(unittest.TestCase):
    """Price alerts: fire once when the price crosses the target in the alert's direction, only to the owner's devices."""
    def setUp(self):
        from quantbot.monitor import push, publish
        self.p = push
        self.cfg = publish.SupabaseCfg("https://x.supabase.co", "anon", "service-secret")

    def test_fire_rules(self):
        alerts = [{"id": 1, "user_id": "u1", "symbol": "AAPL", "target": 200, "dir": "up"},     # 201 >= 200: fires
                  {"id": 2, "user_id": "u1", "symbol": "AAPL", "target": 190, "dir": "down"},   # 201 > 190: waits
                  {"id": 3, "user_id": "u2", "symbol": "NVDA", "target": 150, "dir": "down"},   # 149 <= 150: fires
                  {"id": 4, "user_id": "u3", "symbol": "ZZZZ", "target": 5, "dir": "up"}]       # no price: waits
        subs = [{"endpoint": "a", "user_id": "u1", "sub": {"endpoint": "a"}, "prefs": {}},
                {"endpoint": "b", "user_id": "u2", "sub": {"endpoint": "b"}, "prefs": {"price": False}},
                {"endpoint": "c", "user_id": "u9", "sub": {"endpoint": "c"}, "prefs": {}}]
        patched, sent, asked = [], [], []
        def rest(url, key, path, method="GET", data=None):
            if method == "PATCH": patched.append((path, data)); return None
            if path.startswith("price_alerts"): self.assertIn("fired_at=is.null", path); return alerts
            if path.startswith("push_subs"): self.assertIn("user_id=in.(u1,u2)", path); return subs
            self.fail(path)
        def quotes(syms): asked.append(syms); return {"AAPL": 201.0, "NVDA": 149.0}
        n = self.p.run_price_alerts(self.cfg, rest=rest, send=lambda sub, m, k: sent.append((sub["endpoint"], m)) or 201, quotes=quotes)
        self.assertEqual(n, 2)
        self.assertEqual(asked, [["AAPL", "NVDA", "ZZZZ"]])               # one quote call for every open symbol
        self.assertEqual([p for p, _ in patched], ["price_alerts?id=eq.1", "price_alerts?id=eq.3"])
        self.assertEqual(patched[0][1]["fired_price"], 201.0)
        self.assertEqual([e for e, _ in sent], ["a"])                       # u2 switched price alerts off; u9 has none
        self.assertIn("AAPL", sent[0][1]["title"]); self.assertTrue(sent[0][1]["url"].endswith("#s=AAPL"))

    def test_nothing_open_asks_for_no_prices(self):
        n = self.p.run_price_alerts(self.cfg, rest=lambda *a, **k: [], quotes=lambda s: self.fail("no quotes needed"))
        self.assertEqual(n, 0)


class TestDemoStops(unittest.TestCase):
    """Practice portfolio: stop loss / take profit close the whole position (long and short), saved and pushed once."""
    def setUp(self):
        from quantbot.monitor import push, publish
        self.p = push
        self.cfg = publish.SupabaseCfg("https://x.supabase.co", "anon", "service-secret")

    def test_rules(self):
        pf = {"u": 1, "demo": {"cash": 1000.0, "pos": {
            "AAPL": {"q": 10, "p": 200, "sl": 190, "tp": 230},     # long, 189 <= 190: stop loss
            "NVDA": {"q": -5, "p": 150, "sl": 160, "tp": 120},     # short, 119 <= 120: take profit, covered
            "MSFT": {"q": 2, "p": 400, "sl": 380},                 # 390: waits
            "TSLA": {"q": 1, "p": 300}}, "tr": []}}                # no stops: never touched
        fired = self.p.demo_stops(pf, {"AAPL": 189.0, "NVDA": 119.0, "MSFT": 390.0, "TSLA": 1.0}, 99)
        self.assertEqual([(x["s"], x["w"], x["d"]) for x in fired], [("AAPL", "SL", "S"), ("NVDA", "TP", "B")])
        self.assertEqual(fired[0]["r"], -110.0); self.assertEqual(fired[1]["r"], 155.0); self.assertEqual(fired[1]["k"], "BC")
        self.assertEqual(sorted(pf["demo"]["pos"]), ["MSFT", "TSLA"])
        self.assertEqual(pf["demo"]["cash"], round(1000 + 10 * 189 - 5 * 119, 2))
        self.assertEqual(pf["u"], 99); self.assertEqual(len(pf["demo"]["tr"]), 2)

    def test_run(self):
        rows = [{"user_id": "u1", "updated_at": "2026-12-20T20:00:00+00:00",
                 "portfolio": {"demo": {"cash": 0, "pos": {"AAPL": {"q": 1, "p": 200, "tp": 210}}, "tr": []}}},
                {"user_id": "u2", "updated_at": "x", "portfolio": {"demo": {"pos": {"AAPL": {"q": 1, "p": 200}}}}},
                {"user_id": "u3", "updated_at": "x", "portfolio": None}]
        subs = [{"endpoint": "a", "user_id": "u1", "sub": {"endpoint": "a"}, "prefs": {}}]
        patched, sent = [], []
        def rest(url, key, path, method="GET", data=None):
            if method == "PATCH": patched.append((path, data)); return None
            if path.startswith("watchlists"): return rows
            if path.startswith("push_subs"): self.assertIn("user_id=in.(u1)", path); return subs
            self.fail(path)
        n = self.p.run_demo_stops(self.cfg, rest=rest, send=lambda sub, m, k: sent.append(m) or 201, quotes=lambda s: {"AAPL": 211.0})
        self.assertEqual(n, 1)
        self.assertEqual(len(patched), 1)
        self.assertIn("user_id=eq.u1", patched[0][0]); self.assertIn("updated_at=eq.2026-12-20T20%3A00%3A00%2B00%3A00", patched[0][0])
        self.assertEqual(patched[0][1]["portfolio"]["demo"]["pos"], {})
        self.assertIn("Take Profit", sent[0]["title"]); self.assertTrue(sent[0]["url"].endswith("#s=AAPL"))

    def test_nothing_to_watch(self):
        n = self.p.run_demo_stops(self.cfg, rest=lambda *a, **k: [{"user_id": "u", "portfolio": {"demo": {"pos": {}}}}],
                                  quotes=lambda s: self.fail("no quotes needed"))
        self.assertEqual(n, 0)


class TestStorePush(unittest.TestCase):
    """Store apps: FCM token from the service account (signed JWT), message shape, routing by subscription kind."""
    def test_fcm(self):
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from quantbot.monitor import push
        pem = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
        sa = {"client_email": "bot@p.iam.gserviceaccount.com", "private_key": pem, "project_id": "p", "token_uri": "https://oauth2.googleapis.com/token"}
        sent = []
        push._FCM.clear()
        tok = push._fcm_token(sa, now=1000, post=lambda body: sent.append(body) or {"access_token": "AT", "expires_in": 3600})
        self.assertEqual(tok, "AT"); self.assertIn(b"jwt-bearer", sent[0])
        self.assertEqual(push._fcm_token(sa, now=1100, post=lambda b: self.fail("cached")), "AT")
        m = push.fcm_message("T", {"title": "יומן כלכלי", "body": "בעוד 25 דק׳", "url": push.APP + "#econ", "tag": "econ"})["message"]
        self.assertEqual((m["token"], m["data"]["url"].split("#")[1], m["notification"]["title"]), ("T", "econ", "יומן כלכלי"))
        with mock.patch.object(push, "_send_fcm", return_value=200) as f:
            self.assertEqual(push._send({"fcm": "T", "platform": "ios"}, {"title": "", "body": "", "url": "", "tag": "x"}, None), 200)
            f.assert_called_once()
        with mock.patch.dict(os.environ, {"FIREBASE_SERVICE_ACCOUNT": ""}):
            self.assertEqual(push._send_fcm("T", {}), 0)              # not set up yet: nothing sent, nothing deleted


class TestNewsFeatures(unittest.TestCase):
    """Feature stories (analysis, opinion, explainers) are hidden once from what is stored, and never shown."""
    def test_recheck_hides_features_once(self):
        from quantbot.monitor import tgnews as n
        st = MonitorStore(":memory:"); n.ensure_schema(st)
        st.upsert("tg_posts", ["key", "ch", "pid", "ts", "headline", "summary", "tickers", "figures", "url", "link", "ai", "keep"], [
            {"key": "a/1", "ch": "a", "pid": 1, "ts": "2026-12-19T10:00:00", "headline": "מה מנהלים יודעים על בכירים שמוכרים לפני נפילות",
             "summary": "", "tickers": "[]", "figures": "[]", "url": "", "link": "", "ai": 1, "keep": 1},
            {"key": "a/2", "ch": "a", "pid": 2, "ts": "2026-12-19T11:00:00", "headline": "אנבידיה מזנקת 6% אחרי הדוחות",
             "summary": "", "tickers": "[]", "figures": "[]", "url": "", "link": "", "ai": 1, "keep": 1}])
        calls = []
        cls = lambda items, key: calls.append(len(items)) or {"a/1"}
        self.assertEqual(n.recheck_features(st, "k", cls), 1)
        self.assertEqual(n.recheck_features(st, "k", cls), 0)          # once per rules version
        self.assertEqual(calls, [2])
        self.assertEqual([x["id"] for x in n.build_news_part(st)["news"]], ["a/2"])
        self.assertEqual(n.recheck_features(MonitorStore(":memory:"), "", cls), 0)   # no key: nothing checked


class TestUploadRetry(unittest.TestCase):
    """A passing 503 from Supabase storage is retried; a lasting one still fails the run."""
    def test_price_files_are_sent_in_parallel_and_only_when_changed(self):
        import threading
        from types import SimpleNamespace
        from quantbot.monitor.publish import SupabaseCfg, upload
        sent, lock = [], threading.Lock()

        class S:
            def post(self, url, **kw):
                with lock:
                    sent.append(url.split("/data/")[-1] if "/data/" in url else url)
                return SimpleNamespace(status_code=200, text="")
        cfg, seen = SupabaseCfg("https://p.supabase.co", "a", "s"), {}
        files = {"free/base.json": {"a": 1}, **{f"free/px/S{i}.json": {"c": [i]} for i in range(40)}}
        self.assertEqual(upload(cfg, files, S(), seen), 41)
        self.assertTrue(sent[0].endswith("free/base.json"))
        self.assertEqual(upload(cfg, files, S(), seen), 1)                   # nothing new but the main file
        files["free/px/S3.json"] = {"c": [3, 4]}
        self.assertEqual(upload(cfg, files, S(), seen), 2)
        self.assertEqual(upload(cfg, files, S()), 41)                        # no memory of the last run: everything

    def test_retry(self):
        from quantbot.monitor import publish
        class R:
            def __init__(s, c): s.status_code = c; s.text = ""
        class S:
            def __init__(s, codes): s.codes = list(codes); s.n = 0
            def post(s, *a, **k): s.n += 1; return R(s.codes.pop(0))
        cfg = publish.SupabaseCfg(url="https://x", anon_key="a", service_key="k") if hasattr(publish, "SupabaseCfg") else None
        with mock.patch.object(publish, "sleep", lambda s: None):
            ok = S([503, 503, 200]); self.assertEqual(publish.upload(cfg, {"a.json": {}}, session=ok), 1); self.assertEqual(ok.n, 3)
            bad = S([503, 503, 503, 503])
            with self.assertRaises(RuntimeError):
                publish.upload(cfg, {"a.json": {}}, session=bad)
            self.assertEqual(bad.n, 4)


class TestNewsAiCalls(unittest.TestCase):
    """The AI calls of the news job build their request without errors (a missing name once stopped all news)."""
    def test_requests_build(self):
        from quantbot.monitor import tgnews as n
        reply = json.dumps({"content": [{"type": "text", "text": '{"headline": "כותרת", "summary": "תקציר", "tickers": [], "figures": [], "features": []}'}]}).encode()
        class R:
            def __enter__(s): return s
            def __exit__(s, *a): return False
            def read(s): return reply
        sent = []
        with mock.patch.object(n.urllib.request, "urlopen", lambda req, timeout=0: sent.append(json.loads(req.data)) or R()):
            out = n.summarise({"text": "אנבידיה עלתה 5%", "url": ""}, "k", True)
            n.classify_features([{"key": "a/1", "headline": "h", "summary": ""}], "k")
        self.assertEqual(out["headline"], "כותרת")
        self.assertEqual({b["model"] for b in sent}, {n.MODEL})


class TestNewsVague(unittest.TestCase):
    """Teasers, promotions and anniversary stories: a summary that only describes an article is never shown."""

    def test_vague_and_recheck(self):
        from quantbot.monitor import tgnews as T
        st = MonitorStore(":memory:")
        T.ensure_schema(st)
        rows = [("a", "גילוי סרטן שד", "הכתבה עוסקת בפיתוח שיטה לגילוי סרטן."),
                ("b", "השקעה 24/7", "החברה מודיעה שניתן להשקיע בסופי שבוע. פרטים נוספים על השירות מופיעים באתר החברה."),
                ("c", "אנבידיה עלתה", "המניה עלתה 4% אחרי שהחברה דיווחה על הכנסות של 57 מיליארד דולר.")]
        st.db.executemany("INSERT INTO tg_posts (key, ts, headline, summary, keep) VALUES (?, '2026-12-20', ?, ?, 1)", rows)
        T.recheck_features(st, "k", classify=lambda items, key: set())
        self.assertEqual([r["key"] for r in st.rows("SELECT key FROM tg_posts WHERE keep=1")], ["c"])
        self.assertIn("24/7", T.FEATURE_TEXT)

class TestEarnings(unittest.TestCase):
    """Earnings section: schedule kept per week, results 8-K (item 2.02) found and summarised once, push on a new summary."""
    NOW = __import__("datetime").datetime(2026, 12, 22, 23, 0, tzinfo=__import__("datetime").timezone.utc)   # Tue 18:00 ET

    def setUp(self):
        self.st = MonitorStore(":memory:")
        self.st.upsert("companies", ["symbol", "sector", "cik", "title"],
                       [{"symbol": "AAA", "sector": "technology", "cik": 1, "title": "Aaa Inc"},
                        {"symbol": "BBB", "sector": "energy", "cik": 2, "title": "Bbb Corp"}])
        self.st.upsert("earnings_cal", ["symbol", "next_date", "updated"],
                       [{"symbol": "AAA", "next_date": "2026-12-22", "updated": "x"}, {"symbol": "BBB", "next_date": "2026-12-30", "updated": "x"}])

    def client(self):
        sub = {"filings": {"recent": {"accessionNumber": ["0001-26-1", "0001-26-0"], "form": ["8-K", "8-K"],
                                      "filingDate": ["2026-12-22", "2026-11-01"], "items": ["2.02,9.01", "5.02"],
                                      "primaryDocument": ["aaa-8k.htm", "x.htm"], "reportDate": ["", ""]}}}
        c = mock.Mock()
        c.submissions.return_value = sub
        c.doc_url = EdgarClient.doc_url
        idx = json.dumps({"directory": {"item": [{"name": "aaa-8k.htm", "size": 900}, {"name": "aaa-ex991.htm", "size": 50000}]}})
        c._get.side_effect = lambda url: idx if url.endswith("index.json") else "<p>" + "Revenue was $5.0 billion. " * 40 + "</p>"
        return c

    def test_pick_exhibit_and_strip(self):
        from quantbot.monitor.earnings import pick_exhibit, strip_html
        self.assertEqual(pick_exhibit([("a-8k.htm", 9), ("a-ex99_1.htm", 5), ("R1.htm", 99)], "a-8k.htm"), "a-ex99_1.htm")
        self.assertEqual(pick_exhibit([("a-8k.htm", 9)], "a-8k.htm"), "a-8k.htm")
        self.assertEqual(strip_html("<p>A&amp;B</p><script>x</script>"), "A&B")

    def test_job_summarises_once_and_block(self):
        from quantbot.monitor import earnings as ER
        calls = []
        summ = lambda s, n, t, k: calls.append((s, n)) or {"h": "תוצאות", "rev": "$5.0B", "pts": ["א"]}
        c = self.client()
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "k"}):
            self.assertEqual(ER.job_earn(self.st, c, summ=summ, now=self.NOW), 1)
            self.assertEqual(ER.job_earn(self.st, c, summ=summ, now=self.NOW), 0)     # done once
        self.assertEqual(calls, [("AAA", "Aaa Inc")])
        b = ER.earn_block(self.st, now=self.NOW)
        self.assertEqual(b["today"], "2026-12-22")
        ev = {e["s"]: e for e in b["ev"]}
        self.assertEqual(ev["AAA"]["sum"]["rev"], "$5.0B")
        self.assertTrue(ev["AAA"]["url"].endswith("aaa-ex991.htm"))
        self.assertIsNone(ev["BBB"]["sum"])                       # next week, not due yet
        self.assertEqual(c.submissions.call_count, 1)            # BBB is never checked before its date; AAA once
        self.assertEqual(ER.new_summaries(self.st, "2000-01-01T00:00:00")[0][0], "AAA")

    def test_old_8k_is_not_the_release(self):
        from quantbot.monitor.earnings import find_release
        sub = {"filings": {"recent": {"accessionNumber": ["x"], "form": ["8-K"], "filingDate": ["2026-10-01"], "items": ["2.02"]}}}
        self.assertIsNone(find_release(sub, "2026-12-22"))

    def test_summary_without_key_keeps_link(self):
        from quantbot.monitor import earnings as ER
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": ""}):
            ER.job_earn(self.st, self.client(), summ=lambda *a: self.fail("no AI without a key"), now=self.NOW)
        e = [e for e in ER.earn_block(self.st, now=self.NOW)["ev"] if e["s"] == "AAA"][0]
        self.assertEqual(e["f"], "2026-12-22")
        self.assertIsNone(e["sum"])

    def test_wired(self):
        from quantbot.monitor.server import JOBS
        from quantbot.monitor.push import TAB
        self.assertIn("earn", JOBS)
        self.assertEqual(TAB["reports"], "earn")
        html = (Path(__file__).resolve().parents[1] / "quantbot/monitor/dashboard.html").read_text(encoding="utf-8")
        self.assertIn('["earn","דוחות"]', html)
        self.assertIn("earn:earnView", html)


class TestEarningsVsConsensus(unittest.TestCase):
    """Revenue, EPS and guidance against the consensus taken before the report."""

    def test_compare(self):
        from quantbot.monitor.earnings import compare, verdict_line
        s = {"rev_usd": 11.0e9, "eps_adj": 0.40, "eps_gaap": 0.37, "g_period": "q", "g_rev_lo": 11.5e9, "g_rev_hi": 11.7e9}
        c = compare(s, {"rev": 10.5e9, "eps": 0.40, "rev_next": 12.0e9})
        self.assertEqual(c["rev"]["v"], "beat")
        self.assertEqual((c["eps"]["v"], c["eps"]["k"]), ("inline", "adj"))     # adjusted EPS against the consensus
        self.assertEqual((c["guide"]["v"], c["guide"]["kind"]), ("miss", "rev"))
        self.assertEqual(verdict_line(c), "הכנסות מעל הצפי · רווח בהתאם לצפי · תחזית מתחת לצפי")
        self.assertEqual(compare(s, None), {})

    def test_snapshot_before_and_eps_after(self):
        from quantbot.monitor import earnings as ER
        t = TestEarnings("test_wired"); t.setUp()
        est = mock.Mock()
        est.estimates.return_value = {"rev": 4.0e9, "eps": 1.0}
        est.eps_estimate_reported.return_value = 1.1
        before = __import__("datetime").datetime(2026, 12, 21, 15, 0, tzinfo=__import__("datetime").timezone.utc)
        ER.job_earn(t.st, mock.Mock(**{"submissions.return_value": {}}), now=before, est=est)
        self.assertEqual(est.estimates.call_count, 1)                    # AAA (22.12) yes; BBB (30.12) not yet
        ER.job_earn(t.st, mock.Mock(**{"submissions.return_value": {}}), now=before, est=est)
        self.assertEqual(est.estimates.call_count, 1)                    # once a day
        summ = lambda *a: {"h": "x", "rev": "$5.0B", "rev_usd": 5.0e9, "eps_adj": 0.9, "pts": []}
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "k"}):
            ER.job_earn(t.st, t.client(), summ=summ, now=t.NOW, est=est)
        e = [e for e in ER.earn_block(t.st, now=t.NOW)["ev"] if e["s"] == "AAA"][0]
        self.assertEqual(e["cmp"]["rev"]["v"], "beat")
        self.assertEqual(e["cmp"]["eps"]["e"], 1.0)                       # the snapshot wins over the later figure
        self.assertEqual(e["sum"]["tone"], "")                            # one beat, one miss
        self.assertIn("הכנסות מעל הצפי", ER.new_summaries(t.st, "2000-01-01T00:00:00")[0][1])
