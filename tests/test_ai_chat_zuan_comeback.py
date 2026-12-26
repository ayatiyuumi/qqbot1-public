# -*- coding: utf-8 -*-
"""祖安回击拦截：触发匹配、to_me、句库池与不走模型。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.ai_chat import handlers, zuan_comeback as zc  # noqa: E402


def _event(*, text: str, group_id: int | None = 1, user_id: int = 100, self_id: int = 999):
    return SimpleNamespace(
        get_plaintext=lambda: text,
        user_id=user_id,
        self_id=self_id,
        group_id=group_id,
        message_type="group" if group_id is not None else "private",
    )


class TriggerMatchTests(unittest.TestCase):
    def test_chinese_insult_hits(self):
        self.assertTrue(zc.looks_like_insult("你真是个傻逼"))
        self.assertTrue(zc.looks_like_insult("操你妈"))
        self.assertTrue(zc.looks_like_insult("nmsl"))

    def test_sb_boundary_positive(self):
        self.assertTrue(zc.looks_like_insult("sb"))
        self.assertTrue(zc.looks_like_insult("你真 sb"))
        self.assertTrue(zc.looks_like_insult("SB！"))
        self.assertTrue(zc.looks_like_insult("真是个sb啊"))

    def test_sb_false_positive_inside_token(self):
        self.assertFalse(zc.looks_like_insult("usb接口"))
        self.assertFalse(zc.looks_like_insult("asb测试"))
        self.assertFalse(zc.looks_like_insult("sbx协议"))
        self.assertFalse(zc.looks_like_insult("今天天气不错"))

    def test_extra_triggers(self):
        with patch.dict("os.environ", {"AI_CHAT_ZUAN_EXTRA_TRIGGERS": "瞎骂人,foo"}, clear=False):
            words = zc.all_triggers()
            self.assertIn("瞎骂人", words)
            self.assertTrue(zc.looks_like_insult("你别瞎骂人", triggers=words))


class GateTests(unittest.TestCase):
    def test_requires_to_me_in_group(self):
        ev = _event(text="傻逼")
        self.assertFalse(zc._should_comeback(ev, to_me=False))

    def test_private_with_insult(self):
        ev = _event(text="你个傻逼", group_id=None)
        with patch.object(zc, "enabled", return_value=True):
            self.assertTrue(zc._should_comeback(ev, to_me=True))

    def test_slash_command_skipped(self):
        ev = _event(text="/think 你是傻逼吗")
        self.assertFalse(zc._should_comeback(ev, to_me=True))

    def test_own_message_skipped(self):
        ev = _event(text="傻逼", user_id=999, self_id=999)
        self.assertFalse(zc._should_comeback(ev, to_me=True))

    def test_disabled(self):
        ev = _event(text="傻逼")
        with patch.dict("os.environ", {"AI_CHAT_ZUAN_COMEBACK": "0"}, clear=False):
            self.assertFalse(zc.enabled())
            self.assertFalse(zc._should_comeback(ev, to_me=True))


class PoolTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "zuan_replies.json"
        payload = {
            "version": 1,
            "items": [
                {"text": "温和一句", "intensity": "mild", "sources": ["t"]},
                {"text": "猛烈一句", "intensity": "violent", "sources": ["t"]},
                {"text": "未标一句", "intensity": "unspecified", "sources": ["t"]},
            ],
        }
        self.path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        zc._cache_path = None
        zc._cache_mtime = None
        zc._cache_mild = []
        zc._cache_all = []

    def tearDown(self):
        self.tmp.cleanup()
        zc._cache_path = None
        zc._cache_mtime = None
        zc._cache_mild = []
        zc._cache_all = []

    def test_mild_default_excludes_violent(self):
        with (
            patch.object(zc, "replies_path", return_value=self.path),
            patch.dict("os.environ", {"AI_CHAT_ZUAN_POOL": "mild"}, clear=False),
        ):
            picks = {zc.pick_reply("mild") for _ in range(40)}
        self.assertIn("温和一句", picks)
        self.assertNotIn("猛烈一句", picks)
        self.assertNotIn("未标一句", picks)

    def test_all_pool_includes_violent(self):
        with (
            patch.object(zc, "replies_path", return_value=self.path),
            patch.dict("os.environ", {"AI_CHAT_ZUAN_POOL": "all"}, clear=False),
        ):
            picks = {zc.pick_reply("all") for _ in range(80)}
        self.assertTrue({"温和一句", "猛烈一句", "未标一句"} <= picks)


class HandlerNoModelTests(unittest.IsolatedAsyncioTestCase):
    async def test_handler_finishes_without_llm(self):
        ev = _event(text="傻逼")
        matcher = Mock()
        matcher.finish = AsyncMock(side_effect=RuntimeError("FINISHED"))
        bot = AsyncMock()
        with (
            patch.object(zc, "enabled", return_value=True),
            patch.object(zc, "pick_reply", return_value="回你一句"),
            patch.object(handlers, "handle_chat", new_callable=AsyncMock) as handle_chat,
            patch.object(handlers, "_chat", new_callable=AsyncMock) as chat,
        ):
            with self.assertRaises(RuntimeError) as ctx:
                await zc.handle_zuan_comeback(bot, ev, matcher)
        self.assertEqual(str(ctx.exception), "FINISHED")
        matcher.finish.assert_awaited_once_with("回你一句")
        handle_chat.assert_not_awaited()
        chat.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
