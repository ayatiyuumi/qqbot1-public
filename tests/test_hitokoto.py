# -*- coding: utf-8 -*-
"""一言：类型解析、卡片格式；不访问外网。"""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock

import httpx

import nonebot
from nonebot.adapters.onebot.v11 import Adapter

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.hitokoto import client, handlers


class HitokotoClientTests(unittest.IsolatedAsyncioTestCase):
    def test_parse_type(self) -> None:
        self.assertEqual(client.parse_type(""), {"mode": "any"})
        self.assertEqual(client.parse_type("  "), {"mode": "any"})
        self.assertEqual(client.parse_type("a"), {"mode": "type", "code": "a", "label": "动画"})
        self.assertEqual(client.parse_type("A"), {"mode": "type", "code": "a", "label": "动画"})
        self.assertEqual(client.parse_type("动画"), {"mode": "type", "code": "a", "label": "动画"})
        self.assertEqual(client.parse_type("动漫"), {"mode": "type", "code": "a", "label": "动画"})
        self.assertEqual(client.parse_type("诗词"), {"mode": "type", "code": "i", "label": "诗词"})
        self.assertEqual(client.parse_type("帮助"), {"mode": "usage"})
        self.assertEqual(client.parse_type("hello"), {"mode": "usage"})

    def test_parse_and_format(self) -> None:
        row = client.parse_payload({
            "hitokoto": "  鸣神の   雨も降らんか  ",
            "from": "言叶之庭",
            "from_who": None,
            "type": "a",
        })
        self.assertIsNotNone(row)
        self.assertEqual(row["text"], "鸣神の 雨も降らんか")
        card = client.format_card(row)
        self.assertTrue(card.startswith("【一言】"))
        self.assertIn("鸣神の 雨も降らんか", card)
        self.assertIn("—— 《言叶之庭》", card)
        named = client.format_card({"text": "你好", "from": "某书", "from_who": "某人"})
        self.assertIn("—— 某人《某书》", named)
        self.assertIsNone(client.parse_payload({"hitokoto": ""}))
        self.assertIsNone(client.parse_payload("oops"))
        self.assertIn("/一言", handlers.usage_text())

    async def test_fetch_sentence_ok(self) -> None:
        resp = httpx.Response(
            200,
            json={"hitokoto": "海内存知己", "from": "送杜少府之任蜀州", "from_who": "王勃", "type": "i"},
            request=httpx.Request("GET", "https://v1.hitokoto.cn/"),
        )
        fake = AsyncMock()
        fake.get = AsyncMock(return_value=resp)
        text = await client.fetch_sentence("i", http=fake)
        self.assertTrue(text.startswith("【一言】"))
        self.assertIn("海内存知己", text)
        self.assertIn("王勃《送杜少府之任蜀州》", text)
        fake.get.assert_awaited()

    async def test_fetch_sentence_timeout(self) -> None:
        fake = AsyncMock()
        fake.get = AsyncMock(side_effect=httpx.TimeoutException("slow"))
        text = await client.fetch_sentence(http=fake)
        self.assertIn("超时", text)

    async def test_fetch_sentence_http_error(self) -> None:
        resp = httpx.Response(
            503,
            text="down",
            request=httpx.Request("GET", "https://v1.hitokoto.cn/"),
        )
        fake = AsyncMock()
        fake.get = AsyncMock(return_value=resp)
        text = await client.fetch_sentence(http=fake)
        self.assertIn("暂时不可用", text)
