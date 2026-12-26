# -*- coding: utf-8 -*-
"""Gating tests for hidden chat export (/_xport)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, Message

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)


class ChatExportResolveTests(unittest.TestCase):
    def test_resolve_group_prefix(self) -> None:
        from src.plugins.ai_chat import chat_export

        self.assertEqual(chat_export.resolve_session_id("group_123"), "group_123")
        self.assertEqual(chat_export.resolve_session_id("g 456"), "group_456")
        self.assertEqual(chat_export.resolve_session_id("群 789"), "group_789")

    def test_rejects_invalid_session_and_limit_before_database_lookup(self) -> None:
        from src.plugins.ai_chat import chat_export

        with patch.object(chat_export, "list_session_ids", return_value=[]) as lookup:
            for raw in ("group_", "g 0", "群 ²", "²", "group_xyz", "group_12abc",
                        "0", "group_33 extra", "99 12 34", "7" * 5000):
                with self.subTest(raw=raw[:25]):
                    self.assertIsNone(chat_export.resolve_session_id(raw))
            lookup.assert_not_called()
        self.assertEqual(chat_export.parse_limit("g 23 ²"), 80)
        self.assertEqual(chat_export.parse_limit("g 23 " + "7" * 5000), 80)

    def test_parse_limit(self) -> None:
        from src.plugins.ai_chat import chat_export

        self.assertEqual(chat_export.parse_limit("group_1 40"), 40)
        self.assertEqual(chat_export.parse_limit("g 1 12"), 12)
        self.assertEqual(chat_export.parse_limit("999"), 80)
        self.assertEqual(chat_export.parse_limit("999 5000"), 500)


class ChatExportGateTests(unittest.TestCase):
    def test_admin_helper(self) -> None:
        from src.plugins.ai_chat import chat_export

        with patch.object(chat_export, "has_admin_role", return_value=True):
            self.assertTrue(chat_export._is_export_admin(1))
        with patch.object(chat_export, "has_admin_role", return_value=False):
            with patch.object(chat_export, "get_driver") as gd:
                gd.return_value.config.superusers = {"42"}
                self.assertTrue(chat_export._is_export_admin(42))
                self.assertFalse(chat_export._is_export_admin(99))

    def test_command_is_private_rule_and_hidden(self) -> None:
        src = Path("src/plugins/ai_chat/chat_export.py").read_text(encoding="utf-8")
        self.assertIn('on_command(\n    _CMD', src.replace("\r\n", "\n"))
        self.assertIn("rule=Rule(_private_only)", src)
        self.assertIn('"_xport"', src)
        self.assertIn("抽档", src)
        # must not register public help
        self.assertNotIn("register_public_help", src)
        self.assertNotIn("register_admin_route", src)
        init = Path("src/plugins/ai_chat/__init__.py").read_text(encoding="utf-8")
        self.assertIn("chat_export", init)
        # help menus should not mention the trigger
        for path in (
            Path("src/plugins/ai_chat/handlers.py"),
            Path("src/command_catalog.py"),
        ):
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("_xport", text)
            self.assertNotIn("抽档", text)

    def test_format_and_zip(self) -> None:
        from src.plugins.ai_chat import chat_export

        messages = [
            {
                "seq": 1,
                "role": "user",
                "content": "你好",
                "user_id": "1",
                "message_id": "11",
                "message_ids": [],
            },
            {
                "seq": 2,
                "role": "assistant",
                "content": "嗯",
                "user_id": None,
                "message_id": None,
                "message_ids": [],
            },
        ]
        text = chat_export.format_chat_text("group_1", messages)
        self.assertIn("session=group_1", text)
        self.assertIn("你好", text)
        td = Path(tempfile.mkdtemp())
        img = td / "images"
        img.mkdir()
        fake = img / "img_001_11.jpg"
        fake.write_bytes(b"\xff\xd8\xff" + b"abc")
        manifest = [{"message_id": "11", "file": fake.name, "url": "", "source_file": ""}]
        old = Path.cwd()
        try:
            import os

            os.chdir(td)
            (td / "data").mkdir(exist_ok=True)
            zpath = chat_export.build_zip("group_1", messages, img, manifest)
            self.assertTrue(zpath.is_file())
            other = chat_export.build_zip("group_1", messages, img, manifest)
            self.assertNotEqual(zpath, other)
            self.assertTrue(other.is_file())
            import zipfile

            with zipfile.ZipFile(zpath) as zf:
                names = zf.namelist()
                self.assertIn("chat.txt", names)
                self.assertIn("images.json", names)
                self.assertTrue(any(n.startswith("images/") for n in names))
        finally:
            import os

            os.chdir(old)


class ChatExportDbTests(unittest.TestCase):
    def test_load_messages_roundtrip(self) -> None:
        import importlib
        import os
        import sqlite3

        from src.bot_core import sqlite_store

        td = Path(tempfile.mkdtemp())
        db = td / "ai_chat.db"
        os.environ["AI_CHAT_DB"] = str(db)
        importlib.reload(sqlite_store)
        # reload ai_chat db helper path
        from src.plugins.ai_chat import db as aidb
        importlib.reload(aidb)
        from src.plugins.ai_chat import chat_export
        importlib.reload(chat_export)

        conn = sqlite_store.connect(db)
        conn.execute(
            "INSERT INTO chat_sessions(session_id, pos, updated) VALUES(?,?,?)",
            ("group_9", 0, 1.0),
        )
        conn.execute(
            "INSERT INTO chat_messages(session_id, seq, role, content, user_id, message_id, message_ids) "
            "VALUES(?,?,?,?,?,?,?)",
            ("group_9", 0, "user", "hi", "7", "100", None),
        )
        conn.execute(
            "INSERT INTO chat_messages(session_id, seq, role, content, user_id, message_id, message_ids) "
            "VALUES(?,?,?,?,?,?,?)",
            ("group_9", 1, "assistant", "yo", None, None, None),
        )
        msgs = chat_export.load_session_messages("group_9", limit=10)
        self.assertEqual(len(msgs), 2)
        self.assertEqual(msgs[0]["content"], "hi")
        self.assertEqual(chat_export.resolve_session_id("9"), "group_9")
        conn.executemany(
            "INSERT INTO chat_sessions(session_id, pos, updated) VALUES(?,?,?)",
            [(str(i), 0, 3.0) for i in range(100, 135)],
        )
        self.assertEqual(chat_export.resolve_session_id("9"), "group_9")
        try:
            sqlite_store.close_all()
        except Exception:
            pass
        os.environ.pop("AI_CHAT_DB", None)


if __name__ == "__main__":
    unittest.main()
