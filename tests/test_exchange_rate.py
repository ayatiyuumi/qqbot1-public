# -*- coding: utf-8 -*-
"""汇率：参数解析、卡片格式；不访问外网。"""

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

from src.plugins.exchange_rate import client, handlers


class ExchangeRateTests(unittest.IsolatedAsyncioTestCase):
    def test_parse_request(self) -> None:
        self.assertEqual(client.parse_request(""), {"mode": "overview"})
        self.assertEqual(client.parse_request("帮助"), {"mode": "usage"})
        self.assertEqual(
            client.parse_request("美元"),
            {"mode": "convert", "amount": 1.0, "src": "USD", "dst": "CNY"},
        )
        self.assertEqual(
            client.parse_request("100 美元"),
            {"mode": "convert", "amount": 100.0, "src": "USD", "dst": "CNY"},
        )
        self.assertEqual(
            client.parse_request("100USD"),
            {"mode": "convert", "amount": 100.0, "src": "USD", "dst": "CNY"},
        )
        self.assertEqual(
            client.parse_request("美元 日元"),
            {"mode": "convert", "amount": 1.0, "src": "USD", "dst": "JPY"},
        )
        self.assertEqual(
            client.parse_request("100"),
            {"mode": "convert", "amount": 100.0, "src": "CNY", "dst": "USD"},
        )
        self.assertEqual(client.parse_request("hello"), {"mode": "usage"})
        self.assertEqual(client.resolve_code("rmb"), "CNY")
        self.assertIsNone(client.resolve_code("BTC"))

    def test_parse_and_format(self) -> None:
        parsed = client.parse_rates({
            "amount": 100,
            "base": "USD",
            "date": "2026-10-29",
            "rates": {"CNY": 712.35, "nope": "x"},
        })
        self.assertEqual(parsed["base"], "USD")
        self.assertEqual(parsed["rates"]["CNY"], 712.35)
        card = client.format_convert(100, "USD", "CNY", 712.35, "2026-10-29")
        self.assertTrue(card.startswith("【汇率】"))
        self.assertIn("100 USD = 712.35 CNY", card)
        self.assertIn("日期 2026-10-29", card)
        overview = client.format_overview([("USD", 7.1235), ("JPY", 0.047)], "2026-10-29")
        self.assertTrue(overview.startswith("【汇率 · 对人民币】"))
        self.assertIn("1 USD = 7.1235 CNY", overview)
        self.assertEqual(client.format_number(0.0471234), "0.047123")
        self.assertIsNone(client.parse_rates({"base": "USD", "rates": {}}))
        self.assertIn("/汇率", handlers.usage_text())

    async def test_fetch_convert_ok(self) -> None:
        resp = httpx.Response(
            200,
            json={"amount": 100.0, "base": "USD", "date": "2026-10-29", "rates": {"CNY": 712.35}},
            request=httpx.Request("GET", "https://api.frankfurter.app/latest"),
        )
        fake = AsyncMock()
        fake.get = AsyncMock(return_value=resp)
        text = await client.fetch_card(
            {"mode": "convert", "amount": 100.0, "src": "USD", "dst": "CNY"},
            http=fake,
        )
        self.assertTrue(text.startswith("【汇率】"))
        self.assertIn("100 USD = 712.35 CNY", text)
        fake.get.assert_awaited()

    async def test_fetch_overview_inverts_cny_base(self) -> None:
        resp = httpx.Response(
            200,
            json={"amount": 1.0, "base": "CNY", "date": "2026-10-29", "rates": {"USD": 0.14, "EUR": 0.12}},
            request=httpx.Request("GET", "https://api.frankfurter.app/latest"),
        )
        fake = AsyncMock()
        fake.get = AsyncMock(return_value=resp)
        text = await client.fetch_card({"mode": "overview"}, http=fake)
        self.assertTrue(text.startswith("【汇率 · 对人民币】"))
        self.assertIn("1 USD = ", text)
        self.assertIn("CNY", text)

    def test_bad_rates_are_not_displayed_as_real_conversions(self):
        for amount in (0, -1, True, "nan", "inf", "bad", 10**400):
            with self.subTest(amount=str(amount)[:16]):
                self.assertIsNone(client.parse_rates({"amount": amount, "base": "USD", "rates": {"CNY": 1}}))
                self.assertIsNone(client.parse_rates({"base": "USD", "rates": {"CNY": amount}}))

    async def test_response_must_match_source_and_amount(self):
        for base, amount in (("EUR", 100), ("USD", 1)):
            http = AsyncMock()
            http.get.return_value = httpx.Response(
                200, json={"base": base, "amount": amount, "rates": {"CNY": 7}},
            )
            result = await client.fetch_card(client.parse_request("100USD"), http=http)
            self.assertFalse(result.startswith("【汇率"))

    async def test_request_preserves_all_accepted_decimal_places(self):
        http = AsyncMock()
        http.get.return_value = httpx.Response(200, json={
            "base": "USD", "amount": 100.0012, "rates": {"CNY": 700.0084},
        })
        result = await client.fetch_card(client.parse_request("100.0012USD"), http=http)
        self.assertEqual(http.get.await_args.kwargs["params"]["amount"], "100.0012")
        self.assertIn("100.0012 USD", result)

    async def test_fetch_timeout(self) -> None:
        fake = AsyncMock()
        fake.get = AsyncMock(side_effect=httpx.TimeoutException("slow"))
        text = await client.fetch_card(
            {"mode": "convert", "amount": 1.0, "src": "USD", "dst": "CNY"},
            http=fake,
        )
        self.assertIn("超时", text)

    async def test_same_currency(self) -> None:
        text = await client.fetch_card(
            {"mode": "convert", "amount": 10.0, "src": "USD", "dst": "USD"},
        )
        self.assertIn("10 USD = 10 USD", text)
