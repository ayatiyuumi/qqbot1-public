# -*- coding: utf-8 -*-
"""历史上的今天：月日解析、维基条目裁剪；不访问外网。"""

from __future__ import annotations

from datetime import date, datetime, timezone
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

from src.plugins.today_history import client, handlers


class TodayHistoryClientTests(unittest.IsolatedAsyncioTestCase):
    def test_parse_month_day(self) -> None:
        self.assertEqual(client.parse_month_day("", today=date(2026, 10, 31)), (10, 31))
        self.assertEqual(client.parse_month_day("10-30"), (10, 30))
        self.assertEqual(client.parse_month_day("10.30"), (10, 30))
        self.assertEqual(client.parse_month_day("10/30"), (10, 30))
        self.assertEqual(client.parse_month_day("10月30日"), (10, 30))
        self.assertEqual(client.parse_month_day("2-29"), (2, 29))
        self.assertIsNone(client.parse_month_day("2-30"))
        self.assertIsNone(client.parse_month_day("13-1"))
        self.assertIsNone(client.parse_month_day("hello"))
        self.assertIsNone(client.parse_month_day("10-30 extra"))

    def test_beijing_today(self) -> None:
        stamp = datetime(2026, 10, 30, 21, 0, 0, tzinfo=client.BEIJING)
        self.assertEqual(client.beijing_today(stamp), date(2026, 10, 30))
        utc = datetime(2026, 10, 30, 16, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(client.beijing_today(utc), date(2026, 10, 31))

    def test_parse_and_format(self) -> None:
        rows = client.parse_events({
            "events": [
                {"year": 1961, "text": "  苏联   发射   "},
                {"year": 2024, "text": "A" * 100},
                {"year": "nope", "text": "x"},
                {"text": "no year"},
                "skip",
            ],
        })
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["year"], 2024)
        self.assertEqual(len(rows[0]["text"]), client.MAX_TEXT)
        self.assertEqual(rows[1]["text"], "苏联 发射")
        card = client.format_card(10, 31, rows)
        self.assertTrue(card.startswith("【历史上的今天 · 10月31日】"))
        self.assertIn("2024年", card)
        empty = client.format_card(2, 29, [])
        self.assertIn("暂时没查到", empty)
        self.assertEqual(client.parse_events({"events": []}), [])
        self.assertEqual(client.parse_events("oops"), [])

    def test_usage(self) -> None:
        self.assertIn("/历史上的今天", handlers.usage_text())

    async def test_fetch_history_ok(self) -> None:
        resp = httpx.Response(
            200,
            json={"events": [{"year": 1911, "text": "武昌起义"}]},
            request=httpx.Request("GET", "https://zh.wikipedia.org/"),
        )
        fake = AsyncMock()
        fake.get = AsyncMock(return_value=resp)
        text = await client.fetch_history(10, 10, http=fake)
        self.assertTrue(text.startswith("【历史上的今天 · 10月10日】"))
        self.assertIn("1911年  武昌起义", text)
        fake.get.assert_awaited()

    async def test_fetch_history_timeout(self) -> None:
        fake = AsyncMock()
        fake.get = AsyncMock(side_effect=httpx.TimeoutException("slow"))
        text = await client.fetch_history(10, 31, http=fake)
        self.assertIn("超时", text)

    async def test_fetch_history_http_error(self) -> None:
        resp = httpx.Response(
            503,
            text="down",
            request=httpx.Request("GET", "https://zh.wikipedia.org/"),
        )
        fake = AsyncMock()
        fake.get = AsyncMock(return_value=resp)
        text = await client.fetch_history(1, 1, http=fake)
        self.assertIn("暂时不可用", text)
