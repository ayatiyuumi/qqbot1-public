# -*- coding: utf-8 -*-
"""翻译：参数解析、接口裁剪、卡片格式；不访问外网。"""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, patch

import httpx

import nonebot
from nonebot.adapters.onebot.v11 import Adapter

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.translate import client, handlers


class TranslateTests(unittest.IsolatedAsyncioTestCase):
    def test_no_serialized_object_in_translation(self):
        for value in ({"message": "错误"}, ["bad"], 1234):
            self.assertIsNone(client.parse_payload([[value, "en"]]))
        self.assertEqual(client.parse_payload([["Hello ", "zh"], ["world!", "zh"]])["text"], "Hello world!")

    def test_language_variants_and_help_with_body(self):
        self.assertEqual(client.parse_request("-- it is fine")["text"], "it is fine")
        self.assertEqual(client.parse_request("日语 -- it is fine")["target"], "ja")
        self.assertEqual(client.parse_request("日语 -- it is fine")["text"], "it is fine")
        self.assertEqual(client.parse_request("help me please")["text"], "help me please")
        self.assertEqual(client.parse_request("帮助 同学")["text"], "帮助 同学")
        self.assertEqual(client.parse_request("？", quoted="Hello"), {"mode": "usage"})
        self.assertEqual(client.parse_request("繁体中文 hello")["target"], "zh-TW")
        self.assertEqual(client.parse_request("zh-TW zh-cn 這是測試")["source"], "zh-TW")
        self.assertEqual(client.resolve_lang("ZH-tw"), "zh-TW")
        self.assertIn("繁体", client.language_label("zh-TW"))
        self.assertIn("…", client.parse_payload(["A" * (client.MAX_TEXT + 2)])["text"])

    def test_parse_request(self) -> None:
        self.assertEqual(client.parse_request(""), {"mode": "usage"})
        self.assertEqual(client.parse_request("帮助"), {"mode": "usage"})
        self.assertEqual(
            client.parse_request("Hello world"),
            {"mode": "translate", "source": "auto", "target": "zh-CN", "text": "Hello world"},
        )
        self.assertEqual(
            client.parse_request("你好世界"),
            {"mode": "translate", "source": "auto", "target": "en", "text": "你好世界"},
        )
        self.assertEqual(
            client.parse_request("日语 Hello"),
            {"mode": "translate", "source": "auto", "target": "ja", "text": "Hello"},
        )
        self.assertEqual(
            client.parse_request("英语 日语 Hello"),
            {"mode": "translate", "source": "en", "target": "ja", "text": "Hello"},
        )
        self.assertEqual(
            client.parse_request("日语", quoted="Hello"),
            {"mode": "translate", "source": "auto", "target": "ja", "text": "Hello"},
        )
        self.assertEqual(
            client.parse_request("", quoted="Hello world"),
            {"mode": "translate", "source": "auto", "target": "zh-CN", "text": "Hello world"},
        )
        self.assertEqual(client.parse_request("英语 英语 Hello"), {"mode": "usage"})
        self.assertEqual(client.resolve_lang("JA"), "ja")
        self.assertIsNone(client.resolve_lang("hello"))
        self.assertEqual(client.guess_target("こんにちは"), "zh-CN")
        self.assertEqual(client.guess_target("안녕하세요"), "zh-CN")
        self.assertIn("/翻译", handlers.usage_text())

    def test_parse_payload_and_format(self) -> None:
        auto = client.parse_payload([["你好世界", "en"]])
        self.assertEqual(auto, {"text": "你好世界", "source": "en"})
        specified = client.parse_payload(["Hello World"])
        self.assertEqual(specified, {"text": "Hello World", "source": ""})
        segments = client.parse_payload([["你好", "ja"], ["世界", "ja"]])
        self.assertEqual(segments["text"], "你好世界")
        self.assertEqual(segments["source"], "ja")
        card = client.format_card("你好世界", source="en", target="zh-CN")
        self.assertTrue(card.startswith("【翻译 · 英语→中文】"))
        self.assertIn("你好世界", card)
        self.assertTrue(client.format_card("Hi", target="en").startswith("【翻译 · 英语】"))
        self.assertIsNone(client.parse_payload([]))
        self.assertIsNone(client.parse_payload("   "))
        long_text = "哈" * 600
        clipped = client.clip_text(long_text)
        self.assertEqual(len(clipped), client.MAX_TEXT)
        self.assertTrue(clipped.endswith("…"))

    async def test_fetch_ok(self) -> None:
        resp = httpx.Response(
            200,
            json=[["你好世界", "en"]],
            request=httpx.Request("GET", "https://clients5.google.com/translate_a/t"),
        )
        fake = AsyncMock()
        fake.get = AsyncMock(return_value=resp)
        text = await client.fetch_card(
            {"mode": "translate", "source": "auto", "target": "zh-CN", "text": "Hello world"},
            http=fake,
        )
        self.assertTrue(text.startswith("【翻译 · 英语→中文】"))
        self.assertIn("你好世界", text)
        fake.get.assert_awaited()

    async def test_fetch_timeout_and_busy(self) -> None:
        fake = AsyncMock()
        fake.get = AsyncMock(side_effect=httpx.TimeoutException("slow"))
        text = await client.fetch_card(
            {"mode": "translate", "source": "auto", "target": "zh-CN", "text": "Hi"},
            http=fake,
        )
        self.assertIn("超时", text)
        busy = httpx.Response(
            429,
            text="Sorry",
            request=httpx.Request("GET", "https://clients5.google.com/translate_a/t"),
        )
        fake.get = AsyncMock(return_value=busy)
        self.assertIn("忙", await client.fetch_card(
            {"mode": "translate", "source": "auto", "target": "zh-CN", "text": "Hi"},
            http=fake,
        ))

    async def test_http_and_invalid_payload_failures_are_recorded(self) -> None:
        request = httpx.Request("GET", client.API)
        responses = (
            httpx.Response(503, text="unavailable", request=request),
            httpx.Response(200, text="not json", request=request),
            httpx.Response(200, json=[], request=request),
        )
        for response in responses:
            with self.subTest(status=response.status_code, body=response.text), \
                 patch.object(client.health, "record") as record:
                result = await client.fetch_card(client.parse_request("Hello"),
                                                 http=AsyncMock(get=AsyncMock(return_value=response)))
            self.assertFalse(result.startswith("【翻译"))
            record.assert_called_once()
            self.assertFalse(record.call_args.kwargs["ok"])
            self.assertIsInstance(record.call_args.kwargs["error"], Exception)
            self.assertGreaterEqual(record.call_args.kwargs["elapsed"], 0)
