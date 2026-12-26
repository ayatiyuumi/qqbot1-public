# -*- coding: utf-8 -*-
"""/botinfo 文案与人设读取；不访问 QQ。"""

from __future__ import annotations

from pathlib import Path
import unittest
from unittest.mock import AsyncMock

import nonebot
from nonebot.adapters.onebot.v11 import Adapter

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.bot_info import handlers


class BotInfoTests(unittest.IsolatedAsyncioTestCase):
    def test_format_info(self) -> None:
        text = handlers.format_info(latency_ms=23.4, plugin_count=12, persona="ZY（zy）")
        self.assertIn("【机器人信息】", text)
        self.assertIn("延迟：23 ms", text)
        self.assertIn("已加载插件：12", text)
        self.assertIn("当前人设：ZY（zy）", text)
        missing = handlers.format_info(latency_ms=None, plugin_count=0, persona="未设置")
        self.assertIn("延迟：测不到", missing)

    def test_persona_uses_bot_core_not_ai_chat_plugin(self) -> None:
        source = (Path(__file__).resolve().parents[1] / "src/plugins/bot_info/handlers.py").read_text(encoding="utf-8")
        self.assertNotIn("from src.plugins.ai_chat", source)
        self.assertNotIn("import src.plugins.ai_chat", source)
        self.assertIn("from src.bot_core import persona", source)
        label = handlers.persona_label(None)
        self.assertTrue(isinstance(label, str) and label)

    async def test_measure_latency_uses_get_status(self) -> None:
        bot = AsyncMock()
        bot.get_status = AsyncMock(return_value={"good": True})
        ms = await handlers.measure_latency(bot)
        bot.get_status.assert_awaited()
        self.assertIsNotNone(ms)
        self.assertGreaterEqual(ms, 0.0)

    async def test_measure_latency_falls_back_then_none(self) -> None:
        bot = AsyncMock()
        bot.get_status = AsyncMock(side_effect=RuntimeError("no status"))
        bot.get_login_info = AsyncMock(side_effect=RuntimeError("no login"))
        self.assertIsNone(await handlers.measure_latency(bot))


if __name__ == "__main__":
    unittest.main()
