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
MOOD_AT, LEARN_AT, SCAN_AT = datetime(2026, 12, 21, 7, 5, tzinfo=U), datetime(2026, 12, 21, 9, 35, tzinfo=U), datetime(2026, 12, 21, 12, 10, tzinfo=U)
CORE = {"indices": {"idx": [{"s": "^GSPC", "v": 6850.25, "pc": 0.0042}]}, "companies": {"JPM": {"sector": "financials", "title": "JPMorgan"}, "XOM": {"sector": "energy"}},
        "tech": {"JPM": {"close": 310.5, "trend": "up", "from_high": -0.012, "vol_ratio": 1.1}, "XOM": {"close": 100, "trend": "down", "from_high": -0.3}},
        "insider_summary": {"JPM": {"n_buyers": 3}}}
NEWS = [{"h": "הרחבת מפעלים", "url": "https://t.me/x/1", "art": {"k": "tech", "st": [{"t": "MU", "n": "מיקרון", "w": "x"}]}},
        {"h": "הרחבת מפעלים", "url": "https://site.test/a", "src": "CNBC", "art": {"k": "tech", "lead": "מיקרון מרחיבה ב-20 מיליארד.", "facts": [],
         "bs": [{"t": "LRCX", "n": "לאם", "w": "מוכרת ציוד", "d": "up"}], "st": []}}]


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
        due = lambda *a: [x[:2] for x in C.due_slots(datetime(2026, 12, *a, tzinfo=U))]  # noqa: E731
        self.assertEqual(due(21, 7, 5), [("2026-12-21/0", "mood")])
        self.assertEqual(due(21, 5, 0), [])                                             # before the first slot
        self.assertEqual(due(20, 7, 5), [])                                             # Sunday
        self.assertEqual(due(25, 7, 5), [])                                             # Christmas
        self.assertEqual(due(24, 19, 20), [])                                           # a half day: closed since 13:00

    def test_a_full_day(self):
        got = {}
        for m in range(0, 24 * 60, 5):
            for x in C.due_slots(datetime(2026, 12, 22, m // 60, m % 60, tzinfo=U)):
                got.setdefault(x[0], x)
        kinds = [x[1] for x in got.values()]
        self.assertEqual((len(got), kinds.count("mood"), kinds.count("scan"), kinds.count("learn")), (24, 13, 4, 7))
        self.assertEqual(len({x[0] for x in C.SLOTS}), len(C.SLOTS))

    def test_every_desk_writes_before_the_opening(self):
        said = iter(f"רגוע, חלק {n}." for n in range(1, 7))
        db, seen = Db(), []

        def call(prompt, *a):
            seen.append(prompt)
            return {"text": next(said)}
        for at in (datetime(2026, 12, 22, 13, 45, tzinfo=U), datetime(2026, 12, 22, 14, 20, tzinfo=U)):          # a slow bot: two runs only
            C.run_community(CFG, CORE, NEWS, rest=db, call=call, now=at, key="k")
            db.rows = db.posted[::-1]
        self.assertEqual({p["writer"] for p in db.posted}, set(C.MOOD_DESKS))
        self.assertEqual(len(db.posted), 6)
        self.assertIn("רגוע, חלק 5.", seen[5])                                          # the last desk was shown what the others said
        late = C.due_slots(datetime(2026, 12, 22, 14, 31, tzinfo=U))
        self.assertFalse([x for x in late if "/p" in x[0]])                             # nothing "before the opening" after it

    def test_events_and_dates(self):
        self.assertTrue(C.problems_of(["פקיעת האופציות תעוות את התמונה."], "x"))
        f = C.market_facts({"optflow": {"all": {"bull": 2e6, "bear": 1e6, "asof": "2026-12-18"}}}, [{"h": "הפד מחכה", "ts": "2026-12-20T10:00:00Z"}], MOOD_AT)
        self.assertIn("נתוני 18.12", f); self.assertIn("כותרת מ-20.12: הפד מחכה", f); self.assertIn("היום: 21.12, השעה 09:05", f)

    def test_a_past_close_is_named_as_such(self):
        core = {"indices": {"idx": [{"s": "^GSPC", "v": 7301.33, "pc": 0.0146, "d": "2026-12-18"}]}}
        self.assertIn("סגירה של 18.12, לא של היום", C.market_facts(core, [], MOOD_AT))

    def test_never_the_same_desk_twice_in_a_row(self):
        first = run(MOOD_AT, {"text": "רגוע."})[1].posted[0]["writer"]
        self.assertNotEqual(run(MOOD_AT, {"text": "רגוע."}, Db([{"slot": "o", "kind": "mood", "writer": first, "body": "x"}]))[1].posted[0]["writer"], first)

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

    def test_desks_never_name_a_company(self):
        for bad in ("מיקרון נראית לי חזקה.", "ולאם מעניינת.", "JPM במגמה.", "Jpmorgan הפתיעה."):
            self.assertEqual(run(MOOD_AT, {"text": bad})[1].posted, [], bad)
        news = [{"h": "מיקרון עלתה", "tk": ["MU"]}, {"h": "מיקרון שוב"}, {"h": "הפד מחכה"}]
        asked = []
        C.run_community(CFG, CORE, NEWS + news, rest=Db(), call=lambda p, *a: asked.append(p) or {"text": "רגוע."}, now=MOOD_AT, key="k")
        self.assertIn("הפד מחכה", asked[0]); self.assertNotIn("מיקרון", asked[0])

    def test_the_best_story_is_shared_once_with_its_source(self):
        art = lambda imp, **k: {"k": "tech", "h": "הרחבת מפעל", "lead": "מיקרון משקיעה 20 מיליארד.", "facts": ["הציוד יגיע ב-2028."], "angle": "", "market": "", "imp": imp, **k}  # noqa: E731
        item = lambda i, imp, ts="2026-12-21T08:00:00", tk=(): {"id": i, "ts": ts, "h": "x", "src": "CNBC", "url": "https://site.test/" + i, "tk": list(tk), "art": art(imp)}  # noqa: E731
        news = [item("a", 7), item("b", 9, tk=["MU"]), item("old", 10, "2026-12-20T08:00:00"), item("weak", 3)]

        def go(rows=(), text="הציוד של מיקרון יגיע רק ב-2028.", items=news):
            db, asked = Db(rows), []
            log = C.run_community(CFG, CORE, items, rest=db, call=lambda p, *a: asked.append(p) or {"text": text}, now=LEARN_AT, key="k")
            return db.posted, asked, log
        posted, asked, _ = go()
        d = posted[0]["data"]
        self.assertEqual((posted[0]["writer"], d["id"], d["url"], d["src"], d["tk"]), ("tech", "b", "https://site.test/b", "CNBC", ["MU"]))
        self.assertNotIn(C.NO_NAMES, asked[0])
        now = "2026-12-21T09:00:00"
        self.assertEqual(go([{"slot": "o", "created_at": now, "data": {"id": "b", "tk": ["MU"]}}])[0][0]["data"]["id"], "a")
        self.assertEqual(go([{"slot": "o", "created_at": now, "data": {"id": "z", "tk": ["MU"]}}])[0][0]["data"]["id"], "a")      # the same stock was just covered
        self.assertEqual(go(items=[news[2], news[3]])[0], [])                            # stale or minor: nothing rather than filler
        self.assertEqual(go(text="הזדמנות אחרונה, כדאי לקנות.")[0], [])
        self.assertEqual(go(text="המפעל יעלה 35 מיליארד.")[0], [])

    def test_a_story_does_not_push_out_the_mood(self):
        kinds = [x[1] for x in C.due_slots(datetime(2026, 12, 21, 15, 35, tzinfo=U))]       # 10:35 in New York
        self.assertEqual(sorted(kinds), ["learn", "mood", "scan"])

    def test_scanner_is_the_code_alone(self):
        k = {"o": [100] * 40, "h": [110] * 38 + [130, 130], "l": [95] * 10 + [90] + [96] * 29, "v": [1] * 40}
        self.assertEqual(C.levels({"k": k}), [90, 110])                                 # the last two bars do not move the levels
        self.assertIsNone(C.levels(None))
        _, db, asked = run(SCAN_AT, {"text": "x"}, px=lambda s: {"k": k})
        p = db.posted[0]
        self.assertEqual((asked, p["writer"], p["nick"], p["data"]["sym"], len(p["data"]["hits"]), p["data"]["lv"]), ([], "scan", "סט אפים", "JPM", 3, [90, 110]))
        self.assertEqual(C.problems_of([p["body"], *p["data"]["hits"]], p["body"] + " ".join(p["data"]["hits"])), [])
        self.assertEqual(run(SCAN_AT, None, Db([{"slot": "o", "data": {"sym": "JPM"}}]))[1].posted, [])          # not the same stock again; XOM meets nothing

    def test_sql_is_locked_down_and_in_the_one_paste_setup(self):
        root = Path(__file__).resolve().parents[1] / "supabase"
        sql = (root / "migrations/20261223000000_community.sql").read_text(encoding="utf-8")
        self.assertIn(sql.strip(), (root / "setup_all.sql").read_text(encoding="utf-8"))
        self.assertEqual(sql.count("enable row level security"), 5)
        self.assertIn("grant insert (kind, body, reply_to)", sql)


if __name__ == "__main__":
    unittest.main()
