"""The morning brief: official sources only, figures by code, nothing unproven, and a list that fills up during the day."""
import copy
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest import mock

from quantbot.monitor import morning as M
from quantbot.monitor.config import MonitorConfig
from quantbot.monitor.db import MonitorStore
from quantbot.monitor.publish import BASE_KEYS

U = timezone.utc
NOW = datetime(2026, 12, 23, 5, 50, tzinfo=U)                       # Wednesday 07:50 in Israel
CLOSE = datetime(2026, 12, 22, 21, 0, tzinfo=U)
FUND = {"revenue": 5.3e9, "revenue_yoy": 0.28, "period_end": "2026-09-27"}
CORE = {
    "jobs": [{"job": "indices", "ok": 1, "finished": "2026-12-23T05:45:00Z"}],
    "indices": {"idx": [{"s": "^NDX", "pc": -0.012, "d": "2026-12-22"}, {"s": "^GSPC", "pc": -0.004, "d": "2026-12-22"}],
                "fut": [{"s": "NQ=F", "pc": -0.0061}, {"s": "ES=F", "pc": -0.003}, {"s": "YM=F", "pc": -0.001}]},
    "sectors": [{"key": "technology", "symbols": ["NVDA", "LRCX"]}, {"key": "communication", "symbols": ["RBLX"]}, {"key": "consumer_staples", "symbols": ["TGT"]}],
    "companies": {"NVDA": {"title": "NVIDIA CORP"}, "LRCX": {"title": "LAM RESEARCH CORP"}, "RBLX": {"title": "Roblox Corp"}, "TGT": {"title": "TARGET CORP"}},
    "tech": {"NVDA": {"ret_1d": -0.034, "date": "2026-12-22"}, "LRCX": {"ret_1d": 0.02, "date": "2026-12-22"}, "RBLX": {"ret_1d": -0.3, "date": "2026-12-21"}},
    "market": {"sectors": [{"sector": "technology", "name": "טכנולוגיה", "ret_1d": -0.018, "date": "2026-12-22"}]},
    "fundamentals": {"NVDA": FUND, "LRCX": FUND}, "earnings_cal": {},
    "econ": {"events": [{"id": "pce", "t": "2026-12-23T13:30:00Z", "he": "מדד PCE", "imp": "high", "p": "3.5%", "a": ""},
                        {"id": "old", "t": "2026-12-22T13:30:00Z", "he": "אתמול", "imp": "high", "p": "1%", "a": "2%"},
                        {"id": "homes", "t": "2026-12-23T15:00:00Z", "he": "מכירות בתים", "imp": "medium", "p": "701K", "a": ""}]}}
EVENTS = {"NVDA": [{"d": "2026-12-22", "t": "הסכם אספקה חדש", "x": "החברה חתמה על הסכם של 2 מיליארד דולר.", "url": "https://www.sec.gov/a"}],
          "LRCX": [{"d": "2026-11-01", "t": "ישן", "x": "ישן", "url": ""}]}
RSS = """<rss><channel>
<item><title>FTC Sues Roblox Corp Over Child Safety</title><link>https://www.ftc.gov/r</link><pubDate>Tue, 22 Dec 2026 15:00:00 GMT</pubDate><description>The complaint alleges harm.</description></item>
<item><title>Agency Hits Target on Paperwork</title><link>https://www.ftc.gov/t</link><pubDate>Tue, 22 Dec 2026 23:00:00 GMT</pubDate><description>x</description></item>
<item><title>Very old</title><link>https://www.ftc.gov/o</link><pubDate>Fri, 18 Dec 2026 15:00:00 GMT</pubDate><description>x</description></item>
</channel></rss>"""
FEED = (("FTC", "https://www.ftc.gov/feeds/press-release.xml", "US"),)
LONG = " ".join(["השוק בוחן את המחיר של הכסף ולא רק את הכותרת."] * 11)
GOOD = {"topic": "השבבים שוב במרכז", "yesterday": "מניות הטכנולוגיה ירדו. " + LONG, "cause": -1, "angle_title": "מי משלם", "angle": LONG, "desk": "tech", "desk_title": "החוליה", "desk_angle": LONG,
        "bottleneck": "ציוד הייצור הוא החוליה שאין לה תחליף.", "bottleneck_sym": "lrcx", "focus": [{"i": 0, "why": "הרשות טוענת שהחברה לא הגנה על ילדים."}, {"i": 1, "why": "הסכם של 2 מיליארד דולר."}],
        "watch": [{"i": 1, "q": "האם הקונים חוזרים?"}, {"i": 0, "q": "האם האינפלציה ממשיכה להתקרר?"}], "question": "מה יזיז את השוק היום?", "wrong": "אם התשואות יירדו, הזווית הזאת נופלת."}


def http(url, *a):
    if url.endswith("robots.txt"):
        return b"User-agent: *\nAllow: /"
    return RSS.encode() if url.endswith(".xml") else b"<p>" + b"The complaint was filed in a federal court and seeks civil penalties. " * 2 + b"</p>"


def run(answer, now=NOW, core=CORE, store=None, bad=()):
    store, asked = store or MonitorStore(":memory:"), []

    def call(prompt, tool, key, model, *a):
        asked.append((tool["name"], prompt))
        if tool["name"] == "check":
            return {"bad": list(bad)}
        return answer(len(asked)) if callable(answer) else answer
    with mock.patch.object(M, "OFFICIAL", FEED), mock.patch.object(M.official, "__defaults__", (M.WR._http, FEED)):
        msg = M.run_morning(store, core, EVENTS, call=call, http=http, now=now, key="k")
    return msg, store, asked


class TestMorning(unittest.TestCase):
    def test_headline_never_contradicts_the_figures(self):
        fig = lambda pc, d: {"dir": d, "idx": [{"s": "^NDX", "n": "נאסד״ק 100", "pc": pc}], "fut": [{"s": "NQ=F", "n": "נאסד״ק 100", "pc": pc}]}  # noqa: E731
        self.assertEqual(M.headline("opening", fig(-.009, "בירידה"), "בעלייה קלה, בהובלת הבריאות"), "וול סטריט בירידה: נאסד״ק 100 \u200e-0.9%")
        self.assertEqual(M.headline("opening", fig(-.009, "בירידה"), "ממתינים לפד, השבבים מזנקים"), "וול סטריט בירידה: נאסד״ק 100 \u200e-0.9%, ממתינים לפד")
        for ok in ("השבבים שוב במרכז", "אנרגיה מול שבבים בצל הריבית", "העלאת הריבית ופרוטוקול הפד", "המסחר לפני החג"):
            self.assertEqual(M.still(ok), ok)
        self.assertTrue(M.headline("closing", fig(-.009, "בירידה"), "בעלייה קלה").endswith("בעלייה קלה"))

    def test_written_once_with_the_figures_by_code(self):
        msg, store, asked = run(GOOD)
        self.assertTrue(msg.startswith("written"), msg)
        b = store.kv_get("morning")
        self.assertEqual(b["h"], "החוזים בוול סטריט בירידה: נאסד״ק 100 \u200e-0.6%, השבבים שוב במרכז")
        self.assertEqual((b["fig"]["word"], [x["s"] for x in b["fig"]["dn"]], [x["s"] for x in b["fig"]["up"]]), ("אתמול", ["NVDA"], ["LRCX"]))   # RBLX: an old price
        self.assertEqual([w["id"] for w in b["watch"]], ["pce", "homes"])                       # by the hour, and nothing of yesterday
        self.assertEqual(b["bw"]["num"], "הכנסות ברבעון שהסתיים ב-27.9: 5.3 מיליארד דולר, \u200e+28.0% לעומת הרבעון המקביל")
        self.assertEqual([f["s"] for f in b["focus"]], ["RBLX", "NVDA"])
        self.assertIsNone(b["focus"][0]["pc"])
        self.assertIsNone(b["cause"])
        self.assertIn("already written", run(GOOD, store=store)[0])

    def test_a_big_move_of_a_smaller_company_is_not_missed(self):
        core = copy.deepcopy(CORE)
        many = ["C%02d" % i for i in range(20)]
        core["sectors"][0]["symbols"] = many + ["CDNS", "SNPS"]
        for s, v in [*((s, -0.03 - i / 1000) for i, s in enumerate(many)), ("CDNS", -0.1386), ("SNPS", -0.1068), ("RBLX", -0.079)]:
            core["companies"][s], core["tech"][s] = {"title": s}, {"ret_1d": v, "date": "2026-12-22"}
        core["sectors"][1]["symbols"] = []                                  # RBLX: not among the leaders now, and under 8%
        self.assertEqual([x["s"] for x in M.figures(core, date(2026, 12, 23))["dn"]], ["CDNS", "SNPS", "C14"])
        for i, s in enumerate(many[15:]):
            core["tech"][s]["ret_1d"] = -0.09 - i / 1000
        self.assertEqual([x["s"] for x in M.figures(core, date(2026, 12, 23))["dn"]], ["CDNS", "SNPS", "C19", "C18", "C17"])

    def test_official_sources_only(self):
        for _, url, _c in M.OFFICIAL:
            self.assertRegex(url, r"^https://www\.(federalreserve|whitehouse|ftc|fda|sec|justice)\.gov/")
        facts = run(GOOD)[2][0][1]
        self.assertIn("FTC Sues Roblox", facts)
        self.assertNotIn("Very old", facts)
        self.assertIn("אחרי הסגירה, לא יכולה להסביר", facts)

    def test_company_names(self):
        self.assertEqual(M.companies_in("Agency Hits Target on Paperwork", CORE), [])            # an ordinary word
        self.assertEqual(M.companies_in("FTC v. Target Corp. and NVIDIA", CORE), ["NVDA", "TGT"])

    def test_when(self):
        self.assertEqual(run(GOOD, now=datetime(2026, 12, 23, 5, 30, tzinfo=U))[0], "not the hour")
        self.assertEqual(run(GOOD, now=datetime(2026, 12, 25, 6, 0, tzinfo=U))[0], "nothing due")
        old = {**CORE, "jobs": [{"job": "indices", "ok": 1, "finished": "2026-12-22T20:00:00Z"}]}
        self.assertTrue(run(GOOD, core=old)[0].startswith("waiting for fresh prices"))
        self.assertEqual(M.prev_day(date(2026, 12, 28)), date(2026, 12, 24))                      # Monday after Christmas
        self.assertEqual(M.day_word(date(2026, 12, 24), date(2026, 12, 28)), "ביום חמישי")
        self.assertEqual(M.close_of(date(2026, 12, 24)), datetime(2026, 12, 24, 18, 0, tzinfo=U))

    def refused(self, **change):
        msg, store, asked = run({**GOOD, **change})
        self.assertIn("not written", msg)
        self.assertIsNone(store.kv_get("morning"))
        return asked[1][1]

    def test_what_is_never_published(self):
        self.assertIn("987", self.refused(angle=LONG + " המחיר הוא 987 דולר."))
        self.assertIn("המלצה", self.refused(angle=LONG + " כדאי לקנות."))
        self.assertIn("בגלל", self.refused(yesterday=LONG + " הכול בגלל הפד."))
        self.assertIn("אסור לכתוב ב-yesterday סיבה", self.refused(yesterday=LONG + " השבבים ירדו אחרי שהפד דיבר."))
        self.assertIn("לפני הסגירה", self.refused(cause=1))                                       # published after the close
        self.assertIn("bottleneck_sym", self.refused(bottleneck_sym="ASML"))
        self.assertIn("האורך", self.refused(angle="קצר.", desk_angle="קצר.", yesterday="קצר."))

    def test_a_cause_from_an_official_source(self):
        b = run({**GOOD, "cause": 0, "yesterday": LONG + " רובלוקס ירדה אחרי שהרשות הגישה תביעה."})[1].kv_get("morning")
        self.assertEqual(b["cause"], {"src": "FTC", "url": "https://www.ftc.gov/r"})

    def test_the_second_reading_decides(self):
        msg, store, asked = run(GOOD, bad=["טענה בלי מקור"])
        self.assertIn("not written", msg)
        self.assertIn("טענה בלי מקור", asked[2][1])
        for _ in range(2):
            run(GOOD, store=store, bad=["x"])
        self.assertEqual(run(GOOD, store=store)[0], "gave up for today")

    def test_no_credit_does_not_use_up_the_day(self):
        store = MonitorStore(":memory:")
        for _ in range(5):
            self.assertIn("did not answer", run(None, store=store)[0])
        self.assertTrue(run(GOOD, store=store)[0].startswith("written"))

    def test_a_line_beside_the_figure_once(self):
        store = run(GOOD)[1]
        core = copy.deepcopy(CORE)
        core["econ"]["events"][0]["a"] = "3.7%"
        later = datetime(2026, 12, 23, 13, 40, tzinfo=U)
        msg, _, asked = run({"text": "האינפלציה עלתה ל-3.7%, ולכן ההתקררות נעצרה."}, now=later, core=core, store=store)
        self.assertIn("1 new lines", msg)
        self.assertEqual(len(asked), 1)
        self.assertIn("3.7%", store.kv_get("morning")["follow"]["pce"]["x"])
        self.assertEqual(run({"text": "x"}, now=later, core=core, store=store)[2], [])
        other = run(GOOD)[1]
        for _ in range(3):
            asked = run({"text": "האינפלציה 9.9%, כדאי לקנות."}, now=later, core=core, store=other)[2]
        self.assertEqual(asked, [])                                                                # two tries, then only the figure
        self.assertNotIn("x", other.kv_get("morning")["follow"]["pce"])

    def test_the_morning_follows_the_futures_until_the_bell(self):
        store, core = run(GOOD)[1], copy.deepcopy(CORE)
        core["indices"]["fut"][0]["pc"] = 0.004
        def at(h, m, answer=None):
            core["jobs"][0]["finished"] = f"2026-12-23T{h:02d}:{m:02d}:00Z"
            return run(answer, now=datetime(2026, 12, 23, h, m, tzinfo=U), core=core, store=store)
        msg, _, asked = at(6, 10)
        b = store.kv_get("morning")
        self.assertIn("figures refreshed", msg)
        self.assertEqual((asked, b["upd"], b["h"]), ([], [], "החוזים בוול סטריט במגמה מעורבת: נאסד״ק 100 \u200e+0.4%, השבבים שוב במרכז"))
        msg, _, asked = at(6, 50)
        u = store.kv_get("morning")["upd"]
        self.assertEqual((asked, len(u), u[0]["f"][0]["pc"], "x" in u[0]), ([], 1, 0.004, False))      # nothing new came out: figures only, no words made up
        self.assertEqual(at(7, 30)[2], [])
        core["econ"]["events"][0]["a"] = "3.7%"
        store.kv_get("morning")
        msg, _, asked = at(13, 45, {"text": "מדד המחירים יצא 3.7%, מעל הנתון הקודם."})
        self.assertIn("with a sentence", msg)
        self.assertIn("\u200e+0.4%", asked[-2][1])
        self.assertEqual([len(store.kv_get("morning")["upd"]), store.kv_get("morning")["upd"][0]["x"][:4]], [2, "מדד "])
        n = len(store.kv_get("morning")["upd"])
        self.assertNotIn("update", at(14, 45)[0])                                                  # after the bell the morning stands still
        self.assertEqual(len(store.kv_get("morning")["upd"]), n)

    def test_an_update_that_invents_is_dropped(self):
        for text in ("המניה תזנק ב-9%.", "כדאי לקנות שבבים.", "השוק ירד בגלל הפד."):
            store, core = run(GOOD)[1], copy.deepcopy(CORE)
            core["jobs"][0]["finished"], core["econ"]["events"][0]["a"] = "2026-12-23T13:45:00Z", "3.7%"
            run({"text": text}, now=datetime(2026, 12, 23, 13, 45, tzinfo=U), core=core, store=store)
            self.assertNotIn("x", store.kv_get("morning")["upd"][0])

    def test_the_opening_report(self):
        store, core = run(GOOD)[1], copy.deepcopy(CORE)
        def at(h, m, answer=GOOD):
            core["jobs"][0]["finished"] = f"2026-12-23T{h:02d}:{m:02d}:00Z"
            with mock.patch.object(M, "OFFICIAL", FEED), mock.patch.object(M.official, "__defaults__", (M.WR._http, FEED)):
                asked = []
                return M.run_morning(store, core, EVENTS, call=lambda p, tool, *a: asked.append(p) or ({"bad": []} if tool["name"] == "check" else answer), http=http,
                                     now=datetime(2026, 12, 23, h, m, tzinfo=U), key="k", ed="opening"), asked
        self.assertEqual(at(14, 25)[0], "not the hour")
        self.assertIn("short card", at(14, 31)[0])
        b = store.kv_get("opening")
        self.assertEqual((b["stub"], [f["pc"] for f in b["fig"]["fut"]][0], [w["id"] for w in b["watch"]]), (True, -0.0061, ["pce", "homes"]))
        self.assertIn("waiting for the first prices", at(14, 40)[0])
        self.assertIn("waiting", at(14, 55)[0])                                                    # yesterday's closes are not the opening
        for r in core["indices"]["idx"]:
            r.update(d="2026-12-23", pc=0.007)
        core["quotes"] = {s: {"p": 1, "c": c, "ts": "2026-12-23T14:40:00+00:00"} for s, c in (("NVDA", 0.03), ("LRCX", -0.02), ("TGT", 0.001), ("RBLX", 0.05), ("XLK", 0.01))}
        core["quotes"]["OLD"] = {"p": 1, "c": 0.5, "ts": "2026-12-23T14:20:00+00:00"}
        core["market"]["sectors"][0]["etf"] = "XLK"
        only = {**GOOD, "watch": GOOD["watch"][1:], "focus": GOOD["focus"]}
        msg, asked = at(14, 56, only)
        self.assertTrue(msg.startswith("written"), msg)
        b = store.kv_get("opening")
        self.assertEqual((b["h"], "stub" in b), ("וול סטריט בעלייה: נאסד״ק 100 \u200e+0.7%, השבבים שוב במרכז", False))
        self.assertEqual(([x["s"] for x in b["fig"]["up"]], [x["s"] for x in b["fig"]["dn"]], b["fig"]["sec"]), (["RBLX", "NVDA"], ["LRCX"], [{"n": "טכנולוגיה", "pc": 0.01}]))
        self.assertEqual({f["s"]: f["pc"] for f in b["focus"]}["NVDA"], 0.03)
        self.assertIn("מה שכבר נכתב בסיכום הבוקר", asked[0]); self.assertIn("הוא עדיין פתוח", asked[0])
        core["indices"]["idx"][0]["pc"] = -0.002
        self.assertIn("an update was added", at(16, 0, {"text": ""})[0])
        self.assertIn("במגמה מעורבת", store.kv_get("opening")["h"])
        self.assertIn("refreshed", at(16, 30)[0])
        self.assertNotIn("refreshed", at(21, 10)[0])                                               # closed
        M.files(store)
        self.assertEqual([x["ed"] for x in store.kv_get("briefs_old")], ["opening", "morning"])

    def test_the_closing_card_from_the_bell_and_the_report_after_it(self):
        for day, hour in ((22, 21), (24, 18)):                                                      # a regular day, and one that closes at 13:00 in New York
            d, store, core = f"2026-12-{day}", MonitorStore(":memory:"), copy.deepcopy(CORE)
            for r in [*core["indices"]["idx"], *core["market"]["sectors"]]:
                r["d" if "s" in r else "date"] = d
            for t in core["tech"].values():
                t["date"] = d
            def at(h, m, answer=GOOD):
                core["jobs"][0]["finished"] = f"{d}T{h:02d}:{m:02d}:00Z"
                with mock.patch.object(M, "OFFICIAL", FEED), mock.patch.object(M.official, "__defaults__", (M.WR._http, FEED)):
                    return M.run_morning(store, core, EVENTS, call=lambda p, tool, *a: {"bad": []} if tool["name"] == "check" else answer, http=http, now=datetime(2026, 12, day, h, m, tzinfo=U), key="k", ed="closing")
            self.assertEqual((at(hour - 1, 59), store.kv_get("closing")), ("not the hour", None))
            self.assertIn("short card", at(hour, 1))
            b = store.kv_get("closing")
            self.assertEqual((b["stub"], b["session"], b["late"], [x["pc"] for x in b["fig"]["idx"]], b["fig"]["at"][11:16]), (True, d, False, [-0.012, -0.004], f"{hour}:01"))
            core["indices"]["idx"][0]["pc"] = -0.013
            at(hour, 20)
            self.assertEqual((store.kv_get("closing")["fig"]["idx"][0]["pc"], store.kv_get("closing")["at"]), (-0.013, b["at"]))      # new figures, the same place in the news
            M.files(store)
            self.assertFalse(store.kv_get("briefs_old"))
            for _ in range(3):
                at(hour, 36, {**GOOD, "topic": ""})
            at(hour, 50)
            self.assertTrue(store.kv_get("closing")["stub"] and store.kv_get("closing")["late"])      # no report: the card stays and says so
            store.kv_set("closing_tries", {})
            msg = at(hour, 55, {**GOOD, "watch": GOOD["watch"] if day == 22 else []})
            self.assertTrue(msg.startswith("written"), msg)
            b = store.kv_get("closing")
            self.assertEqual((b["h"], "stub" in b, b["session"]), ("סיום המסחר: נאסד״ק 100 \u200e-1.3%, השבבים שוב במרכז", False, d))
            self.assertIn("already written", at(22, 40)[0:40])

    def test_who_gets_it(self):
        store = run(GOOD)[1]
        self.assertEqual(list(M.files(store)), ["owner/briefs.json", "owner/morning.json"])
        store.kv_set("settings", {"briefs_live": True})
        self.assertEqual(sorted(M.files(store)), ["news/briefs.json", "news/morning.json", "owner/briefs.json", "owner/morning.json"])
        self.assertEqual(M.files(MonitorStore(":memory:")), {})
        self.assertIn("morning_live", BASE_KEYS)
        html = (Path(M.__file__).with_name("dashboard.html")).read_text(encoding="utf-8")
        for x in ('(OWNER ? "owner/" : "news/") + n + ".json"', "function morningCard", "data-morning", "לא ייעוץ השקעות ולא המלצה לקנות או למכור"):
            self.assertIn(x, html)


if __name__ == "__main__":
    unittest.main()
