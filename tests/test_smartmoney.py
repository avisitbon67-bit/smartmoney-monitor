import math
import tempfile
import unittest
import xml.etree.ElementTree as ET
from datetime import date, timedelta
from pathlib import Path

from quantbot.config import Config, InsiderCfg, InstitutionCfg, OptionsCfg
from quantbot.edgar import parse_13f_info_table, parse_form4
from quantbot.smartmoney import (OptionQuote, OverlayEngine, classify_routine, detect_unusual, insider_score,
                                 institution_scores, role_of)
from quantbot.store import INSIDER_COLS, Store

ASOF = date(2024, 6, 14)

FORM4 = """<?xml version="1.0"?>
<ownershipDocument>
  <schemaVersion>X0508</schemaVersion><documentType>4</documentType><periodOfReport>2024-06-10</periodOfReport>
  <aff10b5One>0</aff10b5One>
  <issuer><issuerCik>0000012345</issuerCik><issuerName>Example Corp</issuerName>
    <issuerTradingSymbol>exmp</issuerTradingSymbol></issuer>
  <reportingOwner>
    <reportingOwnerId><rptOwnerCik>0001111111</rptOwnerCik><rptOwnerName>Doe Jane</rptOwnerName></reportingOwnerId>
    <reportingOwnerRelationship><isDirector>0</isDirector><isOfficer>1</isOfficer>
      <isTenPercentOwner>0</isTenPercentOwner><officerTitle>Chief Executive Officer</officerTitle>
    </reportingOwnerRelationship>
  </reportingOwner>
  <nonDerivativeTable>
    <nonDerivativeTransaction>
      <securityTitle><value>Common Stock</value></securityTitle>
      <transactionDate><value>2024-06-10</value></transactionDate>
      <transactionCoding><transactionFormType>4</transactionFormType><transactionCode>P</transactionCode></transactionCoding>
      <transactionAmounts>
        <transactionShares><value>10,000</value></transactionShares>
        <transactionPricePerShare><value>25.50</value></transactionPricePerShare>
        <transactionAcquiredDisposedCode><value>A</value></transactionAcquiredDisposedCode>
      </transactionAmounts>
      <postTransactionAmounts><sharesOwnedFollowingTransaction><value>150000</value></sharesOwnedFollowingTransaction></postTransactionAmounts>
    </nonDerivativeTransaction>
    <nonDerivativeTransaction>
      <transactionDate><value>2024-06-11</value></transactionDate>
      <transactionCoding><transactionCode>A</transactionCode></transactionCoding>
      <transactionAmounts>
        <transactionShares><value>5000</value></transactionShares>
        <transactionPricePerShare><value>0</value></transactionPricePerShare>
        <transactionAcquiredDisposedCode><value>A</value></transactionAcquiredDisposedCode>
      </transactionAmounts>
    </nonDerivativeTransaction>
    <nonDerivativeTransaction>
      <transactionDate><value>2024-06-12</value></transactionDate>
      <transactionCoding><transactionCode>S</transactionCode></transactionCoding>
      <transactionAmounts>
        <transactionShares><value>2000</value><footnoteId id="F1"/></transactionShares>
        <transactionPricePerShare><value>26.00</value></transactionPricePerShare>
        <transactionAcquiredDisposedCode><value>D</value></transactionAcquiredDisposedCode>
      </transactionAmounts>
    </nonDerivativeTransaction>
  </nonDerivativeTable>
  <derivativeTable><derivativeTransaction><transactionCoding><transactionCode>M</transactionCode></transactionCoding>
  </derivativeTransaction></derivativeTable>
  <footnotes><footnote id="F1">Sold under a Rule 10b5-1 trading plan adopted on March 1, 2024.</footnote></footnotes>
</ownershipDocument>"""

INFO_TABLE = """<?xml version="1.0"?>
<informationTable xmlns="http://www.sec.gov/edgar/document/thirteenf/informationtable">
  <infoTable><nameOfIssuer>EXAMPLE CORP</nameOfIssuer><titleOfClass>COM</titleOfClass><cusip>aaa111</cusip>
    <value>1000</value><shrsOrPrnAmt><sshPrnamt>600</sshPrnamt><sshPrnamtType>SH</sshPrnamtType></shrsOrPrnAmt>
    <investmentDiscretion>SOLE</investmentDiscretion></infoTable>
  <infoTable><nameOfIssuer>EXAMPLE CORP</nameOfIssuer><titleOfClass>COM</titleOfClass><cusip>AAA111</cusip>
    <value>500</value><shrsOrPrnAmt><sshPrnamt>300</sshPrnamt><sshPrnamtType>SH</sshPrnamtType></shrsOrPrnAmt>
    <investmentDiscretion>DFND</investmentDiscretion></infoTable>
  <infoTable><nameOfIssuer>OTHER INC</nameOfIssuer><cusip>BBB222</cusip><value>700</value>
    <shrsOrPrnAmt><sshPrnamt>50</sshPrnamt><sshPrnamtType>SH</sshPrnamtType></shrsOrPrnAmt><putCall>Put</putCall></infoTable>
  <infoTable><nameOfIssuer>BOND CO</nameOfIssuer><cusip>CCC333</cusip><value>900</value>
    <shrsOrPrnAmt><sshPrnamt>900</sshPrnamt><sshPrnamtType>PRN</sshPrnamtType></shrsOrPrnAmt></infoTable>
</informationTable>"""


def ins(acc="A1", owner="1", value=300_000.0, days_ago=3, title="Chief Executive Officer", code="P", ad="A",
        idx=0, txn=None, sym="EXMP", **kw):
    fd = ASOF - timedelta(days=days_ago)
    row = dict(accession=acc, idx=idx, symbol=sym, issuer_cik="12345", owner_cik=owner, owner_name=f"Owner {owner}",
               is_officer=1, is_director=0, is_ten_pct=0, officer_title=title,
               txn_date=(txn or fd - timedelta(days=1)).isoformat(), filing_date=fd.isoformat(), code=code,
               acq_disp=ad, shares=value / 20.0, price=20.0, value=value, owned_after=0.0, is_10b5_1=0)
    row.update(kw)
    return row


class TestParsers(unittest.TestCase):
    def test_form4_rows(self):
        rows = parse_form4(FORM4, "2024-06-12", "0000012345-24-000001")
        self.assertEqual(len(rows), 3, "derivative transactions are not parsed")
        buy, award, sale = rows
        self.assertEqual((buy["symbol"], buy["code"], buy["acq_disp"]), ("EXMP", "P", "A"))
        self.assertAlmostEqual(buy["value"], 255_000.0)
        self.assertEqual((buy["owner_cik"], buy["is_officer"], buy["officer_title"]),
                         ("0001111111", 1, "Chief Executive Officer"))
        self.assertEqual(buy["owned_after"], 150_000.0)
        self.assertEqual(buy["is_10b5_1"], 0)
        self.assertEqual(award["code"], "A")
        self.assertEqual((sale["code"], sale["acq_disp"], sale["is_10b5_1"]), ("S", "D", 1))
        self.assertEqual([r["idx"] for r in rows], [0, 1, 2])
        self.assertEqual(parse_form4(FORM4, "2024-06-12", "x", symbol="abc")[0]["symbol"], "ABC")

    def test_form4_without_table_and_garbage(self):
        self.assertEqual(parse_form4("<ownershipDocument><issuer/></ownershipDocument>", "2024-01-01", "x"), [])
        with self.assertRaises(ET.ParseError):
            parse_form4("<not xml", "2024-01-01", "x")

    def test_entity_declarations_are_rejected(self):
        evil = '<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY a "aaaa">]><ownershipDocument>&a;</ownershipDocument>'
        with self.assertRaises(ET.ParseError):
            parse_form4(evil, "2024-01-01", "x")
        with self.assertRaises(ET.ParseError):
            parse_13f_info_table(evil)

    def test_13f_aggregation_skips_options_and_bonds(self):
        t = parse_13f_info_table(INFO_TABLE)
        self.assertEqual(set(t), {"AAA111"})
        self.assertEqual(t["AAA111"]["shares"], 900.0)
        self.assertEqual(t["AAA111"]["value"], 1500.0)
        self.assertEqual(t["AAA111"]["issuer"], "EXAMPLE CORP")


class TestRoles(unittest.TestCase):
    def test_role_detection(self):
        self.assertEqual(role_of({"officer_title": "Chief Executive Officer"}), "ceo")
        self.assertEqual(role_of({"officer_title": "President & CEO"}), "ceo")
        self.assertEqual(role_of({"officer_title": "SVP, Chief Financial Officer"}), "cfo")
        self.assertEqual(role_of({"is_officer": 1, "officer_title": "VP Sales"}), "officer")
        self.assertEqual(role_of({"is_director": 1}), "director")
        self.assertEqual(role_of({"is_ten_pct": 1}), "ten_pct")
        self.assertEqual(role_of({}), "other")


class TestInsiderScore(unittest.TestCase):
    cfg = InsiderCfg()

    def score(self, rows, asof=ASOF, routine=None):
        return insider_score(rows, asof, self.cfg, routine)

    def test_empty_and_bounds(self):
        self.assertEqual(self.score([]), 0.0)
        s = self.score([ins(owner=str(i), acc=f"A{i}", value=5e6) for i in range(8)])
        self.assertTrue(0.0 < s <= 1.0)

    def test_ceo_buy_is_clearly_positive(self):
        self.assertGreater(self.score([ins()]), 0.15)

    def test_only_data_public_at_asof_is_used(self):
        self.assertEqual(self.score([ins(days_ago=-1)]), 0.0, "a filing dated after asof must be invisible")
        self.assertGreater(self.score([ins(days_ago=0)]), 0.0)
        self.assertEqual(self.score([ins(days_ago=60)]), 0.0, "older than the lookback window")

    def test_small_trades_and_non_open_market_codes_ignored(self):
        self.assertEqual(self.score([ins(value=10_000)]), 0.0)
        for code in ("A", "M", "F", "G"):
            self.assertEqual(self.score([ins(code=code)]), 0.0, code)

    def test_recent_beats_stale(self):
        recent, stale = self.score([ins(days_ago=2)]), self.score([ins(days_ago=40)])
        self.assertGreater(recent, stale)
        self.assertGreater(stale, 0.0)

    def test_cluster_beats_a_lone_buyer_of_the_same_total(self):
        lone = self.score([ins(owner="1", value=300_000)])
        cluster = self.score([ins(owner=str(i), acc=f"A{i}", value=100_000) for i in range(3)])
        self.assertGreater(cluster, lone)

    def test_role_ordering(self):
        ceo = self.score([ins(title="Chief Executive Officer")])
        director = self.score([ins(title="", is_officer=0, is_director=1)])
        self.assertGreater(ceo, director)
        self.assertGreater(director, 0.0)

    def test_sells_are_weaker_than_buys_and_plan_sells_ignored(self):
        buy = self.score([ins()])
        sell = self.score([ins(code="S", ad="D")])
        self.assertLess(sell, 0.0)
        self.assertLess(abs(sell), buy * 0.6)
        self.assertEqual(self.score([ins(code="S", ad="D", is_10b5_1=1)]), 0.0)

    def test_routine_insiders_are_discounted(self):
        hist = [ins(acc=f"H{y}", owner="9", txn=date(y, 6, 10), days_ago=1000 + y, value=100_000)
                for y in (2021, 2022, 2023)]
        new = ins(acc="N", owner="9", txn=date(2024, 6, 10), value=300_000)
        routine = classify_routine(hist + [new])
        self.assertIn(("N", 0), routine)
        self.assertGreater(self.score([new]), self.score([new], routine=routine) * 2)
        other = ins(acc="O", owner="8", txn=date(2024, 6, 10))
        self.assertNotIn(("O", 0), classify_routine([other, ins(acc="O2", owner="8", txn=date(2023, 6, 9))]))


class TestInstitutions(unittest.TestCase):
    cfg = InstitutionCfg()
    CMAP = {"AAA111": "AAAA", "BBB222": "BBBB"}

    def rows(self):
        def r(period, fd, cusip, sh, val):
            return dict(filer_cik="F1", period=period, filing_date=fd, cusip=cusip, shares=sh, value=val)
        return [r("2023-12-31", "2024-02-12", "AAA111", 1000, 100_000), r("2023-12-31", "2024-02-12", "BBB222", 5000, 900_000),
                r("2024-03-31", "2024-05-10", "AAA111", 2000, 220_000), r("2024-03-31", "2024-05-10", "BBB222", 2500, 500_000)]

    def test_accumulation_and_distribution(self):
        s = institution_scores(self.rows(), self.CMAP, date(2024, 5, 20), self.cfg)
        self.assertGreater(s["AAAA"], 0.3)
        self.assertLess(s["BBBB"], -0.3)
        self.assertTrue(all(-1.0 <= v <= 1.0 for v in s.values()))

    def test_nothing_before_the_new_report_is_public_or_after_it_goes_stale(self):
        self.assertEqual(institution_scores(self.rows(), self.CMAP, date(2024, 5, 1), self.cfg), {},
                         "the 13F for 2024-03-31 is not public yet: only one period visible")
        self.assertEqual(institution_scores(self.rows(), self.CMAP, date(2024, 10, 1), self.cfg), {})

    def test_unmapped_cusips_are_ignored_and_decay_applies(self):
        s = institution_scores(self.rows(), {"AAA111": "AAAA"}, date(2024, 5, 20), self.cfg)
        self.assertEqual(set(s), {"AAAA"})
        later = institution_scores(self.rows(), self.CMAP, date(2024, 8, 1), self.cfg)
        self.assertLess(later["AAAA"], institution_scores(self.rows(), self.CMAP, date(2024, 5, 20), self.cfg)["AAAA"])


def Q(right="C", strike=100.0, dte=10, vol=2000, oi=500, bid=2.0, ask=2.2, last=2.2, px=100.0):
    return OptionQuote("EXMP", ASOF + timedelta(days=dte), strike, right, vol, oi, bid, ask, last, px)


class TestOptionsFlow(unittest.TestCase):
    cfg = OptionsCfg()

    def test_call_buying_at_the_ask_is_bullish_and_put_buying_bearish(self):
        up = detect_unusual([Q(), Q(strike=102)], ASOF, self.cfg)
        self.assertEqual(up.n_flagged, 2)
        self.assertAlmostEqual(up.net_signed_premium, 2 * 2000 * 2.1 * 100, delta=1)
        self.assertAlmostEqual(up.score, math.tanh(0.84), places=3)
        dn = detect_unusual([Q("P", last=2.2), Q("P", strike=98, last=2.2)], ASOF, self.cfg)
        self.assertLess(dn.score, -0.6)

    def test_selling_flips_the_sign(self):
        sold_calls = detect_unusual([Q(last=2.0), Q(strike=102, last=2.0)], ASOF, self.cfg)
        self.assertLess(sold_calls.score, 0.0)
        sold_puts = detect_unusual([Q("P", last=2.0), Q("P", strike=98, last=2.0)], ASOF, self.cfg)
        self.assertGreater(sold_puts.score, 0.0)

    def test_filters(self):
        base = [Q(), Q(strike=102)]
        for bad in (Q(strike=140), Q(dte=1), Q(dte=90), Q(vol=600, oi=5000), Q(vol=100), Q(vol=300, bid=0.09, ask=0.11, last=0.11)):
            f = detect_unusual([Q(), bad], ASOF, self.cfg)
            self.assertEqual(f.n_flagged, 1, f"{bad} should not be flagged")
            self.assertEqual(f.score, 0.0, "one flagged contract is below min_flagged_contracts")
        self.assertEqual(detect_unusual(base, ASOF, self.cfg).n_flagged, 2)

    def test_unknown_aggressor_gets_a_small_directional_weight(self):
        f = detect_unusual([Q(bid=0, ask=0, last=2.1), Q(strike=102, bid=0, ask=0, last=2.1)], ASOF, self.cfg)
        self.assertAlmostEqual(f.net_signed_premium, 2 * 420_000 * self.cfg.unknown_aggressor, delta=1)
        full = detect_unusual([Q(), Q(strike=102)], ASOF, self.cfg)
        self.assertLess(f.score, full.score)

    def test_noisy_history_widens_the_scale(self):
        chain = [Q(), Q(strike=102)]
        plain = detect_unusual(chain, ASOF, self.cfg)
        noisy = detect_unusual(chain, ASOF, self.cfg, hist_net=[3e6, -3e6] * 6)
        self.assertLess(noisy.score, plain.score)

    def test_volumes_are_reported_even_when_nothing_is_flagged(self):
        f = detect_unusual([Q(vol=50), Q("P", vol=70)], ASOF, self.cfg)
        self.assertEqual((f.call_volume, f.put_volume, f.n_flagged, f.score), (50, 70, 0, 0.0))


class FakeOptions:
    def __init__(self, chains, fail=()):
        self.chains, self.fail = chains, set(fail)

    def chain(self, symbol, asof):
        if symbol in self.fail:
            raise RuntimeError("vendor error")
        return self.chains.get(symbol, [])


class TestOverlayEngine(unittest.TestCase):
    def build(self, tmp):
        store = Store(Path(tmp) / "q.sqlite")
        self.addCleanup(store.close)
        rows = [ins()]
        store.upsert_insider([{c: r.get(c) for c in INSIDER_COLS} for r in rows])
        store.upsert_13f([dict(filer_cik="F1", filer_name="Fund", period=p, filing_date=fd, cusip="AAA111", issuer="X",
                               shares=sh, value=v) for p, fd, sh, v in
                          (("2023-12-31", "2024-02-12", 1000, 100_000), ("2024-03-31", "2024-05-10", 2000, 220_000))])
        store.set_cusip_map({"AAA111": "EXMP"})
        cfg = Config()
        cfg.overlay.enabled = True
        cfg.overlay.institution.tracked_ciks = ["F1"]
        return cfg, store

    def test_combined_score_blends_the_three_sources_and_respects_asof(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg, store = self.build(tmp)
            eng = OverlayEngine(cfg, store, None, FakeOptions({"EXMP": [Q(), Q(strike=102)]}, fail={"BAD"}))
            self.assertEqual(eng.refresh_options(["EXMP", "BAD", "EMPTY"], ASOF), 2, "one failing symbol must not stop the rest")
            sc = eng.scores(["EXMP", "NONE"], ASOF)["EXMP"]
            self.assertGreater(sc.insider, 0.0)
            self.assertGreater(sc.options, 0.0)
            self.assertGreater(sc.institution, 0.0)
            w = cfg.overlay
            self.assertAlmostEqual(sc.combined, w.w_insider * sc.insider + w.w_options * sc.options
                                   + w.w_institutional * sc.institution, places=9)
            none = eng.scores(["EXMP", "NONE"], ASOF)["NONE"]
            self.assertEqual((none.combined, none.insider, none.options, none.institution), (0, 0, 0, 0))
            early = OverlayEngine(cfg, store).scores(["EXMP"], ASOF - timedelta(days=40))["EXMP"]
            self.assertEqual((early.insider, early.options, early.institution), (0.0, 0.0, 0.0),
                             "nothing was public 40 days earlier")

    def test_overlay_fn_for_backtests(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg, store = self.build(tmp)
            fn = OverlayEngine(cfg, store).overlay_fn(["EXMP"])
            import pandas as pd
            self.assertGreater(fn(pd.Timestamp(ASOF))["EXMP"].insider, 0.0)

    def test_collectors_demand_a_configured_edgar_client(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg, store = self.build(tmp)
            with self.assertRaises(RuntimeError):
                OverlayEngine(cfg, store).refresh_insiders(["EXMP"])


if __name__ == "__main__":
    unittest.main()
