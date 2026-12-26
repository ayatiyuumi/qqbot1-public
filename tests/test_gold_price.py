# -*- coding: utf-8 -*-
"""金价：板块解析、接口裁剪、卡片格式、主源失败回落；不访问外网。"""

from __future__ import annotations

import json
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

from src.plugins.gold_price import client, handlers

SAMPLE_60S = {
    "code": 200,
    "data": {
        "date": "2026-10-30",
        "metals": [
            {"name": "今日金价", "sell_price": "856.11", "today_price": "859.11",
             "high_price": "865.04", "low_price": "858.63", "unit": "元/克"},
            {"name": "黄金价格", "sell_price": "856.11", "today_price": "859.11",
             "high_price": "865.04", "low_price": "858.63", "unit": "元/克"},
            {"name": "黄金_9999", "sell_price": "857.51", "today_price": "857.7",
             "high_price": "867", "low_price": "856", "unit": "元/克"},
            {"name": "黄金_T+D", "sell_price": "857.01", "today_price": "857.11",
             "high_price": "866", "low_price": "856.57", "unit": "元/克"},
            {"name": "伦敦金(现货黄金)", "sell_price": "3998.25", "today_price": "3998.6",
             "high_price": "4026.24", "low_price": "3996.34", "unit": "美元/盎司"},
            {"name": "白银价格", "sell_price": "11.517", "today_price": "11.617",
             "high_price": "11.813", "low_price": "11.57", "unit": "元/克"},
            {"name": "铂金价格", "sell_price": "313.1", "today_price": "314.6",
             "high_price": "321.6", "low_price": "314.3", "unit": "元/克"},
            {"name": "钯金价格", "sell_price": "210.9", "unit": "元/克"},
        ],
        "stores": [
            {"brand": "周大福", "product": "黄金", "price": "1217", "unit": "元/克"},
            {"brand": "老凤祥", "product": "黄金", "price": "1213", "unit": "元/克"},
        ],
        "banks": [
            {"bank": "工商银行", "product": "如意金条", "price": "884.76", "unit": "元/克"},
            {"bank": "中国银行", "product": "投资金条", "price": "883.80", "unit": "元/克"},
        ],
        "recycle": [
            {"type": "黄金回收", "price": "848", "unit": "元/克", "purity": "99.9%-99.999%"},
            {"type": "18k金回收", "price": "613", "unit": "元/克", "purity": "75.0%"},
        ],
    },
}


def _panjia_js() -> str:
    values = [0] * 70
    values[1:5] = [856.11, 859.11, 865.04, 858.63]
    values[5:9] = [11.517, 11.617, 11.813, 11.57]
    values[9:13] = [313.1, 314.6, 321.6, 314.3]
    values[25:29] = [3998.25, 3998.6, 4026.24, 3996.34]
    values[53:57] = [857.51, 857.7, 867, 856]
    values[57:61] = [857.01, 857.11, 866, 856.57]
    return "const panjia2 = " + json.dumps(values) + ";"


class GoldPriceTests(unittest.IsolatedAsyncioTestCase):
    def test_invalid_prices_do_not_produce_a_card(self):
        for value in (True, "nan", float("inf"), -2, "unknown", {"broken": 1}):
            with self.subTest(value=value):
                self.assertIsNone(client.parse_payload({"stores": [{"brand": "样例", "price": value}]}))

    def setUp(self) -> None:
        handlers.reset_for_tests()

    def test_parse_request(self) -> None:
        self.assertEqual(client.parse_request(""), {"mode": "metals"})
        self.assertEqual(client.parse_request("行情"), {"mode": "metals"})
        self.assertEqual(client.parse_request("金店"), {"mode": "stores"})
        self.assertEqual(client.parse_request("银行"), {"mode": "banks"})
        self.assertEqual(client.parse_request("回收"), {"mode": "recycle"})
        self.assertEqual(client.parse_request("周大福"), {"mode": "stores"})
        self.assertEqual(client.parse_request("帮助"), {"mode": "usage"})
        self.assertEqual(client.parse_request("火星"), {"mode": "usage"})
        self.assertIn("/金价", handlers.usage_text())

    def test_parse_payload_and_format(self) -> None:
        parsed = client.parse_payload(SAMPLE_60S)
        self.assertIsNotNone(parsed)
        names = [row["name"] for row in parsed["metals"]]
        self.assertEqual(names, ["今日金价", "黄金9999", "黄金T+D", "伦敦金", "白银", "铂金"])
        card = client.format_card("metals", parsed)
        self.assertTrue(card.startswith("【金价 · 行情 · 2026-10-30】"))
        self.assertIn("今日金价  856.11 元/克", card)
        self.assertIn("黄金9999", card)
        self.assertNotIn("钯金", card)
        store = client.format_card("stores", parsed)
        self.assertTrue(store.startswith("【金价 · 金店】"))
        self.assertIn("周大福  1217 元/克", store)
        bank = client.format_card("banks", parsed)
        self.assertIn("工商银行 如意金条  884.76 元/克", bank)
        recycle = client.format_card("recycle", parsed)
        self.assertIn("黄金回收  848 元/克（99.9%-99.999%）", recycle)
        self.assertIsNone(client.parse_payload({"code": 200, "data": {}}))

    def test_parse_panjia(self) -> None:
        rows = client.parse_panjia(_panjia_js())
        self.assertIsNotNone(rows)
        self.assertEqual(rows[0]["name"], "今日金价")
        self.assertEqual(rows[0]["sell"], "856.11")
        self.assertEqual(rows[1]["name"], "黄金9999")
        csv = 'var panjia2 = "x,856.11,859.11,865.04,858.63,11.5,11.6,11.8,11.5,313,314,321,314,' + (
            "0," * 12
        ) + '3998,3999,4026,3996,' + ("0," * 24) + '857.51,857.7,867,856,857.01,857.11,866,856.57"'
        csv_rows = client.parse_panjia(csv)
        self.assertIsNotNone(csv_rows)
        self.assertEqual(csv_rows[0]["sell"], "856.11")
        self.assertIsNone(client.parse_panjia("nope"))

    async def test_fetch_primary_ok(self) -> None:
        resp = httpx.Response(
            200,
            json=SAMPLE_60S,
            request=httpx.Request("GET", client.PRIMARY_API),
        )
        fake = AsyncMock()
        fake.get = AsyncMock(return_value=resp)
        text = await client.fetch_card("metals", http=fake)
        self.assertTrue(text.startswith("【金价 · 行情"))
        self.assertIn("856.11", text)
        store = await client.fetch_card("stores", http=fake)
        self.assertIn("周大福", store)
        self.assertEqual(fake.get.await_count, 1)

    async def test_fetch_fallback_on_busy(self) -> None:
        busy = httpx.Response(
            429,
            text="Sorry",
            request=httpx.Request("GET", client.PRIMARY_API),
        )
        js = httpx.Response(
            200,
            text=_panjia_js(),
            request=httpx.Request("GET", client.FALLBACK_JS),
        )
        fake = AsyncMock()
        fake.get = AsyncMock(side_effect=[busy, js])
        text = await client.fetch_card("metals", http=fake)
        self.assertTrue(text.startswith("【金价 · 行情】"))
        self.assertIn("856.11", text)
        self.assertEqual(fake.get.await_count, 2)

    async def test_fetch_stores_busy_no_fallback(self) -> None:
        busy = httpx.Response(
            429,
            text="Sorry",
            request=httpx.Request("GET", client.PRIMARY_API),
        )
        fake = AsyncMock()
        fake.get = AsyncMock(return_value=busy)
        text = await client.fetch_card("stores", http=fake)
        self.assertIn("金店暂时不可用", text)
        fake.get.assert_awaited_once()

    async def test_fetch_timeout(self) -> None:
        fake = AsyncMock()
        fake.get = AsyncMock(side_effect=httpx.TimeoutException("slow"))
        text = await client.fetch_card("metals", http=fake)
        self.assertIn("超时", text)
