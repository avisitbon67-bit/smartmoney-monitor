"""Offline tests for the SmartMoney monitor (fake SEC, fake options provider, local HTTP server)."""
from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.request
from datetime import date, timedelta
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


def make_cfg(tmp: Path) -> MonitorConfig:
    cfg = MonitorConfig(sec_user_agent="Test test@example.com", db_path=str(tmp / "m.sqlite"), cache_dir=str(tmp / "cache"))
    cfg.universe = {"technology": ["EXMP"]}
    cfg.funds = {"999": "Big Fund"}
    cfg.alerts.fund_min_value_usd = 1
    cfg.alerts.options_premium_usd = 100_000
    return cfg


class TestParsing(unittest.TestCase):
    def test_default_universe_is_11_sectors_by_15_unique(self):
        self.assertEqual(len(DEFAULT_UNIVERSE), 11)
        for sec, syms in DEFAULT_UNIVERSE.items():
            self.assertEqual(len(syms), 15, sec)
        self.assertEqual(len(all_symbols(DEFAULT_UNIVERSE)), 165)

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
        self.sched = Scheduler(self.cfg, client=self.client, options_provider=FakeOptions())

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def run_all(self):
        for job in ("insiders", "holders", "funds_13f", "options", "reports"):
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
        for t in ("holder_13g", "fund_add", "options", "report_quarterly", "report_earnings"):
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
        self.assertIn(b"/api/data", body)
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
        self.sched = Scheduler(self.cfg, client=client, options_provider=FakeOptions())

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_cloud_run_respects_intervals(self):
        from datetime import datetime, timezone
        from quantbot.monitor.cli import cloud_run
        t0 = datetime(2026, 12, 8, 15, 0, tzinfo=timezone.utc)          # 10:00 New York: market open
        self.assertEqual(cloud_run(self.cfg, self.store, self.sched, now=t0),
                         ["insiders", "holders", "funds_13f", "options", "reports"])
        self.assertEqual(cloud_run(self.cfg, self.store, self.sched, now=t0 + timedelta(minutes=10)), [])
        ran = cloud_run(self.cfg, self.store, self.sched, now=t0 + timedelta(minutes=31))
        self.assertEqual(ran, ["insiders", "options"])                     # 30-minute jobs only
        nxt = self.store.kv_get("cloud_next_run")
        self.assertEqual(set(nxt), {"insiders", "holders", "funds_13f", "options", "reports"})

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
        self.assertEqual(len(p["companies"]), 165)
        self.assertTrue(p["alerts"])
        p["insiders"][0]["owner"] = "</script><script>alert(1)</script>"
        html = render_html(p)
        self.assertNotIn("</script><script>alert(1)", html)
        self.assertEqual(html.count("</script>"), 1)
        store.close()


if __name__ == "__main__":
    unittest.main()
