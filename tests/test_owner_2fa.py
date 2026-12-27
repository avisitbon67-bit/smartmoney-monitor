"""Two-step sign-in of the owner, library fingerprints, and no emails in the public run logs."""
import json
import os
import re
import tempfile
import unittest
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
read = lambda p: (ROOT / p).read_text(encoding="utf-8")  # noqa: E731


class TestOwnerTwoStep(unittest.TestCase):
    def test_sql_needs_the_code_and_cannot_lock_the_owner_out(self):
        sql = read("supabase/migrations/20261227000000_owner_2fa.sql")
        self.assertIn(sql.strip(), read("supabase/setup_all.sql"))
        self.assertLess(sql.index("raise exception 'STOP"), sql.index("function public.is_owner"))      # the check comes first
        self.assertIn("'aal2'", sql.split("function public.is_owner")[1].split("$$;")[0])
        self.assertIn("as restrictive", sql)

    def test_every_library_has_a_fingerprint(self):
        for page in ("quantbot/monitor/dashboard.html", "quantbot/monitor/journal/host.js"):
            for call in re.findall(r"""(?:loadScript|load)\(["']https://[^)]*\)""", read(page)):
                self.assertIn("sha384-", call)

    def test_no_emails_in_public_logs(self):
        for w in ("grant-testers", "grant-owner"):
            self.assertNotIn("inputs.email", read(f".github/workflows/{w}.yml"))
            self.assertNotRegex(read(f".github/workflows/{w}.yml"), r"[\w.]+@[\w.]+\.com")
        spec = spec_from_file_location("gt", ROOT / "scripts/grant_testers.py")
        gt = module_from_spec(spec); spec.loader.exec_module(gt)
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "e.json"; p.write_text(json.dumps({"inputs": {"emails": "a@x.com"}}))
            with mock.patch.dict(os.environ, {"GITHUB_EVENT_PATH": str(p)}):
                self.assertEqual(gt.typed("emails"), "a@x.com")
        self.assertNotIn("@", gt.short("someone@x.com"))


if __name__ == "__main__":
    unittest.main()
