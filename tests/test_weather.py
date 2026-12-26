# -*- coding: utf-8 -*-
"""天气：城市裁剪、wttr 解析、上次城市；不访问外网。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

import nonebot
from nonebot.adapters.onebot.v11 import Adapter

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.weather import client, config, handlers


class WeatherClientTests(unittest.IsolatedAsyncioTestCase):
    def test_empty_response_columns_are_not_weather(self):
        self.assertIsNone(client.parse_wttr_line("上海|||||||"))

    def test_clip_city(self) -> None:
        self.assertEqual(client.clip_city("  上海  "), "上海")
        self.assertEqual(client.clip_city(""), "")
        self.assertEqual(client.clip_city("https://wttr.in/Shanghai"), "")
        self.assertEqual(client.clip_city("foo/bar"), "")
        self.assertEqual(len(client.clip_city("哈" * 80)), config.MAX_CITY_CHARS)

    def test_parse_and_format(self) -> None:
        parsed = client.parse_wttr_line(
            "Shanghai, China|⛅|多云|+18°C|+17°C|60%|↗12km/h|0.0mm"
        )
        self.assertIsNotNone(parsed)
        card = client.format_card(parsed)
        self.assertTrue(card.startswith("【天气 · Shanghai, China】"))
        self.assertIn("多云", card)
        self.assertIn("+18°C", card)
        self.assertIn("体感 +17°C", card)
        self.assertIsNone(client.parse_wttr_line("Unknown location; please try ~Shanghai"))
        self.assertIsNone(client.parse_wttr_line("<html>nope</html>"))
        self.assertIsNone(client.parse_wttr_line("too|few"))

    async def test_fetch_weather_ok(self) -> None:
        resp = httpx.Response(
            200,
            text="Shanghai, China|⛅|多云|+18°C|+17°C|60%|↗12km/h|0.0mm",
            request=httpx.Request("GET", "https://wttr.in/Shanghai"),
        )
        fake = AsyncMock()
        fake.get = AsyncMock(return_value=resp)
        text = await client.fetch_weather("上海", http=fake)
        self.assertTrue(text.startswith("【天气 · Shanghai, China】"))
        fake.get.assert_awaited()

    async def test_fetch_weather_not_found(self) -> None:
        resp = httpx.Response(
            404,
            text="Unknown location",
            request=httpx.Request("GET", "https://wttr.in/zzz"),
        )
        fake = AsyncMock()
        fake.get = AsyncMock(return_value=resp)
        text = await client.fetch_weather("zzz", http=fake)
        self.assertIn("没找到", text)

    async def test_fetch_weather_timeout(self) -> None:
        fake = AsyncMock()
        fake.get = AsyncMock(side_effect=httpx.TimeoutException("slow"))
        text = await client.fetch_weather("上海", http=fake)
        self.assertIn("超时", text)


class WeatherLastCityTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="weather-last-")
        self.addCleanup(temporary.cleanup)
        self._old = config.DATA_FILE
        config.reset_for_tests(Path(temporary.name) / "last.json")

    def tearDown(self) -> None:
        config.reset_for_tests(self._old)

    def test_remember_last_city(self) -> None:
        self.assertEqual(config.get_last_city("group:1"), "")
        config.set_last_city("group:1", "上海")
        self.assertEqual(config.get_last_city("group:1"), "上海")
        self.assertEqual(config.get_last_city("user:2"), "")

    def test_usage_mentions_last_city(self) -> None:
        self.assertIn("/天气 上海", handlers.usage_text())
