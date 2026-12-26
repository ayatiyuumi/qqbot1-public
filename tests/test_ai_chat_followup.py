"""免 @ 续话窗口与判断解析的单元测试。"""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from nonebot.adapters.onebot.v11 import Message, MessageSegment
from nonebot.adapters.onebot.v11.event import Reply

from src.plugins.ai_chat import followup, handlers, llm
from tests.test_ai_chat_mentions import BOT_ID, GROUP_ID, group_event


class FollowupWindowTests(unittest.TestCase):
    def setUp(self) -> None:
        followup.clear_all()
        self._enabled = followup.config.FOLLOWUP_ENABLED
        self._window = followup.config.FOLLOWUP_WINDOW_SECONDS

    def tearDown(self) -> None:
        followup.config.FOLLOWUP_ENABLED = self._enabled
        followup.config.FOLLOWUP_WINDOW_SECONDS = self._window
        followup.clear_all()

    def test_window_opens_and_expires(self) -> None:
        followup.config.FOLLOWUP_WINDOW_SECONDS = 60
        followup.config.FOLLOWUP_ENABLED = True
        followup.note_addressed(1, 2, now=100.0)
        self.assertTrue(followup.in_window(1, 2, now=159.0))
        self.assertFalse(followup.in_window(1, 2, now=161.0))
        self.assertFalse(followup.in_window(1, 99, now=110.0))

    def test_window_disabled(self) -> None:
        followup.config.FOLLOWUP_ENABLED = False
        followup.config.FOLLOWUP_WINDOW_SECONDS = 60
        followup.note_addressed(1, 2, now=100.0)
        self.assertFalse(followup.in_window(1, 2, now=101.0))

    def test_default_off_and_skips_messages_aimed_elsewhere(self) -> None:
        self.assertFalse(followup.config.FOLLOWUP_ENABLED)
        followup.config.FOLLOWUP_ENABLED = True
        followup.config.FOLLOWUP_WINDOW_SECONDS = 60
        followup.note_addressed(GROUP_ID, 101)
        plain = group_event(Message("那为什么"))
        self.assertTrue(handlers._is_followup_chat(plain, to_me=False))
        mentioned = group_event(MessageSegment.at(202) + Message("不了"))
        self.assertFalse(handlers._is_followup_chat(mentioned, to_me=False))
        quoted = group_event(Message("不了"))
        quoted.reply = Reply(
            time=0, message_type="group", message_id=8, real_id=8,
            sender={"user_id": 202, "nickname": "别人"},
            message=Message("原话"),
        )
        self.assertFalse(handlers._is_followup_chat(quoted, to_me=False))
        quoted_bot = group_event(MessageSegment.reply(9) + Message("接着说"))
        self.assertFalse(handlers._is_followup_chat(quoted_bot, to_me=False))
        self.assertFalse(handlers._message_names_someone_else(plain))
        aside = group_event(MessageSegment.at(202) + Message("不了"))
        aside.reply = Reply(
            time=0, message_type="group", message_id=10, real_id=10,
            sender={"user_id": BOT_ID, "nickname": "纸鸢"},
            message=Message("你能玩什么"),
        )
        self.assertFalse(handlers._is_natural_chat(aside, to_me=True))
        still = group_event(Message("那你能玩什么"))
        still.reply = Reply(
            time=0, message_type="group", message_id=11, real_id=11,
            sender={"user_id": BOT_ID, "nickname": "纸鸢"},
            message=Message("上一句"),
        )
        self.assertTrue(handlers._is_natural_chat(still, to_me=True))


class FollowupVerdictTests(unittest.TestCase):
    def test_parse_verdict(self) -> None:
        cases = [
            ("YES", True),
            ("yes", True),
            ("NO", False),
            ("no.", False),
            ("YES\n顺便说一句", True),
            ("是", True),
            ("不是", False),
            ("也许吧", None),
            ("", None),
            ("YES or NO", None),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertIs(followup.parse_verdict(raw), expected)


class FollowupClassifyTests(unittest.IsolatedAsyncioTestCase):
    async def test_is_speaking_to_bot_yes(self) -> None:
        model = {"command": "deepseek", "api_key": "x", "base_url": "http://x", "model": "m"}
        with patch.object(llm, "call_model", new=AsyncMock(return_value=llm.ModelReply(content="YES"))):
            self.assertTrue(
                await followup.is_speaking_to_bot(
                    user_text="那为什么？",
                    recent_chat="用户：今天天气怎样\n你发出：有点阴",
                    model=model,
                )
            )

    async def test_is_speaking_to_bot_fails_closed(self) -> None:
        model = {"command": "deepseek", "api_key": "x", "base_url": "http://x", "model": "m"}
        with patch.object(llm, "call_model", new=AsyncMock(side_effect=RuntimeError("boom"))):
            self.assertFalse(
                await followup.is_speaking_to_bot(user_text="那为什么？", recent_chat="", model=model)
            )
        with patch.object(llm, "call_model", new=AsyncMock(return_value=llm.ModelReply(content="嗯"))):
            self.assertFalse(
                await followup.is_speaking_to_bot(user_text="那为什么？", recent_chat="", model=model)
            )
        self.assertFalse(
            await followup.is_speaking_to_bot(user_text="那为什么？", recent_chat="", model=None)
        )
