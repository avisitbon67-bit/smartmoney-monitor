"""Company events from 8-K filings: queueing, the number check, the writing job and where the file is published."""
import json
import unittest
from datetime import date, datetime, timezone

from quantbot.monitor import events as CE
from quantbot.monitor.config import MonitorConfig
from quantbot.monitor.db import MonitorStore
from quantbot.monitor.publish import tier_files

TODAY = date(2026, 12, 22)
NOW = datetime(2026, 12, 22, 20, 0, tzinfo=timezone.utc)
A = ["0000000001-26-00000%d" % i for i in range(5)]


def sub(rows):
    return {"filings": {"recent": {"accessionNumber": [r[0] for r in rows], "form": [r[1] for r in rows], "filingDate": [r[2] for r in rows],
                                   "items": [r[3] for r in rows], "primaryDocument": ["d8k.htm"] * len(rows)}}}


class Client:
    def __init__(self, text="Item 8.01. Other Events. " + "The Company agreed to buy Acme for $11,900 million in cash. " * 4 + "\nSIGNATURES x"):
        self.text = text

    def _get(self, url):
        if "getcurrent" in url:
            return f'<link href="https://www.sec.gov/Archives/edgar/data/1045810/000000000126000009/0000000001-26-000009-index.htm"/>' if "start=0" in url else ""
        return json.dumps({"directory": {"item": [{"name": "d8k.htm", "size": "10"}]}}) if url.endswith("index.json") else self.text

    def submissions(self, cik):
        return sub([("0000000001-26-000009", "8-K", "2026-12-22", "8.01")])


class TestEvents(unittest.TestCase):
    def setUp(self):
        self.st = MonitorStore(":memory:")
        self.st.set_companies([{"symbol": "NVDA", "sector": "technology", "cik": 1045810, "title": "NVIDIA"}])

    def test_queue_takes_recent_8k_once_and_hides_exhibits_only(self):
        s = sub([(A[0], "8-K", "2026-12-21", "5.02,9.01"), (A[1], "10-Q", "2026-12-20", ""), (A[2], "8-K", "2026-01-05", "8.01"), (A[3], "8-K", "2026-12-01", "9.01")])
        self.assertEqual(CE.queue_from(self.st, "NVDA", 1045810, s, TODAY), 2)
        self.assertEqual(CE.queue_from(self.st, "NVDA", 1045810, s, TODAY), 0)
        self.assertEqual({r["accession"]: r["status"] for r in self.st.rows("SELECT * FROM co_events")}, {A[0]: "wait", A[3]: "hide"})

    def test_numbers_must_come_from_the_filing(self):
        src = "a $11,900 million deal on November 22, 2026, 20-year term, twelve sites, 486,532 vehicles, 6.46%"
        self.assertEqual(CE.unknown_numbers("11.9 מיליארד דולר, 22 בנובמבר 2026, ל-20 שנה, 12 אתרים, 486,532 רכבים, 6.5%", src), [])
        self.assertEqual(CE.unknown_numbers("ב-13 מיליארד דולר", src), [13.0])
        self.assertTrue(CE.problems({"t": "כדאי לקנות", "x": "כך כתוב"}, src))
        self.assertTrue(CE.problems({"t": "אג\"ח", "x": "למשקיעים institutional בלבד"}, src))
        self.assertTrue(CE.problems({"t": "רווח", "x": "ההכנסות לא נמסרו בקטע שהתקבל"}, src))
        self.assertEqual(CE.problems({"t": "הסכם עם X-energy ו-AT&T", "x": "ל-20 שנה"}, src), [])

    def test_job_writes_feed_filing_and_keeps_failures_waiting(self):
        out = {"show": True, "k": "deal", "t": "רכישה", "x": "ב-11.9 מיליארד דולר", "w": ""}
        self.assertEqual(CE.job_events(self.st, Client(), MonitorConfig(), write=lambda *a: None, now=NOW), 0)
        self.assertEqual(self.st.rows("SELECT status, tries FROM co_events")[0]["status"], "wait")
        self.assertEqual(CE.job_events(self.st, Client(), MonitorConfig(), write=lambda *a: dict(out), now=NOW), 1)
        ev = CE.events_part(self.st)["events"]["NVDA"]
        self.assertEqual((ev[0]["k"], ev[0]["d"], ev[0]["t"]), ("deal", "2026-12-22", "רכישה"))
        self.assertIn("/1045810/000000000126000009/", ev[0]["url"])

    def test_routine_and_daily_cap(self):
        rows = [("0000000001-26-%06d" % i, "8-K", "2026-12-2%d" % (i % 3), "8.01") for i in range(30)]
        CE.queue_from(self.st, "NVDA", 1045810, sub(rows), TODAY)
        self.st.kv_set("settings", {"events_day": 12})
        try:
            for _ in range(3):
                CE.job_events(self.st, Client(), MonitorConfig(), write=lambda *a: {"show": False}, now=NOW)
        finally:
            self.st.kv_set("settings", {})
        self.assertEqual(self.st.rows("SELECT COUNT(*) AS n FROM co_events WHERE status='hide'")[0]["n"], 12)
        self.assertEqual(CE.events_part(self.st)["events"], {})

    def test_an_outage_costs_no_filing(self):
        CE.queue_from(self.st, "NVDA", 1045810, sub([(A[0], "8-K", "2026-12-21", "8.01")]), TODAY)

        def down(*a):
            raise CE.NoAnswer("HTTP 400")
        for _ in range(4):
            CE.job_events(self.st, Client(), MonitorConfig(), write=down, now=NOW)
        self.assertEqual({(r["status"], r["tries"]) for r in self.st.rows("SELECT * FROM co_events")}, {("wait", 0)})

    def test_what_the_outage_dropped_is_written_beyond_the_daily_limit(self):
        rows = [("0000000001-26-%06d" % i, "8-K", "2026-12-21", "8.01") for i in range(60)]
        CE.queue_from(self.st, "NVDA", 1045810, sub(rows), TODAY)
        with self.st.db as db:
            db.execute("UPDATE co_events SET status='drop', tries=3, done_at='2026-12-23T03:00:00Z' WHERE accession < '0000000001-26-000030'")
            db.execute("UPDATE co_events SET status='drop', tries=3, done_at='2026-12-22T21:00:00Z' WHERE accession = '0000000001-26-000059'")      # before it: stays
        self.st.kv_set("settings", {"events_day": CE.PER_DAY})
        at, done = datetime(2026, 12, 23, 10, 0, tzinfo=timezone.utc), []
        for _ in range(12):
            CE.job_events(self.st, Client(), MonitorConfig(), write=lambda *a: {"show": False}, now=at)
            done.append(self.st.db.execute("SELECT COUNT(*) FROM co_events WHERE status='hide'").fetchone()[0])
        self.assertEqual(done[:3], [12, 24, 30])                                    # all of them first
        self.assertEqual(done[-1], 30 + CE.PER_DAY)                                 # then the usual daily number
        self.assertEqual(self.st.rows("SELECT status FROM co_events WHERE accession='0000000001-26-000059'")[0]["status"], "drop")

    def test_file_belongs_to_the_news_plan(self):
        f = tier_files({"core": {}, "insiders": {}, "inst": {}, "reports": {}, "events": {"events": {"NVDA": []}}})
        self.assertIn("news/events.json", f)
        self.assertNotIn("events", f["free/base.json"])


if __name__ == "__main__":
    unittest.main()
