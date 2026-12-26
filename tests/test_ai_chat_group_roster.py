# -*- coding: utf-8 -*-
"""口头档案：从近日摘要和 /记住 抽短名单，不调模型、不发 QQ。"""

from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, GroupMessageEvent, Message

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.ai_chat import config, group_context, group_diary, group_roster
from src.plugins.group_knowledge import config as gk


class GroupRosterTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self._orig_diary = group_diary.DATA_FILE
        group_diary.DATA_FILE = Path(self.tmp.name) / "diary.json"
        group_diary.reset_for_tests()
        self._orig_knowledge = gk._data
        gk._data = {"entries": []}
        self._orig_buffer = group_context._group_buffer.copy()
        group_context._group_buffer.clear()

    def tearDown(self) -> None:
        group_diary.reset_for_tests()
        group_diary.DATA_FILE = self._orig_diary
        gk._data = self._orig_knowledge
        group_context._group_buffer.clear()
        group_context._group_buffer.update(self._orig_buffer)

    def test_parse_diary_and_skip_noise(self) -> None:
        self.assertEqual(
            group_roster.parse_diary_line("10-29 21:00 小明：周六晚上开黑"),
            ("小明", "周六晚上开黑"),
        )
        self.assertEqual(
            group_roster.parse_diary_line("10-29 21:00 小明（QQ：12345678）：周六晚上开黑"),
            ("小明", "周六晚上开黑"),
        )
        self.assertEqual(
            group_roster.split_diary_speaker("小明：看这个（QQ：12345678）：真的"),
            ("小明", "看这个（QQ：12345678）：真的", ""),
        )
        self.assertIsNone(group_roster.parse_diary_line("小明：哈哈"))
        self.assertIsNone(group_roster.parse_diary_line("小明：[图片]"))
        self.assertIsNone(group_roster.parse_diary_line("服务器地址：看群公告"))

    def test_knowledge_fact_skips_server_address(self) -> None:
        self.assertEqual(
            group_roster.parse_knowledge_fact("小明是北邮的", set()),
            ("小明", "北邮的"),
        )
        self.assertIsNone(group_roster.parse_knowledge_fact("服务器地址是 mc.example.com", set()))
        self.assertEqual(
            group_roster.parse_knowledge_fact("阿强周六要开黑", {"阿强"}),
            ("阿强", "周六要开黑"),
        )

    def test_diary_roster_prefers_frequent_speakers(self) -> None:
        group_diary.fold_entries(
            301,
            [
                {"message_id": 1, "name": "小明", "text": "今晚开黑", "timestamp": time.time()},
                {"message_id": 2, "name": "阿强", "text": "明天拉面", "timestamp": time.time()},
                {"message_id": 3, "name": "小明", "text": "改到周六", "timestamp": time.time()},
            ],
        )
        pairs = group_roster.roster_pairs(301)
        names = [name for name, _ in pairs]
        self.assertEqual(names[0], "小明")
        self.assertIn("改到周六", dict(pairs)["小明"])
        text = group_roster.format_roster(301)
        self.assertIn("【本群口头档案】", text)
        self.assertLessEqual(len(text), group_roster.MAX_INJECT_CHARS + len(group_roster.HEADER) + 1)

    def test_knowledge_overrides_diary_for_same_person(self) -> None:
        group_diary.fold_entries(
            302,
            [{"message_id": 1, "name": "小明", "text": "今晚开黑", "timestamp": time.time()}],
        )
        gk._data = {
            "entries": [
                {
                    "id": 1,
                    "scope": "group:302",
                    "content": "小明是北邮的",
                    "tags": [],
                    "updated_at": 1,
                }
            ]
        }
        pairs = dict(group_roster.roster_pairs(302))
        self.assertEqual(pairs["小明"], "北邮的")

    def test_empty_without_diary_or_facts(self) -> None:
        self.assertEqual(group_roster.format_roster(303), "")

    def test_diary_qq_survives_without_the_hour_buffer(self) -> None:
        group_diary.fold_entries(
            306,
            [{
                "message_id": 1,
                "user_id": 12345678,
                "name": "小明",
                "text": "周六晚上开黑",
                "timestamp": time.time(),
            }],
        )
        group_context._group_buffer.pop(306, None)
        group_context._speakers.pop(306, None)
        self.addCleanup(group_context._speakers.pop, 306, None)
        unique, ambiguous = group_context.identity_partitions(306, [])
        self.assertEqual(unique.get("小明"), "12345678")
        self.assertNotIn("小明", ambiguous)
        text = group_roster.format_roster(306)
        self.assertIn("小明（QQ：12345678）", text)
        self.assertIn("开黑", text)

    def test_same_name_two_diary_accounts_stay_ambiguous(self) -> None:
        now = time.time()
        group_diary.fold_entries(
            307,
            [
                {"message_id": 1, "user_id": 12345678, "name": "小明", "text": "今晚开黑", "timestamp": now},
                {"message_id": 2, "user_id": 87654321, "name": "小明", "text": "改到周六", "timestamp": now},
            ],
        )
        text = group_roster.format_roster(307)
        self.assertIn("小明（同名）", text)
        self.assertNotIn("12345678", text)
        live = group_roster.format_roster(307, name_to_qq={"小明": "12345678"})
        self.assertIn("小明（QQ：12345678）", live)
        self.assertNotIn("同名", live)

    async def test_context_injects_roster(self) -> None:
        group_diary.fold_entries(
            304,
            [{"message_id": 1, "name": "阿强", "text": "明天去吃拉面", "timestamp": time.time()}],
        )
        event = GroupMessageEvent(
            time=0, self_id=999, post_type="message", sub_type="normal",
            user_id=1, message_type="group", group_id=304,
            message_id=99, message=Message("hi"), original_message=Message("hi"),
            raw_message="hi", font=0,
            sender={"user_id": 1, "nickname": "测"}, to_me=True,
        )
        text = await group_context.build_group_context(event)
        self.assertIn("口头档案", text)
        self.assertIn("阿强", text)
        self.assertIn("拉面", text)

    async def test_inject_flag_off(self) -> None:
        group_diary.fold_entries(
            305,
            [{"message_id": 1, "name": "阿强", "text": "明天去吃拉面", "timestamp": time.time()}],
        )
        event = GroupMessageEvent(
            time=0, self_id=999, post_type="message", sub_type="normal",
            user_id=1, message_type="group", group_id=305,
            message_id=99, message=Message("hi"), original_message=Message("hi"),
            raw_message="hi", font=0,
            sender={"user_id": 1, "nickname": "测"}, to_me=True,
        )
        original = config.GROUP_ROSTER_INJECT
        config.GROUP_ROSTER_INJECT = False
        try:
            text = await group_context.build_group_context(event)
        finally:
            config.GROUP_ROSTER_INJECT = original
        self.assertNotIn("口头档案", text)
        self.assertIn("近日摘要", text)


if __name__ == "__main__":
    unittest.main()
