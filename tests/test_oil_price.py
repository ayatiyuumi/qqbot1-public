# -*- coding: utf-8 -*-
"""油价：地区解析、接口裁剪、卡片格式、主源失败回落；不访问外网。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

import httpx

import nonebot
from nonebot.adapters.onebot.v11 import Adapter

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.oil_price import client, config, handlers

BEIJING_60S = {
    "code": 200,
    "data": {
        "region": "北京",
        "trend": {
            "next_adjustment_date": "10月29日24时",
            "direction": "上调",
            "change_liter_desc": "0.31元/升-0.37元/升",
            "description": "下次调价时间: 10月29日24时，预计 (0.31元/升-0.37元/升)",
        },
        "items": [
            {"name": "92#汽油", "price": 8.61, "price_desc": "8.61 元/升"},
            {"name": "95#汽油", "price": 9.17, "price_desc": "9.17 元/升"},
            {"name": "98#汽油", "price": 10.67, "price_desc": "10.67 元/升"},
            {"name": "0#柴油", "price": 8.36, "price_desc": "8.36 元/升"},
        ],
    },
}

SHANGHAI_NXVAV = {
    "code": 200,
    "data": {
        "region": "上海",
        "items": [
            {"name": "92#汽油", "price": 8.57, "price_desc": "8.57 元/升"},
            {"name": "95#汽油", "price": 9.12},
            {"name": "98#汽油", "price": 11.12, "price_desc": "11.12 元/升"},
            {"name": "0#柴油", "price": 8.28, "price_desc": "8.28 元/升"},
        ],
    },
}

GUANGZHOU_60S = {
    "code": 200,
    "data": {
        "region": "广东广州",
        "items": [
            {"name": "92#汽油", "price": 8.63, "price_desc": "8.63 元/升"},
        ],
    },
}


class OilPriceClientTests(unittest.IsolatedAsyncioTestCase):
    def test_invalid_numeric_price_is_not_displayed(self):
        for price in (float("inf"), float("nan"), -1, 10**400):
            with self.subTest(price=str(price)[:15]):
                self.assertIsNone(client.parse_payload({"data": {
                    "region": "测试", "items": [{"name": "92#汽油", "price": price}],
                }}))

    def setUp(self) -> None:
        handlers.reset_for_tests()

    def test_resolve_region(self) -> None:
        self.assertEqual(client.resolve_region("  上海  "), "上海")
        self.assertEqual(client.resolve_region("bj"), "北京")
        self.assertEqual(client.resolve_region("粤"), "广东")
        self.assertEqual(client.resolve_region("广东省"), "广东")
        self.assertEqual(client.resolve_region("上海市"), "上海")
        self.assertEqual(client.resolve_region("内蒙古自治区"), "内蒙古")
        self.assertEqual(client.resolve_region("广州"), "广州")
        self.assertEqual(client.resolve_region("shaanxi"), "陕西")
        self.assertEqual(client.resolve_region(""), "")
        self.assertEqual(client.resolve_region("帮助"), "")
        self.assertEqual(client.resolve_region("https://example.com"), "")
        self.assertEqual(client.resolve_region("foo/bar"), "")
        self.assertEqual(client.clip_region("哈" * 80), "哈" * config.MAX_REGION_CHARS)
        self.assertTrue(client.region_matches("广州", "广东广州"))
        self.assertFalse(client.region_matches("上海", "北京"))
        self.assertIn("/油价 上海", handlers.usage_text())

    def test_parse_and_format(self) -> None:
        parsed = client.parse_payload(BEIJING_60S)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["region"], "北京")
        self.assertEqual(parsed["items"][0]["name"], "92#汽油")
        card = client.format_card(parsed)
        self.assertTrue(card.startswith("【油价 · 北京】"))
        self.assertIn("92#汽油  8.61 元/升", card)
        self.assertIn("0#柴油", card)
        self.assertIn("下次调价时间", card)
        nx = client.parse_payload(SHANGHAI_NXVAV)
        self.assertEqual(nx["items"][1]["price_desc"], "9.12 元/升")
        self.assertEqual(nx["trend"], "")
        self.assertIsNone(client.parse_payload({"code": 200, "data": {"region": "北京", "items": []}}))
        self.assertIsNone(client.parse_payload("oops"))
        unsupported = {"code": 400, "message": "暂不支持 火星 区域查询", "data": None}
        self.assertTrue(client._payload_error(unsupported))

    async def test_fetch_primary_ok(self) -> None:
        resp = httpx.Response(
            200,
            json=BEIJING_60S,
            request=httpx.Request("GET", client.PRIMARY_API),
        )
        fake = AsyncMock()
        fake.get = AsyncMock(return_value=resp)
        text = await client.fetch_card("北京", http=fake)
        self.assertTrue(text.startswith("【油价 · 北京】"))
        self.assertIn("8.61", text)
        fake.get.assert_awaited()

    async def test_fetch_city_matches_longer_region(self) -> None:
        resp = httpx.Response(
            200,
            json=GUANGZHOU_60S,
            request=httpx.Request("GET", client.PRIMARY_API),
        )
        fake = AsyncMock()
        fake.get = AsyncMock(return_value=resp)
        text = await client.fetch_card("广州", http=fake)
        self.assertTrue(text.startswith("【油价 · 广东广州】"))

    async def test_fetch_fallback_on_busy(self) -> None:
        busy = httpx.Response(
            429,
            text="Sorry",
            request=httpx.Request("GET", client.PRIMARY_API),
        )
        ok = httpx.Response(
            200,
            json=SHANGHAI_NXVAV,
            request=httpx.Request("GET", client.FALLBACK_API),
        )
        fake = AsyncMock()
        fake.get = AsyncMock(side_effect=[busy, ok])
        text = await client.fetch_card("上海", http=fake)
        self.assertTrue(text.startswith("【油价 · 上海】"))
        self.assertIn("8.57", text)
        self.assertEqual(fake.get.await_count, 2)

    async def test_fetch_mismatch_and_timeout(self) -> None:
        wrong = httpx.Response(
            200,
            json=BEIJING_60S,
            request=httpx.Request("GET", client.PRIMARY_API),
        )
        missing = httpx.Response(
            200,
            json={"code": 400, "message": "暂不支持 上海 区域查询", "data": None},
            request=httpx.Request("GET", client.FALLBACK_API),
        )
        fake = AsyncMock()
        fake.get = AsyncMock(side_effect=[wrong, missing])
        text = await client.fetch_card("上海", http=fake)
        self.assertIn("没找到", text)

        fake.get = AsyncMock(side_effect=httpx.TimeoutException("slow"))
        self.assertIn("超时", await client.fetch_card("北京", http=fake))

    async def test_cache_hits_primary(self) -> None:
        resp = httpx.Response(
            200,
            json=BEIJING_60S,
            request=httpx.Request("GET", client.PRIMARY_API),
        )
        fake = AsyncMock()
        fake.get = AsyncMock(return_value=resp)
        first = await client.fetch_card("北京", http=fake)
        second = await client.fetch_card("北京", http=fake)
        self.assertEqual(first, second)
        self.assertEqual(fake.get.await_count, 1)


class OilPriceLastRegionTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="oil-last-")
        self.addCleanup(temporary.cleanup)
        self._old = config.DATA_FILE
        config.reset_for_tests(Path(temporary.name) / "last.json")
        handlers.reset_for_tests()

    def tearDown(self) -> None:
        config.reset_for_tests(self._old)

    def test_remember_last_region(self) -> None:
        self.assertEqual(config.get_last_region("group:1"), "")
        config.set_last_region("group:1", "上海")
        self.assertEqual(config.get_last_region("group:1"), "上海")
        self.assertEqual(config.get_last_region("user:2"), "")
