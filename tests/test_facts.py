"""The owner's facts: from his screen to an article, to the closing report and to the next morning's brief."""
import json
import os
import re
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from quantbot.monitor import cli, facts as F, morning as M, writers as W
from quantbot.monitor.db import MonitorStore
from tests.test_morning import CORE, EVENTS, FEED, GOOD, LONG, http

U = timezone.utc
CFG = SimpleNamespace(url="https://x.test", service_key="k")
NOW = datetime(2026, 12, 22, 18, 0, tzinfo=U)                        # Tuesday, 13:00 in New York
ROW = {"id": 7, "created_at": "2026-12-22T17:55:00+00:00", "body": "S&P הורידה את הדירוג של אנבידיה מ-AA ל-AA- עם תחזית שלילית", "answer": None}
FACT = {"text": "S&P הורידה את הדירוג של אנבידיה מ-AA ל-AA-, עם תחזית שלילית.", "who": "S&P", "tickers": ["nvda"], "when": "unknown", "ask": ""}


def says(*facts):
    return lambda prompt, tool, key, model, *a: {"facts": [{**FACT, **f} for f in facts]}


def put(st, rest, call=None, now=None):
    return F.sync(CFG, st, rest, now or NOW, call=call or says({}), key="k")


class Rest:
    def __init__(self, rows):
        self.rows, self.sent = rows, []

    def __call__(self, url, key, path, method="GET", data=None):
        if method != "GET":
            self.sent.append((path, data))
            return None
        return self.rows


def store():
    st = MonitorStore(":memory:")
    st.set_companies([{"symbol": "NVDA", "sector": "technology", "cik": 1, "title": "NVIDIA CORP"}])
    st.upsert("px_daily", ["symbol", "date", "close"], [{"symbol": "NVDA", "date": "2026-12-21", "close": 141.43}, {"symbol": "NVDA", "date": "2026-12-22", "close": 134.93}])
    return st


def article(**kw):
    return {"headline": "אנבידיה חטפה מכה מ-S&P", "lead": "הדירוג ירד לפי CNBC.", "facts": [f"משפט {'א' * n}." for n in range(1, 7)], "angle_title": "ז", "angle": "פרשנות.", "market": "השפעה.",
            "stocks": [], "bottleneck_what": "מימון", "bottleneck_stocks": [{"name": "x", "name_en": "x", "ticker": "", "direction": "up", "why": "y"}], "against": "z", "image_queries": [], **kw}


class TestFacts(unittest.TestCase):
    def test_written_ahead(self):
        st, row = store(), {**ROW, "send_at": "2026-12-22T19:00:00+00:00"}
        self.assertEqual(put(st, Rest([row])), 0)                                                       # its time has not come
        self.assertEqual(put(st, Rest([row]), now=datetime(2026, 12, 22, 19, 3, tzinfo=U)), 1)
        self.assertEqual(st.rows("SELECT created FROM my_facts")[0]["created"], "2026-12-22T19:00:00+00:00")

    def test_when_it_happened(self):
        close = datetime(2026, 12, 22, 20, 59, tzinfo=U)
        self.assertEqual(F.happened(datetime(2026, 12, 23, 6, 0, tzinfo=U), True), close)               # typed the next morning in Israel
        self.assertEqual(F.happened(datetime(2026, 12, 22, 23, 0, tzinfo=U), True), close)
        self.assertEqual(F.happened(NOW, True), NOW)                                                    # during the session itself
        self.assertEqual(F.happened(datetime(2026, 12, 27, 9, 0, tzinfo=U), True), datetime(2026, 12, 24, 17, 59, tzinfo=U))      # Sunday, after Christmas and a half day
        self.assertEqual(F.happened(datetime(2026, 12, 23, 6, 0, tzinfo=U), False), datetime(2026, 12, 23, 6, 0, tzinfo=U))

    def job(self, st, answer):
        asked, opened = [], []

        def call(prompt, tool, key, model, *a):
            if tool["name"] != "headline":
                asked.append(prompt)
            return answer if tool["name"] == "article" else None
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "k"}):
            W.job_writers(st, call=call, http=lambda u, *a: opened.append(u) or b"", now=NOW)
        return asked, opened

    def test_an_old_quarter_does_not_reach_the_writer(self):
        ends = ["2018-09-30", "2018-12-31", "2019-03-31", "2019-06-30", "2019-09-30"]                      # Xcel, 31.12.2026: a tag it left in 2019
        for shown in (False, True):
            st = store()
            rows = [{"symbol": "NVDA", "metric": "revenue", "period_end": e, "value": 3e9 + i} for i, e in enumerate(ends)]
            if shown:
                end = datetime.now(U).date()
                rows = [{**r, "period_end": (end - timedelta(days=60 + 91 * (4 - i))).isoformat()} for i, r in enumerate(rows)]
            st.upsert("fundamentals", ["symbol", "metric", "period_end", "value"], rows)
            line = [x for x in F.company_lines(st, "NVDA") if "הכנסות" in x]
            self.assertEqual(bool(line), shown)
            self.assertEqual(any("הרבעון המקביל" in x for x in line), shown)
        core = {"today": "2026-12-31", "fundamentals": {"XEL": {"revenue": 3e9, "revenue_yoy": -0.011, "period_end": "2019-09-30"}, "NVDA": {"revenue": 3e9, "period_end": "2026-09-30"}}}
        self.assertEqual(M.sec_line(core, "XEL"), "")
        self.assertIn("30.9", M.sec_line(core, "NVDA"))

    def test_when_he_did_not_say(self):
        at = lambda h: datetime(2026, 12, 23, h, 0, tzinfo=U)  # noqa: E731
        self.assertEqual([F.in_session(at(h), "unknown") for h in (6, 11, 15, 22)], [True, False, True, True])
        self.assertFalse(F.in_session(at(22), "after"))

    def test_from_the_box_to_the_news(self):
        st, rest = store(), Rest([ROW])
        self.assertEqual((put(st, rest), put(st, rest)), (1, 0))
        asked, _ = self.job(st, article())
        self.assertIn("134.93", asked[-1]); self.assertIn("-4.6%", asked[-1]); self.assertIn("ציין פעם אחת שזה הגיע מ-S&P", asked[-1])
        a = W.articles_for_news(st)[0]
        self.assertEqual((a["key"], a["src"], a["url"], a["art"]["h"]), ("fact/7.0", "S&P", "", "אנבידיה חטפה מכה מ-S&P"))
        self.assertEqual((F.report(CFG, st, rest), F.report(CFG, st, rest)), (1, 0))
        self.assertEqual(rest.sent, [("owner_facts?id=eq.7", {"state": "done", "arts": [{"k": "fact/7.0", "h": "אנבידיה חטפה מכה מ-S&P"}], "q": ""})])
        put(st, Rest([]))                                                                                # deleted on the screen: the article goes too
        self.assertEqual((W.articles_for_news(st), st.rows("SELECT * FROM my_facts")), ([], []))

    def test_several_facts_and_nothing_invented(self):
        st = store()
        row, left = {**ROW, "body": ROW["body"] + "\n---\nאנבידיה מפטרת עובדים\n---\nאנבידיה ירדה חזק היום"}, [
            {}, {"text": "אנבידיה תפטר 9000 עובדים.", "who": ""}, {"text": "אנבידיה ירדה חזק היום.", "who": "Reuters", "tickers": ["NVDA", "ZZZZ"]}]
        self.assertEqual(put(st, Rest([row]), lambda *a: says(left.pop(0))(*a)), 2)                      # a number he did not write: out
        got = st.rows("SELECT * FROM my_facts ORDER BY id")
        self.assertEqual([(g["src"], json.loads(g["syms"])) for g in got], [("S&P", ["NVDA"]), ("", ["NVDA"])])      # nor a source, nor an unknown stock
        self.assertIn("אל תכתוב מי דיווח", self.job(st, article())[0][-1])

    def test_one_note_is_one_article(self):
        body = "קוינבייס נפרצה: תוקף ניצל באג. לפי החברה הבאג תוקן. אנבידיה הודיעה על שבב חדש."
        parts = [{"event": 1, "text": "תוקף ניצל באג בקוינבייס.", "who": "", "tickers": []}, {"event": 2, "text": "לפי החברה, הבאג תוקן.", "who": "קוינבייס", "tickers": [], "when": "after"},
                 {"event": 3, "text": "אנבידיה הודיעה על שבב חדש.", "who": ""}]
        st = store()
        self.assertEqual(put(st, Rest([{**ROW, "body": body}]), says(*parts)), 1)                        # whatever the service makes of it, with no source line either
        got = st.rows("SELECT * FROM my_facts")[0]
        self.assertEqual((got["body"], got["src"], json.loads(got["syms"])), ("תוקף ניצל באג בקוינבייס. לפי החברה, הבאג תוקן. אנבידיה הודיעה על שבב חדש.", "קוינבייס", ["NVDA"]))
        self.assertEqual(len(F.waiting(st, NOW, 9)), 1)

    def test_a_line_between_them_makes_two_articles(self):
        a, b = "אנבידיה הודיעה על שבב חדש.\nמקור: אנבידיה", "קוינבייס נפרצה והבאג תוקן.\nמקור: Coinbase Support"
        for line in ("---", " ----- ", "—", "***"):
            self.assertEqual(F.pieces(f"{a}\n{line}\n{b}"), [a, b], line)
        self.assertEqual(F.pieces("ירידה - 3 אחוז --- ואז עלייה\n- סעיף"), ["ירידה - 3 אחוז --- ואז עלייה\n- סעיף"])
        st, seen = store(), []
        call = lambda p, *x: seen.append(p) or {"facts": [{**FACT, "text": "קוינבייס נפרצה והבאג תוקן." if "קוינבייס נפרצה" in p else "אנבידיה הודיעה על שבב חדש.", "who": "", "tickers": []}]}  # noqa: E731
        rest = Rest([{**ROW, "body": f"{a}\n---\n{b}"}])
        self.assertEqual((put(st, rest, call), put(st, rest, call), len(seen)), (2, 0, 2))
        self.assertEqual([(w["key"], w["credit"]) for w in F.waiting(st, NOW, 9)], [("fact/7.0", "אנבידיה"), ("fact/7.1", "Coinbase Support")])      # each with its own source
        post = "סם אלטמן צייץ ב-X: שלום לכולם\n---\n" + b                                              # two on purpose: not put together again
        st, seen = store(), []
        rest = Rest([{**ROW, "body": post}])
        self.assertEqual((put(st, rest, call), put(st, rest, call), len(seen)), (2, 0, 2))
        self.assertEqual(put(store(), rest, lambda p, *x: None if "קוינבייס נפרצה" in p else call(p)), 0)       # half an answer: the note waits

    def test_the_stock_he_names(self):
        for line, want in (("מניה: NVDA", ["NVDA"]), ("**מניות:** אנבידיה (NVDA), BRK.B", ["NVDA", "BRK-B"]), ("סימול: nvda", ["NVDA"]), ("- מניה: $NVDA", ["NVDA"])):
            self.assertEqual(F.named(f"משהו קרה.\n{line}\nמקור: x"), (True, want), line)
        for line in ("המניה: ירדה חזק", "מניה: ירדה", "מניה: NVDA ירדה 3%"):
            self.assertEqual(F.named(line), (False, []), line)
        self.assertEqual(F.credit("אנבידיה הודיעה.\nמקור: החברה\nמניה: NVDA"), "החברה")
        body, seen = "ספקית של אנבידיה הודיעה על שבב חדש לשרתים.\nמניה: MU\nמקור: החברה", []
        st = store()
        st.set_companies([{"symbol": s, "sector": "technology", "cik": n, "title": t} for n, (s, t) in enumerate((("NVDA", "NVIDIA CORP"), ("MU", "MICRON TECHNOLOGY INC")), 1)])
        put(st, Rest([{**ROW, "body": body}]), lambda p, *a: seen.append(p) or {"facts": [{**FACT, "text": "ספקית של אנבידיה הודיעה על שבב חדש לשרתים.", "who": ""}]})
        self.assertNotIn("מניה: MU", seen[0])
        w = F.waiting(st, NOW, 9)[0]
        self.assertEqual((w["tk"], w["credit"], json.loads(st.rows("SELECT syms FROM my_facts")[0]["syms"])), (["MU"], "החברה", ["MU"]))
        call = lambda p, tool, *a: {"added": [], "headline": "x"} if tool["name"] == "headline" else article(stocks=[{"name": "NVIDIA", "name_en": "NVIDIA", "ticker": "NVDA", "direction": "mixed", "why": "מפתחת שבבים לשרתים."}])  # noqa: E731
        art = W.write_article(w, "tech", "ז", [], w["text"], {"NVDA": "NVIDIA CORP"}, "k", call)
        self.assertEqual((art["tk"], art["st"][0]["t"]), (["MU"], "NVDA"))
        from quantbot.monitor import news
        with mock.patch.object(W, "articles_for_news", return_value=[{"key": "fact/7.0", "web": 2, "created": "2026-12-22T18:00:00+00:00", "src": "", "url": "", "art": {**art, "w": "נ", "b": "", "k": "tech", "imp": 5}}]):
            self.assertIn('"tk": ["MU"]', json.dumps(news.build_news_part(st)))

    def test_an_unknown_symbol_is_asked_about(self):
        st, rest = store(), Rest([{**ROW, "body": "אנבידיה הודיעה על שבב חדש.\nמניה: NVDAX"}])
        say = says({"text": "אנבידיה הודיעה על שבב חדש.", "who": "", "tickers": []})
        put(st, rest, say); F.report(CFG, st, rest)
        self.assertIn("NVDAX", rest.sent[-1][1]["q"])

    def test_a_rating_story(self):
        a = "מורגן סטנלי העלתה את הדירוג של אנבידיה מהחזק לקנייה, והעלתה את מחיר היעד ל-250.5 דולר. המניה עלתה 3% אחרי הפרסום."
        self.assertEqual(F.no_target(a), "מורגן סטנלי העלתה את הדירוג של אנבידיה מהחזק לקנייה. המניה עלתה 3% אחרי הפרסום.")
        self.assertEqual(F.no_target("מחיר היעד עלה ל-250 דולר. הדירוג נשאר."), "הדירוג נשאר.")
        for yes in (a, "UBS הורידה את ההמלצה על טסלה למכירה", "Citi upgraded Nvidia"):
            self.assertTrue(F.rated(yes), yes)
        for no in (ROW["body"], "מודי'ס הורידה את דירוג האשראי של בואינג", "אנליסטים מעריכים שהמכס יעלה 2 מיליארד דולר", "אנבידיה הודיעה על שבב חדש"):
            self.assertFalse(F.rated(no), no)
        st, rest = store(), Rest([{**ROW, "body": a}])
        say = says({"text": a, "who": "מורגן סטנלי"})
        put(st, rest, say); F.report(CFG, st, rest)
        self.assertEqual((rest.sent[-1][1]["q"], F.waiting(st, NOW, 9)), (F.WHO_SAID, []))                  # no source: he is asked, nothing is written
        st, seen = store(), []
        put(st, Rest([{**ROW, "body": a + "\nמניה: NVDA\nמקור: רויטרס"}]), say)
        w = F.waiting(st, NOW, 9)[0]
        self.assertNotIn("250", w["text"]); self.assertTrue(w["rated"])
        W.write_article(w, "tech", "ז", [], w["text"], {}, "k", lambda p, *x: seen.append(p) or None)
        self.assertIn(W.RATED_RULE, seen[0]); self.assertIn("רויטרס", seen[0])

    def test_a_reply_to_a_request_keeps_its_source(self):
        self.assertEqual(F.credit("אנבידיה הודיעה.\nמקור: מסמכי החברה\n(מדובר על NVIDIA, NVDA)"), "מסמכי החברה")

    def test_a_story_that_ends_with_its_source_is_one_article(self):
        body = "שיא בשורטים על IBIT: 79.45 מיליון מניות.\n\nב-13 בנובמבר היו 35.38 מיליון.\n\nמקור: נתוני FINRA."
        apart = [{"event": 1, "text": "79.45 מיליון מניות של IBIT היו בשורט.", "who": "FINRA", "tickers": []}, {"event": 2, "text": "ב-13 בנובמבר היו 35.38 מיליון.", "who": "", "tickers": []}]
        st = store()
        self.assertEqual(put(st, Rest([{**ROW, "body": body}]), says(*apart)), 1)                        # also when the service numbers them apart
        self.assertEqual(st.rows("SELECT body FROM my_facts")[0]["body"], "79.45 מיליון מניות של IBIT היו בשורט. ב-13 בנובמבר היו 35.38 מיליון.")
        st = store()
        put(st, Rest([{**ROW, "body": body}]), says({**apart[0], "text": apart[0]["text"] + " זה זינוק של 77 אחוז. הנתון של FINRA."}))
        self.assertEqual(st.rows("SELECT body FROM my_facts")[0]["body"], "79.45 מיליון מניות של IBIT היו בשורט. הנתון של FINRA.")   # one wrong number: only its sentence

    def test_a_summary_that_lost_most_of_a_full_note_gives_way_to_the_note(self):
        facts = [f"פרט מספר {w} על החוק החדש, עם הסבר ועם הסתייגות של החברה שהודיעה עליו." for w in ("ראשון", "שני", "שלישי", "רביעי", "חמישי", "שישי", "שביעי", "שמיני")]
        body = "\n".join(facts) + "\nמניה: NVDA\nמקור: StockTitan https://x.com/a"
        st = store()
        put(st, Rest([{**ROW, "body": body}]), says({"text": facts[0], "who": "", "tickers": []}))
        self.assertEqual(st.rows("SELECT body FROM my_facts")[0]["body"], " ".join(facts))               # without the lines that are for us
        st, full = store(), " ".join(facts[:7])
        put(st, Rest([{**ROW, "body": body}]), says({"text": full, "who": "", "tickers": []}))
        self.assertEqual(st.rows("SELECT body FROM my_facts")[0]["body"], full)                          # most of it is there: the summary stays

    def test_the_source_he_wrote_is_on_the_article(self):
        body = "האקרים פרצו לחמישה עובדים.\n\nהפריצות החלו לפני כמעט שנה.\n\nמקור: הוול סטריט ג'ורנל, לפי סיכום של The Block."
        line = "הוול סטריט ג'ורנל, לפי סיכום של The Block"
        self.assertEqual(F.credit(body), line)
        self.assertEqual(F.credit(body + "\nhttps://www.theblock.co/post/1"), line + ". https://www.theblock.co/post/1")
        long = "Fortune https://fortune.com/" + "a" * 250 + " ו-Hogan Lovells https://www.jdsupra.com/" + "b" * 250   # several long links stay whole
        self.assertEqual(F.credit("עובדה.\nמקור: " + long), long)
        for s in (ROW["body"], "א.\nמקור: S&P\nב.\nמקור: טסלה", "מקור: S&P\nאנבידיה ירדה."):               # none, or open which one: never guessed
            self.assertEqual(F.credit(s), "", s)
        st = store()
        put(st, Rest([{**ROW, "body": body}]), says({"text": "האקרים פרצו לחמישה עובדים. הפריצות החלו לפני כמעט שנה.", "who": "", "tickers": []}))
        asked, _ = self.job(st, article())
        self.assertIn(f"המקור, כפי שהעורך כתב אותו: {line}", asked[-1])
        self.assertIn(f"המקור: {line}", asked[-1])
        self.assertEqual(W.articles_for_news(st)[0]["art"]["cr"], line)
        old = json.loads(st.rows("SELECT body FROM articles")[0]["body"])                                # an article from before: from his note
        del old["cr"]
        st.db.execute("UPDATE articles SET body=?", (json.dumps(old),))
        self.assertEqual(W.articles_for_news(st)[0]["art"]["cr"], line)

    def test_a_headline_says_only_what_the_fact_says(self):
        src, bad, good = "העובדה: האקרים פרצו לחמישה עובדים.", "האקרים פרצו לחמישה וחמקו כמעט שנה", "האקרים פרצו לחמישה עובדים"
        def says_(*answers):
            left = list(answers)
            return lambda *a: left.pop(0)
        fix = {"added": ["חמקו כמעט שנה"], "headline": good}
        self.assertEqual(W.true_headline(good, src, "k", says_({"added": [], "headline": good})), good)
        self.assertEqual(W.true_headline(bad, src, "k", says_(fix, fix, {"added": [], "headline": good})), good)
        self.assertEqual(W.true_headline(bad, src, "k", says_(fix, {"added": [], "headline": bad})), bad)      # the better model has the last word
        self.assertEqual(W.true_headline(bad, src, "k", says_(fix, None)), "")
        self.assertEqual(W.true_headline(bad, src, "k", says_(fix, fix, fix, fix)), "")                       # never clean: not published
        self.assertEqual(W.true_headline(bad, src, "k", says_(fix, {**fix, "headline": "פרצו ל-900 עובדים"})), "")
        self.assertEqual(W.true_headline(good, src, "k", says_(None)), good)
        st = store()
        put(st, Rest([ROW]))
        with mock.patch.object(W, "true_headline", return_value=""):
            self.job(st, article())
        self.assertEqual((W.articles_for_news(st), len(F.waiting(st, NOW, 9))), ([], 1))                 # it waits for another try

    def test_a_long_post_is_one_article_and_stays_his_words(self):
        post = "סם אלטמן צייץ ב-X:\n" + "We will spend $35 billion next year. " * 200
        parts = [post[i:i + 2900] for i in range(0, len(post), 2900)]
        rows = [{**ROW, "id": 7 + i, "body": f"⟦{i + 1}/{len(parts)}⟧{p}"} for i, p in enumerate(parts)]
        self.assertGreater(len(parts), 2)
        self.assertEqual([(r["id"], r["body"]) for r in F.whole(rows)], [(7, post)])
        self.assertEqual(F.whole(rows[1:]), [])                                        # a tail without its beginning says nothing
        seen, st = [], store()
        text = "סם אלטמן כתב ב-X שהחברה תוציא 35 מיליארד דולר בשנה הבאה. " + "לדבריו, הביקוש גבוה מהצפוי. " * 30
        fact = {**FACT, "text": text + "הוא טוען שיש 77 מפעלים.", "who": "סם אלטמן", "tickers": []}
        put(st, Rest(rows), call=lambda prompt, *a: seen.append(prompt) or {"facts": [fact, fact]})
        self.assertEqual(len(seen), 1)
        self.assertIn(post, seen[0])
        got = st.rows("SELECT id, body, src FROM my_facts")
        self.assertEqual([(g["id"], g["src"]) for g in got], [("7.0", "סם אלטמן")])
        self.assertNotIn("77", got[0]["body"])                                         # a number he did not write
        self.assertIn("35 מיליארד", got[0]["body"])
        self.assertTrue(F.waiting(st, NOW, 5)[0]["long"])
        self.assertLessEqual(len(F.as_items(st, NOW.replace(day=20))[0]["title"]), 500)

    def test_a_post_that_became_many_articles_is_written_again_as_one(self):
        st, asked, row = store(), [], {**ROW, "body": "סם אלטמן צייץ ב-X: " + "We want one federal rule for AI. " * 9}
        with mock.patch.object(F, "POST", re.compile("(?!)")):                          # as it was before
            put(st, Rest([row]), call=says({}))
        st.db.execute("INSERT INTO my_facts SELECT '7.1', note, created, at, 'סם אלטמן מציע סוכנות.', src, syms, ask FROM my_facts")
        st.upsert("articles", ["key", "created", "day", "tries", "headline"], [{"key": f"fact/7.{k}", "created": NOW.isoformat(), "day": "2026-12-22", "tries": 0, "headline": "x"} for k in (0, 1)])
        self.assertEqual(st.db.execute("SELECT COUNT(*) FROM my_facts").fetchone()[0], 2)
        one = lambda p, *a: asked.append(1) or {"facts": [{**FACT, "text": "סם אלטמן כתב ב-X שהוא רוצה כלל פדרלי אחד.", "who": "סם אלטמן", "tickers": []}]}  # noqa: E731
        for _ in range(3):
            put(st, Rest([row]), call=one)
        self.assertEqual((len(asked), [r["id"] for r in st.rows("SELECT id FROM my_facts")], st.rows("SELECT key FROM articles")), (1, ["7.0"], []))

    def test_what_counts_as_a_post(self):
        for s in ("סם אלטמן צייץ ב - X", "סם אלטמן כתב ב-X:", "ציוץ של מאסק", "טראמפ כתב בטרות סושיאל", "Musk tweeted"):
            self.assertTrue(F.POST.search(s), s)
        for s in (ROW["body"], "מאסק מכר מניות של X", "קיידנס נפלה כמעט 14 אחוז", "אקסון הודיעה על רכישה"):
            self.assertFalse(F.POST.search(s), s)

    def test_unclear_asks_and_does_not_guess(self):
        st, rest = store(), Rest([ROW])
        rest.rows = [{**ROW, "body": ROW["body"] + "\n---\nהדירוג של חברה גדולה ירד\nמקור: סוכנות דירוג"}]
        left = [{}, {"text": "הדירוג של חברה גדולה ירד.", "who": "", "tickers": [], "ask": "על איזו חברה מדובר?"}]
        put(st, rest, lambda *a: says(left.pop(0))(*a))
        self.assertEqual(len(F.waiting(st, NOW, 9)), 1)                                                  # the clear one does not wait
        self.assertEqual(len(F.as_items(st, datetime(2026, 12, 21, tzinfo=U))), 1)
        F.report(CFG, st, rest)
        self.assertEqual((rest.sent[-1][1]["state"], rest.sent[-1][1]["q"]), ("ask", "על איזו חברה מדובר?"))
        self.assertEqual(put(st, rest), 0)                                                               # no answer yet
        seen = []
        rest.rows = [{**rest.rows[0], "answer": F.DONT_KNOW}]
        put(st, rest, lambda p, *a: seen.append(p) or {"facts": [{**FACT, "text": "הדירוג של חברה גדולה ירד.", "who": "Moody's", "ask": "שוב?"}]})
        self.assertIn("לא יודע", seen[0]); self.assertNotIn("אנבידיה מ-AA", seen[0])                      # only the open fact is read again
        got = st.rows("SELECT * FROM my_facts WHERE id='7.51'")[0]
        self.assertEqual((got["src"], got["ask"]), ("", ""))
        self.assertEqual(put(st, rest), 0)
        F.report(CFG, st, rest)
        self.assertEqual([w["credit"] for w in F.waiting(st, NOW, 9)], ["", "סוכנות דירוג"])

    def test_no_answer_for_hours_and_no_service(self):
        st, rest = store(), Rest([ROW])
        self.assertEqual(put(st, rest, lambda *a: None), 0)
        self.assertEqual(st.rows("SELECT * FROM my_notes"), [])                                          # the note is not lost
        put(st, rest, says({"ask": "מי הודיע?"}))
        self.assertEqual(put(st, rest, now=datetime(2026, 12, 22, 21, 30, tzinfo=U)), 1)
        self.assertEqual(len(F.waiting(st, NOW, 9)), 1)

    def test_a_desk_writes_and_signs_the_opinion(self):
        st = store()
        note = {**ROW, "kind": "opinion", "body": "לדעתי השוק טועה לגבי אנבידיה. העסק חזק, הבעיה היא הניהול."}
        got = {"headline": "השוק טועה לגבי אנבידיה", "lead": "ל", "facts": ["הדירוג ירד."], "more": "ע", "writer": "tech", "angle_title": "ז", "angle": "ייתכן שהשוק טועה.", "against": "הניהול הוא העסק.", "tickers": ["NVDA", "ZZZZ"]}
        rest = Rest([note])
        self.assertEqual(put(st, rest, lambda *a: got), 1)
        x = next(a for a in W.articles_for_news(st) if a["key"] == "op/7")
        self.assertTrue(x["art"]["op"]); self.assertEqual((x["art"]["w"], [s["t"] for s in x["art"]["st"]]), ("נועה", ["NVDA"]))
        self.assertEqual((F.waiting(st, NOW, 9), F.as_items(st, datetime(2026, 12, 1, tzinfo=U))), ([], []))      # an opinion is never a fact
        F.report(CFG, st, rest)
        self.assertEqual(rest.sent[-1][1]["arts"], [{"k": "op/7", "h": "השוק טועה לגבי אנבידיה"}])
        self.assertEqual(st.db.execute("SELECT COUNT(*) FROM articles WHERE web<2").fetchone()[0], 0)      # not at the expense of the day's 20
        got["angle"] = "אני מכרתי חלק, קניתי אחרי."
        put(st, Rest([note, {**note, "id": 8}]), lambda *a: got)
        self.assertEqual(len(W.articles_for_news(st)), 1)                                                # a desk has no portfolio
        put(st, Rest([]))
        self.assertEqual(W.articles_for_news(st), [])

    def test_an_opinion_that_reads_as_advice_goes_back_to_him(self):
        st, rest, asked = store(), Rest([{**ROW, "kind": "opinion", "body": "כדאי לקנות אנבידיה עכשיו לפני שיהיה מאוחר"}]), []
        call = lambda *a: asked.append(1) or {"headline": "א", "lead": "ל", "facts": ["א."], "more": "ע", "writer": "tech", "angle_title": "ז", "angle": "כדאי לקנות.", "against": "ג", "tickers": []}  # noqa: E731
        self.assertEqual((put(st, rest, call), asked), (0, []))
        F.report(CFG, st, rest)
        self.assertEqual((rest.sent[-1][1]["state"], rest.sent[-1][1]["q"]), ("ask", F.REWORD))
        rest.rows[0]["answer"] = "אני חושב שאנבידיה חזקה"
        for _ in range(3):
            self.assertEqual(put(st, rest, call), 0)                                                     # the desk's own words are checked too
        F.report(CFG, st, rest)
        self.assertEqual((W.articles_for_news(st), rest.sent[-1][1]["state"]), ([], "fail"))

    def test_a_number_that_is_not_in_the_fact_is_not_published(self):
        st, rest = store(), Rest([ROW])
        put(st, rest)
        for _ in range(3):
            self.job(st, article(headline="אנבידיה צפויה לאבד 777 מיליארד", lead="777."))
        self.assertEqual(W.articles_for_news(st), [])
        F.report(CFG, st, rest)
        self.assertEqual(rest.sent[-1][1]["state"], "fail")

    def test_the_facts_reach_the_closing_report_and_the_next_brief(self):
        st = store()
        put(st, Rest([ROW]))
        core = {**CORE, "jobs": [{"job": "indices", "ok": 1, "finished": "2026-12-22T21:38:00Z"}]}
        core["econ"] = {"events": [{"id": "conf", "t": "2026-12-22T15:00:00Z", "he": "אמון הצרכנים", "imp": "high", "p": "90", "a": "88.7"}, *CORE["econ"]["events"]]}
        got = {**GOOD, "cause": 0, "yesterday": LONG + " אנבידיה ירדה אחרי ש-S&P הורידה את הדירוג."}

        def run(ed, now, core):
            asked = []

            def call(prompt, tool, *a):
                asked.append(prompt)
                return {"bad": []} if tool["name"] == "check" else got
            with mock.patch.object(M.official, "__defaults__", (M.WR._http, FEED)):
                return M.run_morning(st, core, EVENTS, call=call, http=http, now=now, key="k", ed=ed), asked
        self.assertEqual(run("closing", datetime(2026, 12, 22, 21, 10, tzinfo=U), core)[0].split(":")[0], "the bell")
        msg, asked = run("closing", datetime(2026, 12, 22, 21, 40, tzinfo=U), core)
        self.assertTrue(msg.startswith("written"), msg)
        self.assertIn("[0] עובדה מהעורך, המקור: S&P", asked[0]); self.assertIn("אמון הצרכנים: 88.7", asked[0]); self.assertNotIn("החוזים עכשיו", asked[0])
        b = st.kv_get("closing")
        self.assertEqual((b["h"], b["next"], b["session"], b["cause"]["src"]), ("סיום המסחר: נאסד״ק 100 \u200e-1.2%, השבבים שוב במרכז", "מחר", "2026-12-22", "S&P"))
        self.assertEqual([w["id"] for w in b["watch"]], ["pce", "homes"])
        self.assertEqual([f["s"] for f in b["focus"]][0], "NVDA")
        self.assertIn("already written", run("closing", datetime(2026, 12, 22, 22, 40, tzinfo=U), core)[0])
        msg, asked = run("morning", datetime(2026, 12, 23, 5, 50, tzinfo=U), CORE)
        self.assertTrue(msg.startswith("written"), msg)
        self.assertIn("עובדה מהעורך, המקור: S&P", asked[0])
        self.assertEqual(sorted(M.files(st)), ["owner/briefs.json", "owner/closing.json", "owner/morning.json"])

    def test_prices_are_read_again_after_the_close(self):
        at = lambda h, m: datetime(2026, 12, 22, h, m, tzinfo=U)  # noqa: E731
        self.assertTrue(cli.after_close(at(21, 35), at(21, 5)))
        self.assertFalse(cli.after_close(at(21, 40), at(21, 35)))
        self.assertFalse(cli.after_close(at(21, 25), at(20, 50)))
        short = lambda h, m: datetime(2026, 12, 24, h, m, tzinfo=U)  # noqa: E731
        self.assertTrue(cli.after_close(short(18, 35), short(18, 5)))
        self.assertFalse(cli.after_close(short(21, 35), short(18, 35)))

    def test_only_the_owner(self):
        sql = (Path(__file__).parents[1] / "supabase/migrations/20261225000000_owner_facts.sql").read_text()
        self.assertEqual(len(re.findall(r"public\.is_owner\(\)", sql)), 5)
        self.assertIn("revoke all on public.owner_facts from anon, authenticated", sql)

    def test_opinions_have_no_section_and_go_up_with_the_news(self):
        from quantbot.monitor import facts
        html = Path(facts.__file__).with_name("dashboard.html").read_text(encoding="utf-8")
        self.assertNotIn('"opinions","', html.replace(" ", "")); self.assertNotIn("opinionsView", html)
        self.assertIn('x.art.op?\'<span class="otag">דעה</span>\'', html)


if __name__ == "__main__":
    unittest.main()
