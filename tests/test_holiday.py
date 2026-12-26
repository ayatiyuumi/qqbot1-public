# -*- coding: utf-8 -*-
"""假期倒计时：周末、法定假、节日；不访问外网。"""

from __future__ import annotations

from datetime import date
import unittest

import nonebot
from nonebot.adapters.onebot.v11 import Adapter

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.holiday import calendar


class HolidayCommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_direct_call_without_args_and_help_during_cooldown(self) -> None:
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch
        from nonebot.adapters.onebot.v11 import Message
        from src.plugins.holiday import handlers

        matcher = AsyncMock()
        source = SimpleNamespace(user_id=42)
        with patch.object(handlers, "_last_used", {}):
            await handlers.handle_holiday(source, matcher)
            self.assertIn("user:42", handlers._last_used)
            await handlers.handle_holiday(source, matcher, Message("帮助"))
            self.assertIn("/假期", str(matcher.finish.await_args.args[0]))


class HolidayCalendarTests(unittest.TestCase):
    def test_weekend_countdown(self) -> None:
        friday = date(2026, 10, 30)
        self.assertEqual(calendar.days_to_weekend(friday), 1)
        self.assertEqual(calendar.weekday_label(friday), "周五")
        self.assertIn("明天周末", calendar.weekend_line(friday))
        self.assertEqual(calendar.days_to_weekend(date(2026, 10, 31)), 0)
        self.assertIn("周末第一天", calendar.weekend_line(date(2026, 10, 31)))
        self.assertIn("周末还剩今天", calendar.weekend_line(date(2026, 11, 1)))

    def test_card_on_friday_before_halloween(self) -> None:
        card = calendar.format_card(date(2026, 10, 30))
        self.assertTrue(card.startswith("【假期】"))
        self.assertIn("周五", card)
        self.assertIn("万圣节 明天（10-31）", card)
        self.assertIn("双十一 还有 12 天（11-11）", card)
        self.assertIn("元旦", card)
        self.assertIn("放假", card)
        self.assertNotIn("国庆节", card)

    def test_today_off_and_makeup(self) -> None:
        off = calendar.format_card(date(2026, 10, 1))
        self.assertIn("放假（国庆节）", off)
        self.assertIn("国庆节 就是今天", off)
        work = calendar.weekend_line(date(2026, 10, 10))
        self.assertIn("调休上班（国庆节）", work)

    def test_new_year_2027_marked_off(self) -> None:
        card = calendar.format_card(date(2026, 12, 31))
        self.assertIn("跨年 就是今天", card)
        self.assertIn("元旦 明天（2027-01-01） 放假", card)
        ny = calendar.format_card(date(2027, 1, 1))
        self.assertIn("放假（元旦）", ny)

    def test_makeup_and_uncovered_dates(self):
        self.assertNotIn("今天周末", calendar.weekend_line(date(2026, 10, 10)))
        text = calendar.format_card(date(2027, 2, 8))
        self.assertNotIn("还没放假", text)
        self.assertIn("调休", text)
        self.assertIn("还没排进日历", calendar.format_card(date(2028, 1, 1)))
        self.assertEqual(calendar.upcoming(date(2026, 10, 1), limit=0), [])
        self.assertFalse(calendar.upcoming(date(2026, 10, 1), limit=-1))

    def test_upcoming_skips_workdays(self) -> None:
        rows = calendar.upcoming(date(2026, 10, 8), limit=3)
        names = [name for _, name, kind in rows]
        self.assertNotIn("work", [kind for _, _, kind in rows])
        self.assertEqual(names[0], "万圣节")
