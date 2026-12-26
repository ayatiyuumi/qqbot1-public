# -*- coding: utf-8 -*-
"""Optimize phases (limits removed): PII scrub, backup, sticker soft-delete, docs."""

from __future__ import annotations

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



class MemoryPiiTests(unittest.TestCase):
    def test_scrub(self) -> None:
        from src.plugins.ai_chat.memory_pii import scrub_pii
        raw = "电话13800000000邮箱test@example.invalid证110000200001010000其他"
        out = scrub_pii(raw)
        self.assertNotIn("13800000000", out)
        self.assertNotIn("test@example.invalid", out)
        self.assertNotIn("110000200001010000", out)
        self.assertIn("已隐藏", out)


class BackupStoreTests(unittest.TestCase):
    def test_make_backup_and_prune(self) -> None:
        from src.bot_core import backup_store, sqlite_store

        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        db = root / "ai_chat.db"
        with sqlite_store.transaction(db) as conn:
            conn.execute("INSERT INTO meta VALUES ('test', 'v')")
        with (
            patch.object(backup_store, "db_path", return_value=db),
            patch.object(backup_store, "backup_dir", return_value=root / "snapshots"),
        ):
            folders = [backup_store.make_backup(keep=2) for _ in range(3)]
        self.assertFalse(folders[0].exists())
        for folder in folders[1:]:
            with sqlite_store.readonly(folder / "ai_chat.db") as conn:
                self.assertEqual(conn.execute("SELECT v FROM meta").fetchall(), [("v",)])
        self.assertIn("恢复", backup_store.restore_hint())


class StickerSoftDeleteTests(unittest.TestCase):
    def test_cap_library_source_soft(self) -> None:
        src = Path("src/plugins/ai_chat/contextual_sticker.py").read_text(encoding="utf-8")
        self.assertIn("soft_deleted", src)
        block = src.split("async def _cap_library")[1].split("\ndef ")[0]
        self.assertIn("sticker_usage_stats()", block)
        self.assertNotIn("unlink(", block)


class MatcherDocTests(unittest.TestCase):
    def test_doc_exists(self) -> None:
        text = Path("docs/matcher_priorities.md").read_text(encoding="utf-8")
        self.assertIn("nbnhhsh", text)
        self.assertIn("to_me", text)


class EnvExampleTests(unittest.TestCase):
    def test_env_example(self) -> None:
        text = Path(".env.example").read_text(encoding="utf-8")
        self.assertIn("DEEPSEEK_API_KEY", text)


class HandlersWiringTests(unittest.TestCase):
    def test_handlers_have_backup_not_usage_limit(self) -> None:
        text = Path("src/plugins/ai_chat/handlers.py").read_text(encoding="utf-8")
        self.assertNotIn("usage_limit", text)
        self.assertNotIn('on_command("usage"', text)
        self.assertNotIn("_USAGE_HOOK", text)
        self.assertIn('on_command("botbackup"', text)


if __name__ == "__main__":
    unittest.main()
