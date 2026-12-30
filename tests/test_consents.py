"""Signing up: the terms and the age have to be agreed to, offers are a separate choice, and nothing is ticked in advance."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAGE = (ROOT / "quantbot/monitor/dashboard.html").read_text(encoding="utf-8")


class TestConsents(unittest.TestCase):
    def test_the_boxes(self):
        form = PAGE.split("const agree = () =>")[1].split("`;")[0]
        boxes = dict(re.findall(r'<input type="checkbox" name="(\w+)" value="1"([^>]*)>', form))
        self.assertEqual({k: v.strip() for k, v in boxes.items()}, {"terms": "required", "adult": "required", "marketing": ""})
        self.assertNotIn("checked", form)

    def test_sql(self):
        sql = (ROOT / "supabase/migrations/20261230000000_consents.sql").read_text(encoding="utf-8")
        self.assertIn(sql.strip(), (ROOT / "supabase/setup_all.sql").read_text(encoding="utf-8"))
        self.assertNotRegex(sql, r"grant (all|update|delete)[^;]*to (anon|authenticated)")
        self.assertRegex(PAGE, r'const TERMS_V = "\d{4}-\d{2}-\d{2}"')

    def test_no_promise_of_real_time(self):
        self.assertNotIn("ידיעות שוק בזמן אמת", PAGE)
