"""The owner's analyses in members mode: private storage, one-time move from the repository, nothing on the public site."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from quantbot.monitor import analyses as A
from quantbot.monitor.publish import SupabaseCfg
from quantbot.monitor.db import MonitorStore

CFG = SupabaseCfg("https://x.supabase.co", "anon", "service")


class R:
    def __init__(self, code=200, body=None):
        self.status_code, self._b = code, body

    def json(self):
        return self._b


class FakeSupabase:
    def __init__(self, table=True):
        self.rows, self.files, self.table, self.down = {}, {}, table, False

    def get(self, url, headers=None, timeout=None):
        if self.down:
            raise ConnectionError
        return R(200, sorted(self.rows.values(), key=lambda r: r["ts"], reverse=True)) if self.table else R(404)

    def post(self, url, data=None, json=None, headers=None, timeout=None):
        if "/storage/" in url:
            self.files[url.split("/object/data/")[1]] = data
        else:
            self.rows[json["id"]] = dict(json, ts=json["ts"].replace("Z", "+00:00"))
        return R(201)


class TestPrivateAnalyses(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        (self.dir / "a.jpg").write_bytes(b"jpg")
        self.repo = [{"id": "a", "ts": "2026-12-19T10:00:00Z", "sym": "HPE", "title": "t", "type": "stock", "text": "x",
                      "pts": ["1.5"], "img": "analyses/a.jpg"}]
        self.store = MonitorStore(":memory:")

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def run_(self, sb):
        return A.members_list(CFG, self.store, self.repo, self.dir, session=sb)

    def test_before_the_migration_the_repository_is_used(self):
        self.assertEqual(self.run_(FakeSupabase(table=False)), (self.repo, False))

    def test_moves_once_and_a_deleted_one_stays_deleted(self):
        sb = FakeSupabase()
        items, private = self.run_(sb)
        self.assertTrue(private)
        self.assertEqual(sb.files, {"news/a/a.jpg": b"jpg"})
        self.assertEqual(items, [dict(self.repo[0], img="news/a/a.jpg")])
        sb.rows.clear()                                    # the owner deleted it in the app
        self.assertEqual(self.run_(sb), ([], True))

    def test_no_answer_keeps_the_last_private_list(self):
        sb = FakeSupabase()
        items, _ = self.run_(sb)
        sb.down = True
        self.assertEqual(self.run_(sb), (items, True))

    def test_the_public_site_has_no_analyses(self):
        from quantbot.monitor import payload
        from quantbot.monitor.cli import export_site
        from quantbot.monitor.config import MonitorConfig
        out = self.dir / "site"
        with mock.patch.object(payload, "ANALYSES_DIR", self.dir):
            export_site(self.store, MonitorConfig(), out, members=CFG, private_analyses=True)
        self.assertFalse((out / "analyses").exists())
        self.assertNotIn("HPE", json.dumps([f.name for f in out.rglob("*")]))
