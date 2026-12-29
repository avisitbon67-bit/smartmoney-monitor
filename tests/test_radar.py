"""The topics radar: headlines -> subjects -> an official source, or a request to the owner. No network."""
import gzip
import json
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone

from quantbot.monitor import facts as F, radar as R, writers as W
from quantbot.monitor.db import MonitorStore
from quantbot.monitor.events import ensure_schema as events_schema
from tests.test_facts import CFG, Rest, says

NOW = datetime(2026, 12, 28, 15, 2, tzinfo=timezone.utc)                   # Monday 17:02 in Israel


def line(domain, title, lang="en", url=None):
    return {"date": "2026-12-28T15:00:00Z", "domain": domain, "url": url or f"https://{domain}/{abs(hash(title)) % 9999}", "title": title, "lang": lang}


HEADS = [line("www.reuters.com", "Nvidia said to be in talks to buy a robotics company"), line("cnbc.com", "Nvidia Corp in talks for robotics deal, sources say"),
         line("cnbc.com", "Tesla recalls 900,000 cars after steering fault"), line("finance.yahoo.com", "Tesla recall widens over steering fault in new cars"),
         line("example-farm.com", "Nvidia shares sold by a small pension fund today"), line("apnews.com", "A long story about gardening in the winter"),
         line("lemonde.fr", "Nvidia en discussions pour racheter une entreprise", "fr")]


def web(files):
    left = list(files)

    def http(url, limit=0, timeout=0):
        if "gdelt" not in url or not left:
            raise urllib.error.HTTPError(url, 404, "none", {}, None)
        return left.pop()
    return http


def packed(rows, junk=""):
    return gzip.compress(("\n".join(json.dumps(r) for r in rows) + "\n" + junk).encode())


def desk(*topics, seen=None, fit=None):
    def call(prompt, tool, key, model, *a):
        if tool is R.FIT:
            return {"fit": list(range(len(topics))) if fit is None else fit}
        if seen is not None:
            seen.append(prompt)
        n, k = {}, ""
        for x in prompt.split("הכותרות:\n")[1].split("\nמקורות")[0].splitlines():
            if x.startswith("  ["):
                n.setdefault(k, []).append(int(x[3:].split("]")[0]))
            else:
                k = x.split(" (")[0]
        return {"topics": [{"title": "נושא", "ask": ["מה קרה?"], "official": -1, "duplicate": False, "hot": 8, "heads": sum((n.get(g, [99]) for g in t["g"].split("+")), []), **t} for t in topics]}
    return call


def store():
    st = MonitorStore(":memory:")
    st.set_companies([{"symbol": "NVDA", "sector": "technology", "cik": 1, "title": "NVIDIA CORP"}, {"symbol": "TSLA", "sector": "consumer", "cik": 2, "title": "Tesla, Inc."}])
    events_schema(st)
    return st


def go(st, call, now=NOW, rows=HEADS, junk=""):
    return R.run(st, web([packed(rows, junk)]), call, "k", now)


class TestRadar(unittest.TestCase):
    def test_a_topic_without_an_official_source_is_asked_of_the_owner(self):
        st, seen = store(), []
        out = go(st, desk({"g": "NVDA", "title": "מדברים על עסקה של אנבידיה"}, {"g": "TSLA", "hot": 3}, seen=seen), junk="{broken")
        self.assertEqual([(t["sym"], t["n"]) for t in out], [("NVDA", 2)])                    # the dull one is not sent
        self.assertNotIn("pension", seen[0]); self.assertNotIn("gardening", seen[0]); self.assertNotIn("discussions", seen[0])
        self.assertEqual({x["s"] for x in out[0]["links"]}, {"reuters.com", "cnbc.com"})
        self.assertEqual(R.waiting(st, 5), [])
        f = R.file(st, NOW)["asks"]
        self.assertEqual(f[0]["title"], "מדברים על עסקה של אנבידיה")
        self.assertNotIn("Nvidia said", json.dumps(f))                                         # the sites' own headlines are not shown
        self.assertEqual(R.file(st, NOW + timedelta(hours=15))["asks"], [])
        self.assertEqual(R.message(out)[0], "נושא חדש מחכה לעובדות")

    def test_once_an_hour_and_only_in_the_day(self):
        st = store(); no = lambda *a: self.fail("asked")                                       # noqa: E731
        go(st, desk({"g": "NVDA"}))
        self.assertEqual(go(st, no, NOW + timedelta(minutes=50)), [])
        self.assertEqual(go(st, no, NOW.replace(hour=22)), [])                                  # midnight in Israel
        self.assertEqual(len(R.run(store(), web([packed(HEADS)]), desk({"g": "NVDA"}), "k", NOW.replace(hour=22), force=True)), 1)      # started by hand
        seen = []
        go(st, desk(seen=seen), NOW + timedelta(hours=1))
        self.assertIn("נושא", seen[0].split("כבר טופל:")[1])                                      # what was asked is not asked again

    def test_failures_leave_the_hour_open(self):
        st = store()
        self.assertEqual(R.run(st, web([]), desk(), "k", NOW), [])
        self.assertEqual(go(st, lambda *a: None), [])
        self.assertEqual(len(go(st, desk({"g": "NVDA"}))), 1)

    def test_an_official_source_goes_to_the_desks(self):
        st = store()
        st.db.execute("INSERT INTO co_events (accession, symbol, cik, filed, status, t, x, url) VALUES ('a','TSLA',2,'2026-12-28','show','ריקול','טסלה מחזירה 900,000 מכוניות בגלל תקלה בהיגוי.','https://www.sec.gov/x')")
        self.assertEqual(go(st, desk({"g": "TSLA", "official": 0}, {"g": "NVDA", "official": 0})).__len__(), 1)      # another company's filing is no source for Nvidia
        w = R.waiting(st, 5)
        self.assertEqual([(i["url"], i["fact"], i["web"]) for i in w], [("https://www.sec.gov/x", True, 1)])
        self.assertIn("900,000", w[0]["text"]); self.assertNotIn("steering fault", w[0]["text"])
        W.ensure_schema(st)
        st.db.execute("INSERT INTO articles (key, created, day, web, writer, importance, headline, tries, body) VALUES (?,?,?,1,'money',5,'x',0,'{}')", (w[0]["key"], NOW.isoformat(), "2026-12-28"))
        self.assertEqual(R.waiting(st, 5), [])

    def test_a_subject_on_another_subjects_headlines_is_not_sent(self):
        st = store(); st.kv_set("radar", {"heads": []})
        self.assertEqual(go(st, desk({"g": "NVDA", "title": "טסלה מחזירה מכוניות"}, fit=[])), [])
        self.assertEqual(go(store(), desk({"g": "NVDA+TSLA"})), [])                              # headlines of two companies are not one event
        self.assertEqual(go(store(), desk({"g": "NVDA", "heads": []})), [])
        half = lambda p, tool, *a: None if tool is R.FIT else desk({"g": "NVDA"})(p, tool, *a)    # noqa: E731
        st = store()
        self.assertEqual(go(st, half), [])                                                        # no second reading: nothing is sent, the hour stays open
        self.assertEqual(len(go(st, desk({"g": "NVDA"}))), 1)

    def test_a_request_from_before_the_second_reading_loses_its_company(self):
        st = store()
        st.kv_set("radar", {"asks": [{"id": "a" * 10, "at": NOW.isoformat(), "day": "2026-12-28", "title": "מכסים על רכב", "sym": "NVDA", "name": "NVIDIA", "ask": [], "n": 2, "links": [{"s": "x", "u": "https://x"}]}]})
        f = R.file(st, NOW)["asks"][0]
        self.assertEqual((f["title"], f["sym"], f["links"]), ("מכסים על רכב", "", []))
        self.assertEqual(R.strip_mark([{"id": 1, "body": "⟦n:" + "a" * 10 + "⟧ נקבע מכס חדש"}], st)[0]["body"], "נקבע מכס חדש")

    def test_the_second_address(self):
        good = web([packed(HEADS)])

        def http(url, *a):
            if url.startswith("https://data."):
                raise urllib.error.URLError("certificate")
            return good(url.replace("storage.googleapis.com/data.gdeltproject", "gdelt"))
        self.assertEqual(R.fetch(NOW, http, 5)[0], 1)

    def test_no_more_than_the_limit(self):
        st = store(); st.kv_set("radar", {"asks": [{"id": str(n), "at": NOW.isoformat(), "day": "2026-12-28", "title": "x"} for n in range(R.DAY)]})
        self.assertEqual(go(st, desk({"g": "NVDA"})), [])

    def test_the_owners_reply(self):
        st = store(); t = go(st, desk({"g": "NVDA"}))[0]; seen = []

        def call(prompt, *a):
            seen.append(prompt)
            return says({"text": "אנבידיה קונה חברת רובוטיקה ב-3 מיליארד דולר.", "who": ""})(prompt, *a)
        rows = [{"id": 1, "created_at": NOW.isoformat(), "body": f"⟦n:{t['id']}⟧ היא קונה חברת רובוטיקה ב-3 מיליארד דולר", "answer": None},
                {"id": 2, "created_at": NOW.isoformat(), "body": "⟦n:ffffffffff⟧ " + R.SKIP, "answer": None}]
        self.assertEqual(F.sync(CFG, st, Rest(rows), NOW, call=call, key="k"), 1)
        self.assertEqual(len(seen), 1); self.assertIn("NVIDIA, NVDA", seen[0]); self.assertNotIn("⟦", seen[0])
        self.assertEqual(R.file(st, NOW)["asks"], [])
        self.assertEqual(F.sync(CFG, st, Rest(rows), NOW, call=call, key="k"), 0)


if __name__ == "__main__":
    unittest.main()
