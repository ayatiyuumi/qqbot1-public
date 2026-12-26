# -*- coding: utf-8 -*-
"""机器人自己发出的消息会进入下一步聊天能读到的上下文。不调模型、不发 QQ。"""

from __future__ import annotations

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, GroupMessageEvent, Message, PrivateMessageEvent

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.bot_core.qq_mentions import describe_outbound_message
from src.plugins.ai_chat import chat_prompt, group_context


class OutboundTextTests(unittest.TestCase):
    def test_text_image_and_music_stay_short(self) -> None:
        text = describe_outbound_message([
            {"type": "text", "data": {"text": "抽到了小明"}},
            {"type": "image", "data": {"file": "fortune.jpg"}},
        ])
        self.assertEqual(text, "抽到了小明 [图片]")
        music = describe_outbound_message(
            {"type": "music", "data": {"type": "163", "id": "1", "title": "晴天"}}
        )
        self.assertEqual(music, "音乐：晴天")
        self.assertEqual(
            describe_outbound_message({"type": "forward", "data": {"id": "9"}}),
            "合并转发",
        )


class OwnSendTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.enterContext(patch.multiple(group_context, _group_buffer={}, _own_private={}))

    def _event(self) -> GroupMessageEvent:
        return GroupMessageEvent(
            time=0, self_id=5, post_type="message", sub_type="normal",
            user_id=1, message_type="group", group_id=7,
            message_id=2, message=Message("刚才那个呢"), original_message=Message("刚才那个呢"),
            raw_message="刚才那个呢", font=0,
            sender={"user_id": 1, "nickname": "问"}, to_me=True,
        )

    async def test_group_plugin_text_is_labeled_as_own(self) -> None:
        bot = SimpleNamespace(self_id="5")
        note = group_context.note_own_send
        note(bot, "send_msg", {
            "message_type": "group",
            "group_id": 7,
            "user_id": 1,
            "message": "今日人品 87",
        }, {"message_id": 90})
        note(bot, "send_msg", {
            "message_type": "group",
            "group_id": 7,
            "user_id": 1,
            "message": "今日人品 87",
        }, {"message_id": 90})
        text = await group_context.build_group_context(self._event())
        self.assertEqual(text.count("你发出：今日人品 87"), 1)
        self.assertIn("你发出：今日人品 87", text)

    async def test_private_send_and_failed_api_stay_separate(self) -> None:
        bot = SimpleNamespace(self_id="5")
        group_context.note_own_send(bot, "send_private_msg", {
            "message_type": "private",
            "user_id": 42,
            "message": [{"type": "image", "data": {"file": "card.jpg"}}],
        }, {"message_id": 3})
        private = group_context.format_own_private(42)
        self.assertIn("你发出：[图片]", private)
        await group_context.own_send_hook(
            bot, RuntimeError("发送失败"), "send_group_msg",
            {"group_id": 7, "message": "不该出现"}, None,
        )
        self.assertNotIn(7, group_context._group_buffer)

    async def test_private_prompt_follows_receiving_bot_even_with_same_peer_and_message_id(self):
        for bot_id, text in ((5, "账号甲"), (6, "账号乙")):
            group_context.note_own_send(SimpleNamespace(self_id=str(bot_id)), "send_private_msg",
                                        {"user_id": 42, "message": text}, {"message_id": 3})
        for bot_id, expected in ((5, "账号甲"), (6, "账号乙"), (7, "")):
            event = PrivateMessageEvent.model_construct(self_id=bot_id, user_id=42)
            notes = await chat_prompt.context_notes(event, [], with_group_context=True, use_persona=True)
            self.assertEqual([s.split("你发出：")[-1] for s in notes], [expected] if expected else [])
        # 旧调用没有给出机器人账号，存在歧义时不得把两个私聊拼在一起。
        self.assertEqual(group_context.format_own_private(42), "")

    async def test_only_sending_forward_messages_counts_and_explicit_private_route_wins(self):
        bot = SimpleNamespace(self_id="5")
        data = {"group_id": 7, "user_id": 42, "messages": [{"content": "不展开"}]}
        group_context.note_own_send(bot, "get_forward_msg", data, {"message_id": 10})
        self.assertFalse(group_context._group_buffer)
        group_context.note_own_send(bot, "send_private_forward_msg", data, {"message_id": 11})
        self.assertFalse(group_context._group_buffer)
        self.assertTrue(group_context.format_own_private(42).endswith("你发出：合并转发"))
        group_context.note_own_send(bot, "send_group_forward_msg", data, {"message_id": 12})
        self.assertEqual([e["text"] for e in group_context._group_buffer[7]], ["合并转发"])

    async def test_suppression_is_task_local_and_resets_after_errors(self):
        bot = SimpleNamespace(self_id="5")
        entered, release = asyncio.Event(), asyncio.Event()

        def send(text):
            group_context.note_own_send(bot, "send_private_msg", {"user_id": 42, "message": text}, None)

        async def suppressed():
            with self.assertRaises(RuntimeError), group_context.skip_outbound_context():
                entered.set()
                await release.wait()
                send("隐藏消息")
                raise RuntimeError("模拟独立命令失败")
            send("恢复后")

        async def ordinary():
            await entered.wait()
            send("并发消息")
            release.set()

        await asyncio.wait_for(asyncio.gather(suppressed(), ordinary()), 2)
        self.assertEqual([line.split("你发出：")[-1] for line in group_context.format_own_private(42).splitlines()],
                         ["并发消息", "恢复后"])

    def test_private_capacity_rapid_duplicates_and_expiry(self):
        bot = SimpleNamespace(self_id="5")
        with patch.object(group_context.config, "GROUP_CONTEXT_MAX_AGE_SECONDS", 60):
            for i in range(10):
                with patch("time.time", return_value=100 + i):
                    for mid in (i + 1, i + 101):
                        group_context.note_own_send(bot, "send_msg", {"user_id": 42, "message": f"行{i}"}, mid)
            kept = group_context.format_own_private(42, now=162)
            self.assertEqual([line.split("你发出：")[-1] for line in kept.splitlines()],
                             [f"行{i}" for i in range(2, 10)])
            self.assertEqual(group_context.format_own_private(42, now=170), "")
            self.assertFalse(group_context._own_private)
