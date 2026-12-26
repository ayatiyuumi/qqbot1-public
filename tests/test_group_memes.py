# -*- coding: utf-8 -*-
"""group_memes: compact store + inject budget; no outbound."""

from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, GroupMessageEvent, Message

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.bot_core import group_memes as gm  # noqa: E402
from src.plugins.ai_chat import config, group_context  # noqa: E402


class GroupMemesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.data_file = Path(self.temp.name) / "group_memes.json"
        gm.reset_for_tests(data_file=self.data_file)

    def test_normalize_skips_commands_urls_long(self) -> None:
        self.assertIsNone(gm.normalize_phrase("/help"))
        self.assertIsNone(gm.normalize_phrase("https://example.com"))
        self.assertIsNone(gm.normalize_phrase("a"))
        self.assertIsNone(gm.normalize_phrase("1" * 30))
        self.assertEqual(gm.normalize_phrase("  好耶  "), "好耶")

    def test_observe_counts_and_tags_only_after_threshold(self) -> None:
        gid = 1001
        self.assertEqual(gm.format_tags(gid), "")
        for _ in range(gm.MIN_COUNT_FOR_TAG - 1):
            self.assertEqual(gm.observe(gid, "草"), "草")
        self.assertEqual(gm.format_tags(gid), "")
        self.assertEqual(gm.observe(gid, "草"), "草")
        tags = gm.format_tags(gid)
        self.assertTrue(tags.startswith("本群高频梗："), tags)
        self.assertIn("草×", tags)

    def test_inject_respects_char_and_count_budget(self) -> None:
        gid = 1002
        for i in range(20):
            phrase = f"梗{i:02d}"
            for _ in range(gm.MIN_COUNT_FOR_TAG + i):
                gm.observe(gid, phrase)
        tags = gm.format_tags(gid)
        self.assertLessEqual(len(tags), gm.MAX_INJECT_CHARS)
        body = tags.split("：", 1)[-1]
        parts = [p for p in body.split("、") if p]
        self.assertLessEqual(len(parts), gm.MAX_INJECT_PHRASES)
        self.assertLess(len(parts), 20)

    def test_prune_caps_stored(self) -> None:
        gid = 1003
        for i in range(gm.MAX_STORED_PER_GROUP + 30):
            gm.observe(gid, f"p{i:03d}x")
        bucket = gm._group_bucket(gid)
        self.assertLessEqual(len(bucket["p"]), gm.MAX_STORED_PER_GROUP + 16)
        gm._prune_bucket(bucket, time.time())
        self.assertLessEqual(len(bucket["p"]), gm.MAX_STORED_PER_GROUP)

    def test_clear_group(self) -> None:
        gid = 1004
        for _ in range(5):
            self.assertIsNotNone(gm.observe(gid, "寄"))
        removed = gm.clear_group(gid)
        self.assertGreater(removed, 0)
        self.assertEqual(gm.format_tags(gid), "")
        self.assertTrue(self.data_file.with_suffix(".db").exists())

    def test_persist_reload(self) -> None:
        gid = 1005
        for _ in range(gm.MIN_COUNT_FOR_TAG):
            gm.observe(gid, "好耶")
        gm.flush()
        gm.reset_for_tests(data_file=self.data_file)
        gm._loaded = False
        tags = gm.format_tags(gid)
        self.assertIn("好耶", tags)


class GroupContextMemeInjectTests(unittest.IsolatedAsyncioTestCase):
    async def test_build_includes_meme_line(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        gm.reset_for_tests(data_file=Path(temp.name) / "m.json")
        gid = 2002
        for _ in range(gm.MIN_COUNT_FOR_TAG):
            gm.observe(gid, "绝绝子")

        group_context._group_buffer.clear()
        message = Message("你好")
        payload = dict(
            time=0,
            self_id=11,
            post_type="message",
            message_type="group",
            sub_type="normal",
            message_id=99,
            group_id=gid,
            user_id=42,
            message=message,
            original_message=message,
            raw_message="你好",
            font=0,
            sender={"card": "测", "nickname": "测"},
        )
        event = GroupMessageEvent.model_validate(payload)
        with patch.object(config, "GROUP_MEMES_INJECT", True):
            text = await group_context.build_group_context(event)
        self.assertIn("本群高频梗：", text)
        self.assertIn("绝绝子", text)


if __name__ == "__main__":
    unittest.main()
