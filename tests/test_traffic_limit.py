# -*- coding: utf-8 -*-
"""北京尾号限行：通告轮换、周末/法定假、尾号解析；不联网。"""

from __future__ import annotations

import unittest
from datetime import date

import nonebot
from nonebot.adapters.onebot.v11 import Adapter

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.traffic_limit import handlers, rules


class TrafficLimitTests(unittest.TestCase):
    def test_parse_request(self) -> None:
        self.assertEqual(rules.parse_request(""), {"mode": "today"})
        self.assertEqual(rules.parse_request("今天"), {"mode": "today"})
        self.assertEqual(rules.parse_request("明天"), {"mode": "tomorrow"})
        self.assertEqual(rules.parse_request("本周"), {"mode": "week"})
        self.assertEqual(rules.parse_request("3"), {"mode": "tail", "tail": "3"})
        self.assertEqual(rules.parse_request("京A12345"), {"mode": "tail", "tail": "5"})
        self.assertEqual(rules.parse_request("京N8888A"), {"mode": "tail", "tail": "0"})
        self.assertEqual(rules.parse_request("帮助"), {"mode": "usage"})
        self.assertEqual(rules.parse_request("上海"), {"mode": "usage"})
        self.assertIn("/限行", handlers.usage_text())

    def test_tail_converts_full_width_but_not_arbitrary_latin_words(self) -> None:
        self.assertEqual(rules.parse_tail("京A１２３４９"), "9")
        self.assertEqual(rules.parse_tail("京N1234Ｂ"), "0")
        for raw in ("²", "hello", "上海abc", "京A1234ß", "help me", "明天3"):
            with self.subTest(text=raw):
                self.assertEqual(rules.parse_request(raw)["mode"], "usage")
        text = rules.format_card(rules.parse_request("４"), today=date(2026, 10, 30))
        self.assertIn("今天限行", text)

    def test_friday_oct_30(self) -> None:
        day = date(2026, 10, 30)
        info = rules.restriction(day)
        self.assertEqual(info["status"], "limited")
        self.assertEqual(info["pair"], ("4", "9"))
        card = rules.format_today(day)
        self.assertTrue(card.startswith("【限行 · 北京 · 10月30日周五】"))
        self.assertIn("4 和 9", card)

    def test_weekend_and_holiday(self) -> None:
        sat = rules.restriction(date(2026, 10, 31))
        self.assertEqual(sat["status"], "free")
        self.assertEqual(sat["reason"], "weekend")
        national = rules.restriction(date(2026, 10, 1))
        self.assertEqual(national["status"], "free")
        self.assertEqual(national["holiday"], "国庆节")
        makeup = rules.restriction(date(2026, 10, 10))
        self.assertEqual(makeup["status"], "free")
        self.assertEqual(makeup["reason"], "weekend")
        card = rules.format_today(date(2026, 10, 1))
        self.assertIn("国庆节放假", card)

    def test_cycle_boundaries(self) -> None:
        start = rules.restriction(date(2026, 9, 28))
        self.assertEqual(start["pair"], ("5", "0"))
        thu = rules.restriction(date(2026, 10, 29))
        self.assertEqual(thu["pair"], ("3", "8"))
        next_cycle = rules.restriction(date(2026, 12, 28))
        self.assertEqual(next_cycle["pair"], ("4", "9"))
        expired = rules.restriction(date(2027, 3, 29))
        self.assertEqual(expired["status"], "out")
        self.assertEqual(expired["reason"], "expired")

    def test_week_and_tail(self) -> None:
        day = date(2026, 10, 30)
        week = rules.format_week(day)
        self.assertIn("周五  4 和 9 ←今天", week)
        self.assertIn("周六  不限行", week)
        tail = rules.format_tail(day, "4")
        self.assertIn("今天限行", tail)
        self.assertIn("周五（今天）", tail)
        free = rules.format_tail(day, "1")
        self.assertIn("今天不限行", free)
        self.assertIn("周二", free)
        letter = rules.format_card({"mode": "tail", "tail": "0"}, today=date(2026, 9, 28))
        self.assertIn("今天限行", letter)

    def test_tomorrow_never_describes_holiday_as_today(self):
        for day, phrase in ((date(2026, 9, 30), "国庆节"), (date(2026, 10, 30), "周末"),
                            (date(2026, 12, 27), "4 和 9")):
            text = rules.format_card({"mode": "tomorrow"}, today=day)
            self.assertIn("明", text)
            self.assertIn(phrase, text)
            self.assertNotIn("今天", text)
            self.assertNotIn("今日", text)

    def test_coverage_and_notice_expiry(self):
        day = date(2027, 2, 8)
        for text in (rules.format_today(day), rules.format_week(day), rules.format_tail(day, "4")):
            self.assertIn("工作日", text)
            self.assertIn("未收全", text)
        self.assertNotIn("未收全", rules.format_today(date(2027, 1, 1)))
        self.assertIn("2027", rules.format_today(date(2028, 1, 1)))
        self.assertNotIn("不限行", rules.format_week(date(2027, 3, 29)))

    def test_tomorrow_card(self) -> None:
        card = rules.format_card({"mode": "tomorrow"}, today=date(2026, 10, 30))
        self.assertIn("10月31日周六", card)
        self.assertIn("不限行", card)
