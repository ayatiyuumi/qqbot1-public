# 图库元数据迁移到 SQLite 的回归测试：一次性导入旧 index.json、改名、增删改持久化、使用统计。
import json
import tempfile
import unittest
from pathlib import Path

import nonebot
from nonebot.adapters.onebot.v11 import Adapter

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.ai_chat import contextual_sticker as cs, db


class StickerSqliteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.bank = Path(self.tmp.name) / "bank"
        self.bank.mkdir()
        items = [
            {"id": "a1", "hash": "a1", "filename": "a1.png", "scene": "被夸时", "tags": ["得意", "开心"],
             "caption": "猫叉腰", "text": "", "last_used_at": "2026-10-30T00:00:00+00:00"},
            {"id": "b2", "hash": "b2", "filename": "b2.png", "scene": "无语", "tags": ["无语"], "caption": "", "text": "6"},
        ]
        (self.bank / "index.json").write_text(json.dumps({"items": items}, ensure_ascii=False), encoding="utf-8")
        cs.reset_for_tests(bank_dir=self.bank)

    def tearDown(self):
        cs.reset_for_tests(bank_dir=Path(self.tmp.name) / "gone")
        db.close_all()
        self.tmp.cleanup()

    def test_import_once_and_rename(self):
        cs._load_index()
        self.assertEqual([it["id"] for it in cs._items()], ["a1", "b2"])
        self.assertFalse((self.bank / "index.json").exists())
        self.assertTrue((self.bank / "index.json.migrated").exists())
        rows = db.query(cs._DB_FILE, "SELECT tag FROM sticker_tags WHERE sticker_id='a1' ORDER BY tag")
        self.assertEqual([r["tag"] for r in rows], sorted(["得意", "开心"]))
        self.assertEqual(cs.sticker_usage_stats()["a1"]["use_count"], 1)

    def test_changes_persist_across_reload(self):
        cs._load_index()
        cs.correct_sticker("b2", {"scene": "被气笑时"})
        cs.set_sticker_disabled("a1", True)
        cs._record_usage("b2", "g1", "2026-11-05T00:00:00+00:00")
        cs._index_loaded = False
        cs._index = {"items": []}
        cs._load_index()
        by_id = {it["id"]: it for it in cs._items()}
        self.assertEqual(by_id["b2"]["scene"], "被气笑时")
        self.assertTrue(by_id["a1"].get("disabled"))
        self.assertEqual(cs.sticker_usage_stats()["b2"]["last_scope"], "g1")
        # 旧 JSON 已改名，不会再次导入覆盖
        self.assertEqual(len(cs._items()), 2)

    def test_incomplete_or_duplicate_import_is_rolled_back(self):
        path = self.bank / "index.json"
        original = path.read_text(encoding="utf-8")
        for data in ({}, {"items": [{"id": "a1"}, {}]}, {"items": [{"id": "a1"}, {"id": "a1"}]}):
            with self.subTest(data=data):
                path.write_text(json.dumps(data), encoding="utf-8")
                self.assertFalse(cs._load_index())
                self.assertTrue(path.is_file())
                self.assertFalse(db.query(cs._DB_FILE, "SELECT id FROM stickers"))
        path.write_text(original, encoding="utf-8")
        self.assertEqual([it["id"] for it in cs._items()], ["a1", "b2"])

    def test_invalid_record_blocks_partial_snapshot_writes(self):
        cs._load_index()
        for bad_data in ('{', 'null', '{}', '{"id": "b2"}'):
            with self.subTest(data=bad_data):
                with db.transaction(cs._DB_FILE) as conn:
                    conn.execute("UPDATE stickers SET data=? WHERE id='a1'", (bad_data,))
                cs.reset_for_tests(bank_dir=self.bank)
                self.assertIsNone(cs.set_sticker_disabled("b2", True))
                cs._save_index()
                rows = db.query(cs._DB_FILE, "SELECT id, disabled FROM stickers ORDER BY pos")
                self.assertEqual([(r["id"], r["disabled"]) for r in rows], [("a1", 0), ("b2", 0)])
                self.assertEqual(cs.sticker_usage_stats()["a1"]["use_count"], 1)
                tags = db.query(cs._DB_FILE, "SELECT tag FROM sticker_tags WHERE sticker_id='a1'")
                self.assertEqual({r["tag"] for r in tags}, {"得意", "开心"})

    def test_delete_removes_row(self):
        cs._load_index()
        cs._index["items"] = [it for it in cs._items() if it["id"] != "a1"]
        cs._save_index()
        self.assertEqual([r["id"] for r in db.query(cs._DB_FILE, "SELECT id FROM stickers")], ["b2"])


if __name__ == "__main__":
    unittest.main()
