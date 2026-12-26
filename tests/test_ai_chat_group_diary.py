# -*- coding: utf-8 -*-
"""群近日摘要：过期旁听折行、注入，不调模型、不发 QQ。"""

from __future__ import annotations

import tempfile
import time
import unittest
from collections import deque
from pathlib import Path

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, GroupMessageEvent, Message

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.ai_chat import config, group_context, group_diary, handlers


class GroupDiaryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self._orig_file = group_diary.DATA_FILE
        group_diary.DATA_FILE = Path(self.tmp.name) / "diary.json"
        group_diary.reset_for_tests()
        self._orig_buffer = group_context._group_buffer.copy()
        group_context._group_buffer.clear()

    def tearDown(self) -> None:
        group_diary.reset_for_tests()
        group_diary.DATA_FILE = self._orig_file
        group_context._group_buffer.clear()
        group_context._group_buffer.update(self._orig_buffer)

    def test_fold_and_format(self) -> None:
        n = group_diary.fold_entries(
            1001,
            [
                {
                    "message_id": 1,
                    "name": "小明",
                    "text": "周六晚上开黑",
                    "timestamp": time.time() - 4000,
                },
                {
                    "message_id": 1,
                    "name": "小明",
                    "text": "周六晚上开黑",
                    "timestamp": time.time() - 4000,
                },
            ],
        )
        self.assertEqual(n, 1)
        text = group_diary.format_diary(1001)
        self.assertIn("【本群近日摘要】", text)
        self.assertIn("小明", text)
        self.assertIn("开黑", text)
        self.assertEqual(group_diary.clear_group(1001), 1)
        self.assertEqual(group_diary.format_diary(1001), "")

    def test_fold_keeps_long_qq_and_leaves_short_ids_plain(self) -> None:
        group_diary.fold_entries(
            1002,
            [{
                "message_id": 7,
                "user_id": 12345678,
                "name": "小明",
                "text": "周六晚上开黑",
                "timestamp": time.time(),
            }],
        )
        self.assertIn("小明（QQ：12345678）", group_diary.format_diary(1002))
        group_diary.fold_entries(
            1003,
            [{
                "message_id": 8,
                "user_id": 9,
                "name": "阿强",
                "text": "明天去吃拉面",
                "timestamp": time.time(),
            }],
        )
        plain = group_diary.format_diary(1003)
        self.assertIn("阿强：", plain)
        self.assertNotIn("QQ", plain)

    def test_eavesdrop_dedupe_requires_the_same_sentence(self) -> None:
        longer = [{
            "role": "user",
            "user_id": "12345678",
            "content": "小明（QQ：12345678）：不是周六晚上开黑记得带麦",
        }]
        _ids, texts = handlers._history_coverage(longer)
        self.assertFalse(
            group_context._history_already_has(12345678, "周六晚上开黑记得带麦", texts)
        )
        same = [{
            "role": "user",
            "user_id": "12345678",
            "content": "小明（QQ：12345678）：周六晚上开黑记得带麦",
        }]
        _ids, texts = handlers._history_coverage(same)
        self.assertTrue(
            group_context._history_already_has(12345678, "周六晚上开黑记得带麦", texts)
        )
        self.assertFalse(group_context._history_already_has(12345678, "开黑", texts))

    async def test_prune_folds_expired_into_diary(self) -> None:
        old = time.time() - config.GROUP_CONTEXT_MAX_AGE_SECONDS - 10
        group_context._group_buffer[2002] = deque(
            [
                {
                    "user_id": 9,
                    "message_id": 88,
                    "timestamp": old,
                    "name": "阿强",
                    "text": "明天去吃拉面",
                    "image": "",
                }
            ],
            maxlen=config.GROUP_CONTEXT_MAX_MESSAGES,
        )
        event = GroupMessageEvent(
            time=0, self_id=999, post_type="message", sub_type="normal",
            user_id=1, message_type="group", group_id=2002,
            message_id=99, message=Message("hi"), original_message=Message("hi"),
            raw_message="hi", font=0,
            sender={"user_id": 1, "nickname": "测"}, to_me=True,
        )
        text = await group_context.build_group_context(event)
        self.assertIn("近日摘要", text)
        self.assertIn("拉面", text)
        self.assertNotIn(2002, group_context._group_buffer)


class GroupKnowledgeMatchTests(unittest.TestCase):
    def test_match_for_query_picks_related_entries(self) -> None:
        from src.plugins.group_knowledge import config as gk

        original = gk._data
        gk._data = {
            "entries": [
                {
                    "id": 1,
                    "scope": "group:9",
                    "content": "服务器地址是 mc.example.com",
                    "tags": ["服务器"],
                    "updated_at": 1,
                },
                {
                    "id": 2,
                    "scope": "group:9",
                    "content": "周六晚上开黑",
                    "tags": ["开黑"],
                    "updated_at": 2,
                },
            ]
        }
        try:
            hits = gk.match_for_query("group:9", "服务器怎么进")
            self.assertEqual(len(hits), 1)
            self.assertIn("mc.example.com", hits[0]["content"])
            self.assertEqual(gk.match_for_query("group:9", "哈哈"), [])
        finally:
            gk._data = original
