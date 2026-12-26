# -*- coding: utf-8 -*-
"""识图默认走 Grok，失败再回退 DeepSeek（不打真实 API）。"""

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

from src.plugins.ai_chat import config, vision


GROK = {
    "command": "grok",
    "label": "Grok",
    "base_url": "http://127.0.0.1:18787/v1",
    "api_key": "sk-test-grok",
    "model": "grok-4.7",
    "reasoning_effort": "high",
}

DEEPSEEK = {
    "command": "deepseek",
    "label": "DeepSeek",
    "base_url": "https://api.deepseek.com",
    "api_key": "sk-test-ds",
    "model": "deepseek-flash",
}


class VisionGrokConfigTests(unittest.IsolatedAsyncioTestCase):
    def test_iter_prefers_grok_then_deepseek(self) -> None:
        with patch.object(config, "_MODELS", [DEEPSEEK, GROK]), \
             patch.object(config, "VISION_COMMAND", "grok"), \
             patch.object(config, "VISION_FALLBACK_COMMANDS", ("deepseek",)):
            cmds = [item["command"] for item in vision._iter_vision_configs()]
            selected = vision._get_vision_config()
        self.assertEqual(cmds, ["grok", "deepseek"])
        self.assertEqual(selected["model"], "grok-4.7")

    async def test_call_vision_uses_low_effort_for_grok(self) -> None:
        captured = {}

        class _Resp:
            status_code = 200
            text = "{}"

            def json(self):
                return {"choices": [{"message": {"content": "一只猫"}}], "usage": {}}

        class _Client:
            async def post(self, url, json=None, headers=None, timeout=None):
                captured["url"] = url
                captured["payload"] = json
                return _Resp()

            async def aclose(self):
                return None

        with patch.object(config, "_MODELS", [GROK, DEEPSEEK]), \
             patch.object(config, "VISION_COMMAND", "grok"), \
             patch.object(config, "VISION_FALLBACK_COMMANDS", ("deepseek",)), \
             patch("src.plugins.ai_chat.llm.borrow_http_client", return_value=(_Client(), True)):
            desc = await vision._call_vision(b"fake-bytes", "image/jpeg")
        self.assertEqual(desc, "一只猫")
        self.assertEqual(captured["url"], "http://127.0.0.1:18787/v1/chat/completions")
        self.assertEqual(captured["payload"]["model"], "grok-4.7")
        self.assertEqual(captured["payload"]["reasoning_effort"], "low")
        self.assertNotIn("thinking", captured["payload"])

    async def test_call_vision_falls_back_to_deepseek(self) -> None:
        order = []

        class _Resp:
            def __init__(self, status, content="一只狗"):
                self.status_code = status
                self.text = "boom" if status != 200 else "{}"
                self._content = content

            def json(self):
                return {"choices": [{"message": {"content": self._content}}]}

        class _Client:
            async def post(self, url, json=None, headers=None, timeout=None):
                order.append((url, json["model"], json.get("thinking"), json.get("reasoning_effort")))
                if "18787" in url:
                    return _Resp(502)
                return _Resp(200, "一只狗")

            async def aclose(self):
                return None

        with patch.object(config, "_MODELS", [GROK, DEEPSEEK]), \
             patch.object(config, "VISION_COMMAND", "grok"), \
             patch.object(config, "VISION_FALLBACK_COMMANDS", ("deepseek",)), \
             patch("src.plugins.ai_chat.llm.borrow_http_client", return_value=(_Client(), True)):
            desc = await vision._call_vision(b"fake-bytes", "image/jpeg")
        self.assertEqual(desc, "一只狗")
        self.assertEqual(
            [item[1] for item in order],
            ["grok-4.7", "deepseek-flash"],
        )
        self.assertEqual(order[1][2], {"type": "disabled"})


if __name__ == "__main__":
    unittest.main()
