"""Following hundreds of 13F filers: the list from SEC's data set, what is stored, what the phone gets, the alerts."""
import io
import json
import unittest
import zipfile
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

from quantbot.monitor import funds as F
from quantbot.monitor.config import AlertCfg, MonitorConfig, load_monitor_config
from quantbot.monitor.db import MonitorStore
from quantbot.monitor.payload import build_alerts
from quantbot.monitor.push import collect
from quantbot.monitor.trackrecord import log_alerts


def dataset():
    t = {"SUBMISSION": "ACCESSION_NUMBER\tFILING_DATE\tSUBMISSIONTYPE\tCIK\tPERIODOFREPORT\n"
                       "a1\t14-NOV-2026\t13F-HR\t0000000011\t30-SEP-2026\na2\t13-NOV-2026\t13F-HR\t0000000022\t30-SEP-2026\n"
                       "a3\t13-NOV-2026\t13F-NT\t0000000033\t30-SEP-2026\na4\t10-NOV-2026\t13F-HR\t0000000044\t30-SEP-2026\n",
         "COVERPAGE": 'ACCESSION_NUMBER\tFILINGMANAGER_NAME\na1\tHUGE "BANK" CORP\na2\tThird Point LLC\na3\tNotice Co\na4\tMid Asset Mgmt\n',
         "SUMMARYPAGE": "ACCESSION_NUMBER\tTABLEVALUETOTAL\na1\t900\na2\t5\na4\t100\n"}
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for k, v in t.items():
            z.writestr(f"{k}.tsv", v)
    b.seek(0)
    return b


def row(cik, sym, kind, delta, period="2026-09-30", filed="2026-11-13"):
    return {"fund_cik": str(cik), "fund": f"F{cik}", "symbol": sym, "period": period, "filing_date": filed, "kind": kind,
            "value": 1e9 + delta, "prev_value": 1e9, "change_pct": 0.5 if delta > 0 else -0.5}


class TestFunds(unittest.TestCase):
    def test_newest_data_set(self):
        html = '<a href="/files/x/01jun2026-31aug2026_form13f.zip">a</a><a href="/files/y/01sep2026-30nov2026_form13f.zip">b</a>'
        self.assertEqual(F.newest_dataset(html), "https://www.sec.gov/files/y/01sep2026-30nov2026_form13f.zip")
        self.assertIsNone(F.newest_dataset("nothing"))

    def test_configured_then_famous_then_largest(self):
        chosen, stars = F.choose(F.read_filers(dataset()), {"44": "Mine", "7": "Stopped filing"}, 3)
        self.assertEqual(chosen, {"44": "Mine", "22": "Third Point LLC", "11": 'HUGE "BANK" CORP'})
        self.assertEqual(stars, ["44", "22"])

    def test_live_config_follows_300(self):
        self.assertEqual(load_monitor_config("monitor.example.toml").max_funds, 300)

    def test_phone_file_counts_all_and_stays_small(self):
        rows = [row(c, f"S{s}", "add" if (c + s) % 3 else "trim", (c + 1) * 1e6) for s in range(501) for c in range(300)]
        out = F.for_phone(rows, {str(c) for c in range(60)})
        self.assertEqual(sum(out["breadth"]["S0"].values()), 300)
        self.assertEqual((out["n_funds"], len(out["funds"])), (300, 501 * 14))
        self.assertLess(len(json.dumps(out)), 3_000_000)

    def test_alert_bar_scales_and_is_sent_once(self):
        cfg = SimpleNamespace(alerts=AlertCfg())
        base = {k: [] for k in ("insiders", "holders", "options", "reports")}
        base.update(companies={"AAA": {}, "BBB": {}}, fundamentals={})
        today = datetime.now(timezone.utc).date()
        fd = today.isoformat()
        fs = [row(c, "AAA", "add", 1e8, filed=fd) for c in range(40)] + [row(c, "BBB", "add", 1e8, filed=fd) for c in range(5)]
        fs += [row(c, "AAA", "hold", 0, filed=fd) for c in range(40, 300)]
        al = [a for a in build_alerts({**base, "funds": fs}, cfg, today) if a["type"] == "funds_flow"]
        self.assertEqual([(a["symbol"], a["severity"]) for a in al], [("AAA", "high")])
        st = MonitorStore(":memory:")
        self.assertEqual(log_alerts(st, al), 1)
        self.assertEqual(log_alerts(st, [{**al[0], "date": (today + timedelta(days=1)).isoformat()}]), 0)
        since = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        self.assertEqual(len(collect(st, since, [])["inst"]), 1)
        st.db.execute("UPDATE alert_log SET date='2026-01-01'")
        self.assertEqual(collect(st, since, [])["inst"], [])

    def test_job_follows_the_list_and_stores_tracked_companies_only(self):
        import tempfile
        from pathlib import Path
        from quantbot.edgar import EdgarClient
        from quantbot.monitor import collectors as C
        from quantbot.monitor.payload import build_payload
        from tests.test_monitor import FakeSession, make_cfg, routes
        with tempfile.TemporaryDirectory() as t:
            cfg = make_cfg(Path(t)); cfg.max_funds = 5
            ses = FakeSession(routes())
            client = EdgarClient(cfg.sec_user_agent, cache_dir=None, session=ses, min_interval=0)
            st = MonitorStore(":memory:")
            st.kv_set("funds_src", ["x"]); st.set_cusip_map({"EX0001": "EXMP"})
            st.kv_set("funds_list", {"999": "Big Fund LP"})           # SEC's page is not reachable here: the list is kept
            C.sync_companies(client, st, cfg)
            self.assertEqual(C.job_funds(client, st, cfg), 2)
            self.assertEqual({r["cusip"] for r in st.rows("SELECT cusip FROM inst_holding")}, {"EX0001"})
            n = len(ses.calls)
            C.job_funds(client, st, cfg)
            self.assertFalse([u for _m, u, _k in ses.calls[n:] if "infotable" in u])
            self.assertEqual(build_payload(st, cfg)["funds"][0]["fund"], "Big Fund LP")
            st.close()

    def test_names_match_the_stock_and_not_its_etfs(self):
        from quantbot.monitor.parsing import strict_cusips
        co = {"IVZ": "Invesco Ltd.", "DHI": "HORTON D R INC /DE/", "SCHW": "SCHWAB CHARLES CORP", "GWW": "W.W. GRAINGER, INC.", "SO": "SOUTHERN CO",
              "XOM": "ExxonMobil Holdings Corp", "AMAT": "APPLIED MATERIALS INC /DE", "WMB": "WILLIAMS COMPANIES, INC."}
        names = {"G491BT108": "INVESCO LTD", "46090E103": "INVESCO QQQ TR", "23331A109": "D R HORTON INC", "808513105": "CHARLES SCHWAB CORP",
                 "384802104": "WW GRAINGER INC", "842587107": "SOUTHERN CO", "84265V105": "SOUTHERN COPPER CORP", "30231G102": "EXXON MOBIL CORP",
                 "30231G902": "EXXON MOBIL CORP", "969457100": "WILLIAMS COS INC"}
        got = strict_cusips({k: {v: 9} for k, v in names.items()}, co)
        self.assertEqual(got, {"G491BT108": "IVZ", "23331A109": "DHI", "808513105": "SCHW", "384802104": "GWW", "842587107": "SO",
                               "30231G102": "XOM", "969457100": "WMB"})

    def test_split_and_changed_cusip_are_not_trades(self):
        from quantbot.monitor.parsing import fund_changes
        def h(cik, per, cusip, shares, price):
            return {"filer_cik": str(cik), "filer_name": "", "period": per, "filing_date": per, "cusip": cusip, "shares": shares, "value": shares * price}
        rows = []
        for c in range(12):
            rows += [h(c, "2026-06-30", "S", 100, 400), h(c, "2026-09-30", "S", 400 if c else 800, 100)]      # 4:1 split; fund 0 doubled
            rows += [h(c, "2026-06-30", "N", 5, 10)] + [h(c, "2026-09-30", "N", 5, 10), h(c, "2026-09-30", "X", 10, 50)]
            rows += [h(c, "2026-09-30", "E", 10, 777)] if c else []                                                       # an ETF by the same name
        out = fund_changes(rows, {"S": "SPL", "X": "XOM", "N": "NNN", "E": "SPL"}, lambda s, d: {"SPL": 100, "XOM": 50, "NNN": 10}[s])
        k = {(r["fund_cik"], r["symbol"]): r["kind"] for r in out}
        self.assertEqual((k["0", "SPL"], k["1", "SPL"], k["1", "XOM"], k["1", "NNN"]), ("add", "hold", "first_report", "hold"))

    def test_split_refreshes_the_stored_price_history(self):
        import tempfile
        from pathlib import Path
        from quantbot.monitor import collectors as C
        from tests.test_monitor import FakePrices, make_cfg
        with tempfile.TemporaryDirectory() as t:
            cfg, st, p = make_cfg(Path(t)), MonitorStore(":memory:"), FakePrices()
            st.set_companies([{"symbol": "EXMP", "sector": "technology", "cik": 1, "title": "Example"}])
            C.job_prices(st, cfg, p)
            want = st.closes(["EXMP"])["EXMP"]["close"].iloc[0]
            st.db.execute("UPDATE px_daily SET close=close*4 WHERE symbol='EXMP'")
            asked, f = [], p.fetch
            p.fetch = lambda syms, period: (asked.append((tuple(syms), period)), f(syms, period))[1]
            C.job_prices(st, cfg, p)
            self.assertIn((("EXMP",), "5y"), asked)
            self.assertAlmostEqual(st.closes(["EXMP"])["EXMP"]["close"].iloc[0], want, delta=want * .05)

    def test_one_sided_quarter_is_hidden_and_reported(self):
        from quantbot.monitor.parsing import drop_id_changes
        out = drop_id_changes([row(c, "AAA", "add", 1e8) for c in range(40)] + [row(c, "BBB", "add" if c % 2 else "trim", 1e8) for c in range(40)])
        p = F.for_phone(out, set())
        self.assertEqual((p["hidden"], list(p["breadth"]), p["periods"]), (["AAA"], ["BBB"], {"2026-09-30": 40}))

    def test_daily_data_check(self):
        import pandas as pd
        from quantbot.monitor import admin, datacheck as DC
        self.assertEqual([DC.quarter_due(date(*d)) for d in ((2026, 12, 26), (2027, 2, 10), (2027, 2, 25), (2027, 5, 25))],
                         ["2026-09-30", "2026-09-30", "2026-12-31", "2027-03-31"])
        ix = pd.bdate_range(end="2026-12-24", periods=20)
        px = lambda *tail: pd.DataFrame({"close": [100.0] * (20 - len(tail)) + list(tail)}, index=ix)
        core = {"companies": {"AAA": {}, "BBB": {}}}
        inst = {"breadth": {"AAA": {}, "BBB": {}}, "n_funds": 298, "periods": {"2026-09-30": 298}, "hidden": []}
        ins = [{"symbol": "AAA", "code": "P", "value": 1e6, "price": 100, "txn_date": "2026-12-22", "filing_date": "2026-12-23"}]
        fol = {str(i): "x" for i in range(300)}
        args = (fol, {"AAA": px(), "BBB": px()}, date(2026, 12, 26), date(2026, 12, 24))
        self.assertEqual(DC.check(core, inst, ins, *args), {})
        broken = DC.check(core, {**inst, "breadth": {"AAA": {}}, "n_funds": 100, "periods": {"2024-06-30": 100}, "hidden": ["XOM"]},
                          [{**ins[0], "price": 1000}], fol, {"AAA": px(25.0)}, date(2026, 12, 26), date(2026, 12, 24))
        self.assertEqual(set(broken), {"funds_hidden", "funds_few", "funds_none", "funds_late", "px_old", "px_jump", "ins_price"})
        st = MonitorStore(":memory:")
        st.kv_set("datacheck", {"session": "x", "found": {"px_old": "מחירים"}})
        self.assertEqual(admin._faults(st), {"data:px_old": "מחירים"})

    def test_trades_in_another_company_move_to_it(self):
        from quantbot.monitor.collectors import fix_issuers
        st = MonitorStore(":memory:")
        st.set_companies([{"symbol": s, "sector": "", "cik": c, "title": s} for s, c in (("BRK-B", 1067983), ("DAL", 27904), ("BX", 1393818))])
        r = {"idx": 0, "code": "P", "value": 1e6, "filing_date": "2026-12-18"}
        st.upsert_insider([{**r, "accession": "0-1", "symbol": "BRK-B", "issuer_cik": "0000027904"}, {**r, "accession": "0-2", "symbol": "BRK-B", "issuer_cik": "0001067983"},
                           {**r, "accession": "0-3", "symbol": "BX", "issuer_cik": "0002046386"}])
        log_alerts(st, [{"type": "insider_buy", "symbol": "BRK-B", "date": "2026-12-18", "severity": "high", "text": "", "url": f"https://sec/{a}/x"} for a in ("01", "02")])
        self.assertEqual((fix_issuers(st), fix_issuers(st)), (2, 0))
        self.assertEqual({x["accession"]: x["symbol"] for x in st.rows("SELECT * FROM insider_txn")}, {"0-1": "DAL", "0-2": "BRK-B", "0-3": "#2046386"})
        self.assertEqual([x["url"] for x in st.rows("SELECT url FROM alert_log")], ["https://sec/02/x"])


if __name__ == "__main__":
    unittest.main()
