# chat_history / group_diary / group_memes 迁移到 SQLite 的回归测试：只用临时目录，不碰真实 data/。
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.bot_core import group_memes as gm, sqlite_store
from src.plugins.ai_chat import config, group_diary


def _write(path: Path, data) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


class ChatHistorySqliteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.file = Path(self.tmp.name) / "chat_history.json"
        p = patch.object(config, "_HISTORY_FILE", self.file)
        p.start(); self.addCleanup(p.stop)
        h = patch.object(config, "_history", {})
        h.start(); self.addCleanup(h.stop)

    def test_import_once_rename_and_roundtrip(self):
        _write(self.file, {
            config.HISTORY_META_KEY: {"personal_group_merged": True},
            "private_1": {config.HISTORY_KEY: [{"role": "user", "content": "你好"},
                                               {"role": "assistant", "content": "嗨"}]},
            "group_9": {config.HISTORY_KEY: [{"role": "user", "content": "甲（QQ：2）：在吗", "user_id": "2"}]},
        })
        loaded = config.load_history()
        self.assertEqual(loaded["private_1"][config.HISTORY_KEY][1]["content"], "嗨")
        self.assertEqual(loaded["group_9"][config.HISTORY_KEY][0]["user_id"], "2")
        self.assertFalse(self.file.exists())
        self.assertTrue(self.file.with_name("chat_history.json.migrated").exists())
        self.assertTrue(self.file.with_suffix(".db").exists())
        # 改动后保存，再读回（模拟重启）
        loaded["private_1"][config.HISTORY_KEY].append({"role": "user", "content": "再见"})
        config._history = loaded
        config.save_history()
        again = config.load_history()
        self.assertEqual(list(again)[:1] + [k for k in again if k != config.HISTORY_META_KEY],
                         list(again)[:1] + ["private_1", "group_9"])
        self.assertEqual(again["private_1"][config.HISTORY_KEY][-1]["content"], "再见")
        self.assertTrue(again[config.HISTORY_META_KEY]["personal_group_merged"])

    def test_empty_store_returns_empty(self):
        self.assertEqual(config.load_history(), {})

    def test_incremental_save_keeps_other_session_rows(self):
        config._history = {
            config.HISTORY_META_KEY: {"personal_group_merged": True},
            "private_1": {config.HISTORY_KEY: [
                {"role": "user", "content": "你好", "message_id": "11", "message_ids": ["11", "12"]},
                {"role": "assistant", "content": "嗨"},
            ]},
            "group_9": {config.HISTORY_KEY: [
                {"role": "user", "content": "甲（QQ：2）：在吗", "user_id": "2"},
            ]},
        }
        config.save_history()
        path = self.file.with_suffix(".db")
        with sqlite_store.transaction(path) as conn:
            conn.execute(
                "INSERT INTO chat_messages(session_id, seq, role, content) VALUES(?,?,?,?)",
                ("group_9", 50, "user", "库里的标记"),
            )
        config._history["private_1"][config.HISTORY_KEY].append(
            {"role": "user", "content": "再见"}
        )
        config.save_history()
        kept = sqlite_store.query(
            path,
            "SELECT content FROM chat_messages WHERE session_id='group_9' ORDER BY seq",
        )
        self.assertIn("库里的标记", [row["content"] for row in kept])
        again = config.load_history()
        first = again["private_1"][config.HISTORY_KEY][0]
        self.assertEqual(first["message_id"], "11")
        self.assertEqual(first["message_ids"], ["11", "12"])
        self.assertEqual(again["private_1"][config.HISTORY_KEY][-1]["content"], "再见")

    def test_rollback_does_not_mark_a_failed_write_as_committed(self):
        config._history = {"a": {config.HISTORY_KEY: [{"role": "user", "content": "第一条"}]}}
        config.save_history()
        config._history["a"][config.HISTORY_KEY].append({"role": "assistant", "content": "第二条"})
        store = config.history_store
        write_changes = store.write_changes

        def fail_after_update(*args):
            write_changes(*args)
            raise OSError("模拟提交前故障")

        with patch.object(store, "write_changes", side_effect=fail_after_update):
            with self.assertRaises(OSError):
                config.save_history()
        self.assertEqual(len(config.stored_history()["a"][config.HISTORY_KEY]), 1)
        config.save_history()
        self.assertEqual(config.stored_history(), config._history)

    def test_failed_load_cannot_overwrite_existing_database_as_empty(self):
        config._history = {"a": {config.HISTORY_KEY: [{"role": "user", "content": "保留"}]}}
        config.save_history()
        with patch.object(config, "_read_history_db", side_effect=OSError("模拟临时故障")):
            config._history = config.load_history()
        self.assertEqual(config._history, {})
        with self.assertRaises(RuntimeError):
            config.save_history()
        config._history = config.load_history()
        self.assertEqual(config._history["a"][config.HISTORY_KEY][0]["content"], "保留")
        config.save_history()

    def test_removed_session_is_deleted(self):
        config._history = {
            "a": {config.HISTORY_KEY: [
                {"role": "user", "content": "a1"},
                {"role": "assistant", "content": "a2"},
            ]},
            "b": {config.HISTORY_KEY: [
                {"role": "user", "content": "b1"},
                {"role": "assistant", "content": "b2"},
            ]},
        }
        config.save_history()
        config._history.pop("b")
        config.save_history()
        again = config.load_history()
        self.assertNotIn("b", again)
        self.assertEqual(again["a"][config.HISTORY_KEY][0]["content"], "a1")


class GroupDiarySqliteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.file = Path(self.tmp.name) / "group_diary.json"
        self._orig = group_diary.DATA_FILE
        group_diary.DATA_FILE = self.file
        self.addCleanup(self._restore)
        self.db = self.file.with_suffix(".db")
        self._restart()

    def _restart(self):
        group_diary.reset_for_tests()
        group_diary._loaded = False

    def _restore(self):
        group_diary.reset_for_tests()
        group_diary.DATA_FILE = self._orig

    def test_partial_read_cannot_replace_saved_lines_or_message_ids(self):
        original = {"message_id": "old", "text": "之前的记录"}
        later = {"message_id": "new", "text": "下一条"}
        group_diary.fold_entries(1001, [original])
        group_diary.flush()
        self._restart()

        def read_until_seen(path, sql, params=()):
            if "diary_seen" in sql:
                raise OSError("已读到摘要，读取消息编号时中断")
            return sqlite_store.query(path, sql, params)

        with patch.object(group_diary._db, "query", side_effect=read_until_seen):
            added = group_diary.fold_entries(1001, [later])
            group_diary.flush()
        self.assertEqual(added, 0)
        rows = sqlite_store.query(self.db, "SELECT line FROM diary_lines")
        self.assertEqual([r["line"] for r in rows], ["之前的记录"])
        seen = sqlite_store.query(self.db, "SELECT message_id FROM diary_seen")
        self.assertEqual([r["message_id"] for r in seen], ["old"])
        # 失败后无需重启，下一次访问应重新加载完整的摘要和去重记录。
        self.assertEqual(group_diary.diary_lines(1001), ["之前的记录"])
        self.assertEqual(group_diary.fold_entries(1001, [original, later]), 1)
        group_diary.flush()
        self._restart()
        self.assertEqual(group_diary.diary_lines(1001), ["之前的记录", "下一条"])

    def test_writing_one_group_does_not_overwrite_another_groups_newer_lines(self):
        group_diary.fold_entries(1001, [{"message_id": "a", "text": "甲群原文"}])
        group_diary.fold_entries(1002, [{"message_id": "b", "text": "乙群原文"}])
        group_diary.flush()
        self._restart()
        self.assertEqual(group_diary.diary_lines(1001), ["甲群原文"])
        self.assertEqual(group_diary.diary_lines(1002), ["乙群原文"])
        with sqlite_store.transaction(self.db) as conn:
            conn.execute("UPDATE diary_lines SET line=? WHERE group_id=?", ("乙群外部更新", "1002"))
        group_diary.fold_entries(1001, [{"message_id": "a2", "text": "甲群追加"}])
        group_diary.flush()
        self._restart()
        self.assertEqual(group_diary.diary_lines(1001), ["甲群原文", "甲群追加"])
        self.assertEqual(group_diary.diary_lines(1002), ["乙群外部更新"])

    def test_last_32_ids_remain_in_arrival_order_across_restarts(self):
        entries = [{"message_id": f"m{i}", "text": f"发言{i}"} for i in range(40)]
        self.assertEqual(group_diary.fold_entries(1001, entries[:20]), 20)
        group_diary.flush()
        self._restart()
        self.assertEqual(group_diary.fold_entries(1001, entries[20:]), 20)
        group_diary.flush()
        rows = sqlite_store.query(
            self.db, "SELECT message_id FROM diary_seen WHERE group_id=? ORDER BY seq", ("1001",),
        )
        self.assertEqual([r["message_id"] for r in rows], [e["message_id"] for e in entries[-32:]])
        self._restart()
        self.assertEqual(group_diary.fold_entries(1001, entries[-32:]), 0)
        self.assertEqual(group_diary.diary_lines(1001), [e["text"] for e in entries[-8:]])
        self.assertEqual(group_diary.fold_entries(1001, [entries[7]]), 1)

    def test_failed_transaction_preserves_pending_groups_for_next_flush(self):
        from contextlib import contextmanager

        @contextmanager
        def fail_before_commit(path):
            with sqlite_store.transaction(path) as conn:
                yield conn
                raise OSError("模拟提交前写入失败")

        group_diary.fold_entries(1001, [{"message_id": "a", "text": "原文"}])
        group_diary.flush()
        group_diary.fold_entries(1001, [{"message_id": "a2", "text": "甲群追加"}])
        group_diary.fold_entries(1002, [{"message_id": "b", "text": "乙群新增"}])
        with patch.object(group_diary._db, "transaction", fail_before_commit):
            group_diary.flush()
        rows = sqlite_store.query(self.db, "SELECT line FROM diary_lines")
        self.assertEqual([r["line"] for r in rows], ["原文"])
        group_diary.flush()
        self._restart()
        self.assertEqual(group_diary.diary_lines(1001), ["原文", "甲群追加"])
        self.assertEqual(group_diary.diary_lines(1002), ["乙群新增"])

    def test_invalid_json_or_fields_do_not_complete_migration(self):
        for raw in ("{", '{"groups":{"1":{"lines":["旧行"]},"2":{"lines":"不应拆成单字"}}}',
                    '{"groups":{"1":{"lines":["旧行"],"seen":"abc"}}}'):
            with self.subTest(raw=raw):
                self.file.write_text(raw, encoding="utf-8")
                self.assertEqual(group_diary.fold_entries(8, [{"text": "新行"}]), 0)
                group_diary.flush()
                self.assertEqual(self.file.read_text(encoding="utf-8"), raw)
                self.assertEqual(sqlite_store.query(self.db, "SELECT * FROM diary_groups"), [])
        _write(self.file, {"groups": {"1": {"lines": ["已修复"]}}})
        self.assertEqual(group_diary.diary_lines(1), ["已修复"])

    def test_clear_commits_only_the_requested_group_and_rolls_back_on_failure(self):
        group_diary.fold_entries(1001, [{"message_id": "a", "text": "甲群原文"}])
        group_diary.flush()
        group_diary.fold_entries(1002, [{"message_id": "b", "text": "乙群未提交"}])
        with patch.object(group_diary._db, "transaction", side_effect=OSError("busy")):
            with self.assertRaises(group_diary.DiaryStorageError):
                group_diary.clear_group(1001)
        self.assertEqual(group_diary.diary_lines(1001), ["甲群原文"])
        self.assertEqual(group_diary.clear_group(1001), 1)
        self.assertEqual(sqlite_store.query(self.db, "SELECT * FROM diary_groups"), [])
        group_diary.flush()
        self._restart()
        self.assertEqual(group_diary.diary_lines(1001), [])
        self.assertEqual(group_diary.diary_lines(1002), ["乙群未提交"])

    def test_import_once_then_persist(self):
        _write(self.file, {"v": 1, "groups": {"1001": {"lines": ["10-01 09:00 甲：开黑"], "seen": ["m1"], "updated": 5}}})
        group_diary._loaded = False
        self.assertIn("开黑", group_diary.format_diary(1001))
        self.assertTrue(self.file.with_name("group_diary.json.migrated").exists())
        group_diary.fold_entries(1001, [{"message_id": "m1", "name": "甲", "text": "重复的不记"},
                                        {"message_id": "m2", "name": "乙", "text": "几点"}])
        group_diary.flush()
        group_diary._loaded = False
        group_diary._data = {"v": 1, "groups": {}}
        text = group_diary.format_diary(1001)
        self.assertIn("几点", text)
        self.assertNotIn("重复的不记", text)
        self.assertEqual(group_diary.clear_group(1001), 2)
        group_diary._loaded = False
        self.assertEqual(group_diary.format_diary(1001), "")


class GroupMemesSqliteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.file = Path(self.tmp.name) / "group_memes.json"
        self.addCleanup(gm.reset_for_tests, data_file=gm._DEFAULT_JSON)

    def test_import_once_then_persist(self):
        _write(self.file, {"v": 1, "groups": {"77": {"p": {"草": {"c": 9, "t": 1.0}, "好耶": {"c": 1, "t": 2.0}}}}})
        gm.reset_for_tests(data_file=self.file)
        gm._loaded = False
        self.assertIn("草×9", gm.format_tags(77))
        self.assertTrue(self.file.with_name("group_memes.json.migrated").exists())
        for _ in range(3):
            gm.observe(77, "好耶")
        gm.flush()
        gm.reset_for_tests(data_file=self.file)
        gm._loaded = False
        self.assertIn("好耶×4", gm.format_tags(77))
        rows = sqlite_store.query(self.file.with_suffix(".db"), "SELECT count(*) c FROM group_memes WHERE group_id='77'")
        self.assertEqual(rows[0]["c"], 2)


class SafetyTests(unittest.TestCase):
    def test_tests_never_touch_real_data(self):
        self.assertTrue(os.getenv("AI_CHAT_DB"))
        self.assertNotIn(str(Path.cwd() / "data"), str(sqlite_store.DEFAULT_DB))

    def test_real_json_not_imported_under_test_env(self):
        with tempfile.TemporaryDirectory() as other, tempfile.TemporaryDirectory() as dbdir:
            j = Path(other) / "x.json"
            _write(j, {"groups": {}})
            self.assertFalse(sqlite_store.import_json_once(Path(dbdir) / "a.db", j, "group_memes", lambda c, d: None))
            self.assertTrue(j.exists())


if __name__ == "__main__":
    unittest.main()
