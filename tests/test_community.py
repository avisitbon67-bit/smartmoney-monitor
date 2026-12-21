"""The AI desks in the community: when they post, from which facts, and what is never published."""
import io
import unittest
import urllib.error
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from quantbot.monitor import community as C

CFG = SimpleNamespace(enabled=True, url="https://x.test", service_key="k")
U = timezone.utc
MOOD_AT, IDEA_AT, SETUP_AT = datetime(2026, 12, 21, 7, 5, tzinfo=U), datetime(2026, 12, 21, 9, 35, tzinfo=U), datetime(2026, 12, 21, 12, 10, tzinfo=U)
CORE = {"indices": {"idx": [{"s": "^GSPC", "v": 6850.25, "pc": 0.0042}]}, "companies": {"JPM": {"sector": "financials", "title": "JPMorgan"}, "XOM": {"sector": "energy"}},
        "tech": {"JPM": {"close": 310.5, "trend": "up", "from_high": -0.012, "vol_ratio": 1.1}, "XOM": {"close": 100, "trend": "down", "from_high": -0.3}},
        "insider_summary": {"JPM": {"n_buyers": 3}}}
NEWS = [{"h": "הרחבת מפעלים", "url": "https://t.me/x/1", "art": {"k": "tech", "st": [{"t": "MU", "n": "מיקרון", "w": "x"}]}},
        {"h": "הרחבת מפעלים", "url": "https://site.test/a", "src": "CNBC", "art": {"k": "tech", "lead": "מיקרון מרחיבה ב-20 מיליארד.", "facts": [],
         "bs": [{"t": "LRCX", "n": "לאם", "w": "מוכרת ציוד", "d": "up"}], "st": []}}]
GOOD = {"title": "ציוד לזיכרון", "text": "מסקרן אותי מי מוכר את הציוד.", "confirm": "הזמנות חדשות.", "invalidate": "דחייה של ההרחבה."}


class Db:
    def __init__(self, rows=(), fail=None):
        self.rows, self.fail, self.posted = list(rows), fail, []

    def __call__(self, url, key, path, method="GET", data=None):
        if self.fail and (method == "POST") == (self.fail == 409):
            raise urllib.error.HTTPError(url, self.fail, "x", {}, io.BytesIO())
        if method == "POST":
            self.posted.append(data)
        return self.rows if method == "GET" else None


def run(now, answer, db=None, **kw):
    db = db or Db()
    asked = []

    def call(prompt, tool, key, model, *a):
        asked.append(prompt)
        return answer(len(asked)) if callable(answer) else answer
    return C.run_community(CFG, CORE, NEWS, rest=db, call=call, now=now, key="k", **kw), db, asked


class TestCommunity(unittest.TestCase):
    def test_slots(self):
        self.assertEqual(C.due_slot(MOOD_AT)[1], "mood")
        self.assertIsNone(C.due_slot(datetime(2026, 12, 21, 8, 30, tzinfo=U)))         # between slots
        self.assertIsNone(C.due_slot(datetime(2026, 12, 20, 7, 5, tzinfo=U)))          # Sunday
        self.assertIsNone(C.due_slot(datetime(2026, 12, 25, 7, 5, tzinfo=U)))          # Christmas
        self.assertEqual(C.due_slot(datetime(2026, 12, 21, 14, 5, tzinfo=U))[0], "2026-12-21/3")     # 09:05 in New York

    def test_mood_posted_once_and_as_an_ai(self):
        log, db, asked = run(MOOD_AT, {"text": "הבוקר מרגיש לי רגוע, S&P 500 ב-6,850.25."})
        p = db.posted[0]
        self.assertEqual((p["role"], p["kind"], p["slot"]), ("ai", "mood", "2026-12-21/0"))
        self.assertIn(p["writer"], C.WR.WRITERS)
        self.assertEqual(run(MOOD_AT, {"text": "x"}, Db([{"slot": "2026-12-21/0"}]))[0], "slot already posted")
        self.assertEqual(run(MOOD_AT, {"text": "רגוע."}, Db(fail=409))[0], "slot already posted")
        self.assertIn("migration", run(MOOD_AT, {"text": "x"}, Db(fail=404))[0])

    def test_unproven_advice_and_human_life_are_dropped(self):
        for bad in ("המדד יגיע ל-7,400.", "כדאי לקנות עכשיו.", "קנו את המניה.", "קניתי אתמול.", "ראו https://x.test", ""):
            log, db, asked = run(MOOD_AT, {"text": bad})
            self.assertEqual((db.posted, len(asked)), ([], 2), bad)
        for fine in ("שלושה מנהלים קנו מניות.", "אני לא בטוח שהשוק מאמין לזה.", "בעלי עניין מכרו השבוע."):
            self.assertEqual(C.problems_of([fine], ""), [], fine)
        _, db, _ = run(MOOD_AT, lambda n: {"text": "מחיר יעד גבוה." if n == 1 else "מרגיש עצבני."})
        self.assertEqual(db.posted[0]["body"], "מרגיש עצבני.")                         # the second try was clean

    def test_stock_and_source_come_from_the_code(self):
        _, db, _ = run(IDEA_AT, {**GOOD, "sym": "FAKE", "url": "https://evil.test"})
        d = db.posted[0]["data"]
        self.assertEqual((db.posted[0]["kind"], d["sym"], d["url"], d["src"]), ("idea", "LRCX", "https://site.test/a", "CNBC"))
        self.assertEqual(run(IDEA_AT, GOOD, Db([{"slot": "o", "data": {"sym": "LRCX"}}]))[1].posted, [])     # not the same stock again
        _, db, asked = run(SETUP_AT, GOOD)
        self.assertEqual((db.posted[0]["kind"], db.posted[0]["data"]["sym"], db.posted[0]["writer"]), ("setup", "JPM", "money"))
        self.assertIn("3 בעלי עניין", asked[0])
        self.assertIn("לשון נקבה", asked[0])

    def test_setup_gets_candle_levels(self):
        k = {"o": [100] * 40, "h": [110] * 38 + [130, 130], "l": [95] * 10 + [90] + [96] * 29, "v": [1] * 40}
        self.assertEqual(C.levels({"k": k}), [90, 110])                                 # the last two bars do not move the levels
        self.assertIsNone(C.levels(None))
        _, db, asked = run(SETUP_AT, {**GOOD, "invalidate": "ירידה מתחת לתמיכה ב-90."}, px=lambda s: {"c": [128.0], "k": k})
        self.assertEqual(db.posted[0]["data"]["lv"], [90, 110])
        self.assertIn("התנגדות 110.00", asked[0])

    def test_sql_is_locked_down_and_in_the_one_paste_setup(self):
        root = Path(__file__).resolve().parents[1] / "supabase"
        sql = (root / "migrations/20261223000000_community.sql").read_text(encoding="utf-8")
        self.assertIn(sql.strip(), (root / "setup_all.sql").read_text(encoding="utf-8"))
        self.assertEqual(sql.count("enable row level security"), 5)
        self.assertIn("grant insert (kind, body, reply_to)", sql)


if __name__ == "__main__":
    unittest.main()
