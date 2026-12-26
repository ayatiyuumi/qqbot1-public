# -*- coding: utf-8 -*-
"""热搜：来源解析、榜单裁剪、卡片格式；不访问外网。"""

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

from src.plugins.hot_search import client, handlers


class HotSearchTests(unittest.IsolatedAsyncioTestCase):
    def test_invalid_counts_do_not_break_the_whole_list(self):
        for count in ("NaN", float("inf"), "1e500"):
            with self.subTest(count=count):
                self.assertEqual(client._as_int(count), 0)

    def setUp(self) -> None:
        handlers.reset_for_tests()

    def test_parse_source(self) -> None:
        self.assertEqual(client.parse_source(""), {"mode": "list", "source": "weibo"})
        self.assertEqual(client.parse_source("微博"), {"mode": "list", "source": "weibo"})
        self.assertEqual(client.parse_source("weibo"), {"mode": "list", "source": "weibo"})
        self.assertEqual(client.parse_source("百度"), {"mode": "list", "source": "baidu"})
        self.assertEqual(client.parse_source("BAIDU"), {"mode": "list", "source": "baidu"})
        self.assertEqual(client.parse_source("帮助"), {"mode": "usage"})
        self.assertEqual(client.parse_source("知乎"), {"mode": "usage"})
        self.assertIn("/热搜", handlers.usage_text())

    def test_parse_weibo_and_format(self) -> None:
        rows = client.parse_weibo({
            "ok": 1,
            "data": {
                "realtime": [
                    {"word": "  置顶广告  ", "num": 9, "is_ad": 1, "label_name": "热"},
                    {"word": "  话题甲  ", "num": 1_621_932, "label_name": "沸"},
                    {"word": "话题乙", "num": 98_000, "icon_desc": "热"},
                    {"word": "", "num": 1},
                    "skip",
                    {"word": "话题丙", "num": 12},
                ],
            },
        })
        self.assertIsNotNone(rows)
        self.assertEqual(rows[0]["title"], "话题甲")
        self.assertEqual(rows[0]["label"], "沸")
        self.assertEqual(rows[0]["heat"], 1_621_932)
        self.assertEqual(rows[1]["label"], "热")
        card = client.format_card("weibo", rows)
        self.assertTrue(card.startswith("【热搜 · 微博】"))
        self.assertIn("1. 话题甲 沸 162万", card)
        self.assertIn("2. 话题乙 热 9.8万", card)
        self.assertIsNone(client.parse_weibo({"data": {"realtime": []}}))
        self.assertIsNone(client.parse_weibo("oops"))

    def test_parse_baidu_nested_and_pc(self) -> None:
        pc = client.parse_baidu({
            "success": True,
            "data": {
                "cards": [{
                    "content": [
                        {"word": "置顶新闻", "isTop": True, "hotScore": "999"},
                        {"word": "养老金", "hotScore": "7808196", "newHotName": "新"},
                        {"query": "快剪", "hotScore": "7714672", "hotTag": "0"},
                        {"word": "养老金", "hotScore": "1"},
                    ],
                }],
            },
        })
        self.assertEqual([row["title"] for row in pc], ["养老金", "快剪"])
        self.assertEqual(pc[0]["label"], "新")
        self.assertEqual(pc[0]["heat"], 7_808_196)
        nested = client.parse_baidu({
            "data": {"cards": [{"content": [{"content": [
                {"word": "嵌套甲", "hotScore": "10000"},
                {"word": "嵌套乙"},
            ]}]}]},
        })
        self.assertEqual([row["title"] for row in nested], ["嵌套甲", "嵌套乙"])
        self.assertIsNone(client.parse_baidu({"data": {"cards": []}}))

    def test_format_heat_and_title_clip(self) -> None:
        self.assertEqual(client.format_heat(12), "12")
        self.assertEqual(client.format_heat(12_000), "1.2万")
        self.assertEqual(client.format_heat(98_000), "9.8万")
        self.assertEqual(client.format_heat(162_1932), "162万")
        self.assertEqual(client.format_heat(1_2000_0000), "1.2亿")
        self.assertEqual(client.format_heat(0), "")
        long_title = "哈" * 40
        row = client._row({"word": long_title, "num": 1})
        self.assertEqual(len(row["title"]), client.MAX_TITLE)
        self.assertTrue(row["title"].endswith("…"))

    async def test_fetch_weibo_ok_and_cache(self) -> None:
        payload = {
            "ok": 1,
            "data": {"realtime": [{"word": "话题甲", "num": 10000, "label_name": "热"}]},
        }
        resp = httpx.Response(
            200,
            json=payload,
            request=httpx.Request("GET", "https://weibo.com/ajax/side/hotSearch"),
        )
        fake = AsyncMock()
        fake.get = AsyncMock(return_value=resp)
        text = await client.fetch_card("weibo", http=fake, now=1000.0)
        self.assertTrue(text.startswith("【热搜 · 微博】"))
        self.assertIn("1. 话题甲 热 1万", text)
        fake.get.assert_awaited()
        cached = await client.fetch_card("weibo", http=fake, now=1100.0)
        self.assertEqual(cached, text)
        self.assertEqual(fake.get.await_count, 1)

    async def test_fetch_timeout(self) -> None:
        fake = AsyncMock()
        fake.get = AsyncMock(side_effect=httpx.TimeoutException("slow"))
        text = await client.fetch_card("baidu", http=fake)
        self.assertIn("超时", text)
