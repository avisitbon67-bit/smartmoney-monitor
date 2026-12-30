"""The deep scan: the full stock page for every listed stock outside the tracked list."""
import json
import unittest
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from quantbot.monitor import deep as D
from quantbot.monitor import wide as W
from quantbot.monitor.config import MonitorConfig
from quantbot.monitor.db import MonitorStore
from quantbot.smartmoney import OptionQuote

TODAY = date(2026, 12, 30)


def store():
    st = MonitorStore(":memory:")
    W.ensure_schema(st)
    st.db.executescript(D.SCHEMA)
    st.upsert("wide_index", ["ticker", "cik", "name", "exchange"], [
        {"ticker": "AAA", "cik": 1, "name": "Alpha Software Inc", "exchange": "Nasdaq"}, {"ticker": "AAA-B", "cik": 1, "name": "Alpha Software Inc", "exchange": "Nasdaq"},
        {"ticker": "FRN", "cik": 2, "name": "Foreign Chips Ltd", "exchange": "NYSE"}, {"ticker": "LLY", "cik": 59478, "name": "ELI LILLY & Co", "exchange": "NYSE"}])
    return st


def fact(tag_rows):
    return {"units": {"USD": [{"start": s, "end": e, "val": v, "filed": "2026-11-01", "form": "10-Q"} for s, e, v in tag_rows]}}


def quarters(vals):
    ends = ["2024-12-31", "2025-03-31", "2025-06-30", "2025-09-30", "2025-12-31", "2026-03-31", "2026-06-30", "2026-09-30"]
    return [((date.fromisoformat(e) - timedelta(days=90)).isoformat(), e, v) for e, v in zip(ends, vals)]


FACTS = {"facts": {"us-gaap": {"Revenues": fact(quarters([100] * 4 + [150] * 4)), "OperatingIncomeLoss": fact(quarters([10] * 4 + [30] * 4)),
                               "NetIncomeLoss": fact(quarters([8] * 4 + [20] * 4))}}}

FORM4 = """<ownershipDocument><issuer><issuerCik>{cik}</issuerCik><issuerTradingSymbol>AAA</issuerTradingSymbol></issuer>
<reportingOwner><reportingOwnerId><rptOwnerCik>77</rptOwnerCik><rptOwnerName>DOE JANE</rptOwnerName></reportingOwnerId>
<reportingOwnerRelationship><isOfficer>1</isOfficer><officerTitle>Chief Executive Officer</officerTitle></reportingOwnerRelationship></reportingOwner>
<nonDerivativeTable><nonDerivativeTransaction><transactionDate><value>2026-12-20-05:00</value></transactionDate>
<transactionCoding><transactionCode>P</transactionCode></transactionCoding><transactionAmounts><transactionShares><value>10000</value></transactionShares>
<transactionPricePerShare><value>50</value></transactionPricePerShare><transactionAcquiredDisposedCode><value>A</value></transactionAcquiredDisposedCode></transactionAmounts>
<postTransactionAmounts><sharesOwnedFollowingTransaction><value>50000</value></sharesOwnedFollowingTransaction></postTransactionAmounts>
</nonDerivativeTransaction></nonDerivativeTable></ownershipDocument>"""


class Client:
    def __init__(self):
        self.docs = {"0000000001-26-000001": FORM4.format(cik="0000000001"), "0000000001-26-000002": FORM4.format(cik="0000000999")}

    def submissions(self, cik):
        r = [("4", "2026-12-21", "0000000001-26-000001", "xslF345X05/a.xml", ""), ("4", "2026-12-20", "0000000001-26-000002", "a.xml", ""),
             ("8-K", "2026-12-10", "0000000001-26-000003", "k.htm", "5.02,9.01"), ("8-K", "2026-11-02", "0000000001-26-000004", "k.htm", "2.02,9.01"),
             ("10-Q", "2026-11-03", "0000000001-26-000005", "q.htm", "")] if cik == 1 else [("20-F", "2026-04-20", "0000000002-26-000001", "f.htm", "")]
        return {"sic": "7372" if cik == 1 else "3674", "filings": {"recent": {k: [x[i] for x in r] for i, k in enumerate(
            ("form", "filingDate", "accessionNumber", "primaryDocument", "items"))}}}

    def doc_url(self, cik, acc, doc):
        return f"doc:{acc}"

    def _get(self, url, cache=False):
        if url.startswith("doc:"):
            return self.docs[url[4:]]
        if "companyfacts" in url:
            return json.dumps(FACTS if "0000000001" in url else {"facts": {"ifrs-full": {
                "Revenue": {"units": {"USD": [{"start": f"{y}-01-01", "end": f"{y}-12-31", "val": v, "filed": f"{y + 1}-04-01"} for y, v in ((2024, 1000), (2025, 1200))]}},
                "ProfitLossFromOperatingActivities": {"units": {"USD": [{"start": "2025-01-01", "end": "2025-12-31", "val": 240, "filed": "2026-04-01"}]}},
                "ProfitLoss": {"units": {"USD": [{"start": "2025-01-01", "end": "2025-12-31", "val": 200, "filed": "2026-04-01"}]}}}}})
        return ""                                    # empty daily lists and feeds


class Prices:
    def fetch(self, syms, period):
        d = pd.bdate_range(end="2026-12-30", periods=900)
        c = pd.Series(np.linspace(20, 60, 900), index=d)
        return {s: pd.DataFrame({"open": c, "high": c + 1, "low": c - 1, "close": c, "volume": 1e6}) for s in syms if s != "FRN"}


def info(syms):
    return {s: {"quoteType": "EQUITY", "currency": "USD", "regularMarketPrice": 60.0, "marketCap": 4000 if s == "FRN" else 1600, "trailingPE": 20,
                "earningsTimestampStart": datetime(2027, 2, 3, 21, tzinfo=ZoneInfo("UTC")).timestamp(), "isEarningsDateEstimate": True, "averageDailyVolume3Month": 1e6} for s in syms}


class TestDeep(unittest.TestCase):
    def fill(self):
        st, cfg, clock, cl = store(), MonitorConfig(sec_user_agent="t t@example.com", options=__import__("quantbot.config", fromlist=["x"]).OptionsCfg(provider="yfinance")), D.Clock(60), Client()
        tick = D.stocks(st, {"LLY"})
        cos = {k["cik"]: s for s, k in tick.items() if k["main"] == s}
        now = datetime(2026, 12, 30, 18, 0, tzinfo=ZoneInfo("America/New_York"))
        self.assertEqual(D.step_lists(cl, st, cos, TODAY, clock), 2)
        D.step_quotes(st, sorted(tick), TODAY, info)
        D.step_prices(st, Prices(), sorted(tick), now, clock, {"AAA": "technology"})
        D.step_facts(cl, st, cos, TODAY, clock)
        D.step_docs(cl, st, clock)
        exp = date(2027, 1, 15)
        chain = lambda s, asof, px, dte: [OptionQuote(s, exp, 60, r, 5000 if r == "C" else 10, 100, 2.0, 2.2, 2.2, px, 0.4) for r in "CP"] if s == "AAA" else []
        D.step_options(st, cfg, sorted(tick), now, clock, chain)
        return st, cfg, tick, D.build(st, cfg, tick, TODAY)

    def test_every_figure_of_the_page(self):
        st, _cfg, tick, parts = self.fill()
        self.assertEqual(set(tick), {"AAA", "AAA-B", "FRN"})                         # the tracked company is left to the bot
        a = parts["deep/AA"]["AAA"]
        self.assertEqual(a["x"], "technology")
        self.assertAlmostEqual(a["fund"]["revenue_growth_ttm"], 0.5)
        self.assertAlmostEqual(a["fund"]["op_margin"], 0.2)
        self.assertAlmostEqual(a["fund"]["pe"], 20)
        self.assertEqual(a["ins"]["buy"], 500000)                                    # the second Form 4 is about another company
        self.assertEqual(a["ins"]["l"][0]["owner"], "DOE JANE")
        self.assertEqual([e["t"] for e in a["ev"]], ["מינוי, עזיבה או שכר של מנהלים ודירקטורים", "פרסום תוצאות כספיות"])
        self.assertEqual((a["rep"]["next"], a["rep"]["last"]["filing_date"]), ("2027-02-03", "2026-11-03"))
        self.assertEqual(a["opt"]["n_flagged"], 1)
        self.assertEqual(a["tech"]["trend"], "up")
        self.assertIsNotNone(a["sc"]["total"])
        self.assertIsNone(a["sc"]["institutional"])                                  # not known stays empty, never zero
        self.assertTrue(any("קנה בשוק" in x["text"] for x in a["al"]))
        self.assertFalse(any("ראשונה ב-12" in x["text"] for x in a["al"]))           # 90 days of filings cannot tell that
        self.assertEqual(parts["deep/AA"]["AAA-B"]["ins"]["buy"], 500000)            # the second share class

    def test_foreign_company_uses_its_yearly_report(self):
        f = self.fill()[3]["deep/FR"]["FRN"]
        self.assertEqual(f["fund"]["ann"], 1)
        self.assertAlmostEqual(f["fund"]["revenue_growth_ttm"], 0.2)
        self.assertAlmostEqual(f["fund"]["op_margin"], 0.2)
        self.assertAlmostEqual(f["fund"]["pe"], 20)
        self.assertNotIn("tech", f)

    def test_uneven_quarters_and_banks(self):
        def f(rows):
            return {"units": {"USD": [{"start": a, "end": b, "val": v, "filed": "2026-11-05"} for a, b, v in rows]}}
        # first quarter of 16 weeks: year 2025 = 1000, 40 weeks of 2026 = 900 against 750 a year before
        rows = [("2025-01-01", "2025-12-28", 1000), ("2025-12-29", "2026-10-04", 900), ("2025-01-01", "2025-10-05", 750), ("2024-01-01", "2024-12-31", 800), ("2024-01-01", "2024-10-06", 600)]
        js = {"facts": {"us-gaap": {"Revenues": f(rows), "OperatingIncomeLoss": f([(a, b, v / 10) for a, b, v in rows])}}}
        got = D.fundamentals_of(D.read_facts(js, TODAY), "consumer_discretionary", {}, [], None)
        self.assertAlmostEqual(got["revenue_growth_ttm"], 1150 / 950 - 1)
        self.assertAlmostEqual(got["op_margin"], 0.1)
        bank = {"facts": {"us-gaap": {"RevenueFromContractWithCustomerExcludingAssessedTax": fact(quarters([10] * 8)), "NoninterestIncome": fact(quarters([20] * 8)),
                                      "InterestIncomeExpenseNet": fact(quarters([80] * 4 + [100] * 4))}}}
        self.assertAlmostEqual(D.fundamentals_of(D.read_facts(bank, TODAY, "financials"), "financials", {}, [], None)["revenue_growth_ttm"], 0.2)
        del bank["facts"]["us-gaap"]["InterestIncomeExpenseNet"]                     # fees alone are not the bank's revenue
        self.assertEqual(D.read_facts(bank, TODAY, "financials"), {})

    def test_second_run_reads_nothing_twice(self):
        st, cfg, tick, _ = self.fill()
        cos = {k["cik"]: s for s, k in tick.items() if k["main"] == s}
        self.assertEqual(D.step_lists(Client(), st, cos, TODAY, D.Clock(60)), 0)
        self.assertEqual(D.step_facts(Client(), st, cos, TODAY, D.Clock(60)), 0)
        self.assertEqual(D.step_docs(Client(), st, D.Clock(60)), 0)

    def test_options_wait_for_the_close(self):
        st, cfg, tick, _ = self.fill()
        self.assertEqual(D.step_options(st, cfg, sorted(tick), datetime(2026, 12, 30, 11, 0, tzinfo=ZoneInfo("America/New_York")), D.Clock(60)), 0)

    def test_a_refusal_is_not_a_stock_without_options(self):
        self.assertEqual(D.expirations({"optionChain": {"result": [{"expirationDates": []}]}}), [])
        self.assertEqual(D.expirations({"optionChain": {"result": [{"expirationDates": [1799971200]}]}}), ["2027-01-15"])
        for js in ({"finance": {"result": None, "error": {"code": "Unauthorized"}}}, {"optionChain": {"result": []}}, {}):
            self.assertRaises(D.NoAnswer, D.expirations, js)

    def test_sectors_shards_and_funds_turns(self):
        for sic, sec in ((2834, "health_care"), (7372, "technology"), (6022, "financials"), (6798, "real_estate"), (4911, "utilities"), (1311, "energy"), (3711, "consumer_discretionary"), (0, "")):
            self.assertEqual(D.sector_of_sic(sic), sec)
        self.assertEqual([D.shard_of(s) for s in ("F", "SOFI", "A-B")], ["F_", "SO", "A_"])
        self.assertTrue(D.funds_due(None, TODAY))
        self.assertFalse(D.funds_due("2026-12-20", TODAY))
        self.assertTrue(D.funds_due("2027-02-10", date(2027, 2, 12)))


if __name__ == "__main__":
    unittest.main()
