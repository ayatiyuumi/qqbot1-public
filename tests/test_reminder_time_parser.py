"""用固定北京时间验证提醒解析；直接加载纯函数模块，不启动机器人。"""

import importlib.util
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch


_MODULE_PATH = Path(__file__).resolve().parents[1] / "src/plugins/reminders/time_parser.py"
_SPEC = importlib.util.spec_from_file_location("_reminder_time_parser_test", _MODULE_PATH)
time_parser = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(time_parser)

_TZ = timezone(timedelta(hours=8))
_MONDAY = datetime(2026, 9, 21, 10, 0, tzinfo=_TZ)


class ReminderTimeParserTests(unittest.TestCase):
    def parse(self, text, now=_MONDAY):
        with patch.object(time_parser, "_now", return_value=now):
            return time_parser.parse_time(text)

    def assert_time(self, result, expected, cron=None):
        self.assertIsNotNone(result)
        self.assertEqual(result["trigger_ts"], expected.timestamp())
        self.assertEqual(result["cron"], cron)

    def test_relative_units_and_priority(self):
        for text, delta in (
            ("30秒后", timedelta(seconds=30)),
            ("30分钟后", timedelta(minutes=30)),
            ("2小时后", timedelta(hours=2)),
            ("3天后", timedelta(days=3)),
            ("1日后", timedelta(days=1)),
            ("每周四20点 30分钟后", timedelta(minutes=30)),
        ):
            with self.subTest(text=text):
                self.assert_time(self.parse(text), _MONDAY + delta)

    def test_named_days_match_longest_word(self):
        for word, days in (("明天", 1), ("后天", 2), ("大后天", 3),
                           ("明日", 1), ("后日", 2), ("大后日", 3)):
            with self.subTest(word=word):
                expected = _MONDAY.replace(hour=9) + timedelta(days=days)
                self.assert_time(self.parse(word + "9点"), expected)

    def test_next_week_means_next_calendar_week(self):
        # 从周一、周四和周日出发，下周四都应落在下一自然周。
        for day in (21, 24, 27):
            for text in ("下周四20点", "下星期四20点", "下礼拜四20点"):
                with self.subTest(day=day, text=text):
                    self.assert_time(
                        self.parse(text, _MONDAY.replace(day=day)),
                        datetime(2026, 10, 1, 20, tzinfo=_TZ),
                    )

    def test_weekly_reminder_rolls_after_time_has_passed(self):
        cron = {"weekday": 3, "hour": 20, "minute": 0}
        for now, expected in (
            (_MONDAY, datetime(2026, 9, 24, 20, tzinfo=_TZ)),
            (datetime(2026, 9, 24, 19, tzinfo=_TZ), datetime(2026, 9, 24, 20, tzinfo=_TZ)),
            (datetime(2026, 9, 24, 20, tzinfo=_TZ), datetime(2026, 10, 1, 20, tzinfo=_TZ)),
            (datetime(2026, 9, 25, 10, tzinfo=_TZ), datetime(2026, 10, 1, 20, tzinfo=_TZ)),
        ):
            with self.subTest(now=now):
                self.assert_time(self.parse("每周四20点", now), expected, cron)

    def test_ordinary_weekday_and_explicit_this_week_keep_existing_rules(self):
        self.assert_time(self.parse("周一9点"), _MONDAY.replace(hour=9) + timedelta(days=7))
        self.assert_time(self.parse("周一11点"), _MONDAY.replace(hour=11))
        self.assert_time(self.parse("本周四20点"), datetime(2026, 9, 24, 20, tzinfo=_TZ))
        # “本周”沿用原来的行为：今天已过的时刻仍返回今天，过去的星期滚到下周。
        self.assert_time(self.parse("本周一9点"), _MONDAY.replace(hour=9))
        self.assert_time(self.parse("本周一9点", _MONDAY + timedelta(days=1)),
                         _MONDAY.replace(hour=9) + timedelta(days=7))

    def test_clock_defaults_dates_and_year_boundary(self):
        cases = (
            ("明天", datetime(2026, 9, 22, 9, tzinfo=_TZ)),
            ("星期四", datetime(2026, 9, 24, 9, tzinfo=_TZ)),
            ("11点05分", datetime(2026, 9, 21, 11, 5, tzinfo=_TZ)),
            ("10点", datetime(2026, 9, 22, 10, tzinfo=_TZ)),
            ("12月25日9点", datetime(2026, 12, 25, 9, tzinfo=_TZ)),
            ("1月1日9点", datetime(2027, 1, 1, 9, tzinfo=_TZ)),
        )
        for text, expected in cases:
            with self.subTest(text=text):
                self.assert_time(self.parse(text), expected)
        for text in ("随便聊聊", "", "25点", "9点60分", "2月30日9点"):
            with self.subTest(text=text):
                self.assertIsNone(self.parse(text))

    def test_display_text_and_result_fields(self):
        self.assertEqual(self.parse("明天9点05分"), {
            "trigger_ts": datetime(2026, 9, 22, 9, 5, tzinfo=_TZ).timestamp(),
            "cron": None,
            "parsed_text": "明天 9点05（09月22日 09:05）",
        })
        self.assertEqual(self.parse("每周四20点")["parsed_text"],
                         "每周四 20点（首次 09月24日 20:00，之后每周重复）")

    def test_natural_message_keeps_content_and_uses_corrected_dates(self):
        for text, expected, content in (
            ("30分钟后提醒我收菜", _MONDAY + timedelta(minutes=30), "收菜"),
            ("大后天9点提醒我开会", datetime(2026, 9, 24, 9, tzinfo=_TZ), "开会"),
            ("下周四20点提醒我看直播", datetime(2026, 10, 1, 20, tzinfo=_TZ), "看直播"),
            ("明天9点 开会", datetime(2026, 9, 22, 9, tzinfo=_TZ), "开会"),
        ):
            with self.subTest(text=text), patch.object(time_parser, "_now", return_value=_MONDAY):
                result = time_parser.parse_reminder_message(text)
                self.assert_time(result, expected)
                self.assertEqual(result["content"], content)

    def test_clock_period_half_colon_and_daily_repeat(self):
        for text, day, hour, minute in (
            ("明天下午3点半", 22, 15, 30), ("明天 14:30", 22, 14, 30),
            ("周日下午三点", 27, 15, 0), ("周四 下午 3 点 05 分", 24, 15, 5),
            ("今晚八点半", 21, 20, 30), ("明天凌晨12点", 22, 0, 0),
            ("明天中午12点", 22, 12, 0), ("星期天晚上八点", 27, 20, 0),
            ("后天 ０８：０５", 23, 8, 5), ("请在明晚七点", 22, 19, 0),
        ):
            with self.subTest(text=text):
                self.assert_time(self.parse(text), _MONDAY.replace(day=day, hour=hour, minute=minute))
        self.assert_time(self.parse("每天9点"), _MONDAY.replace(day=22, hour=9), {"hour": 9, "minute": 0})
        self.assert_time(self.parse("每天晚上八点半"), _MONDAY.replace(hour=20, minute=30),
                         {"hour": 20, "minute": 30})

    def test_command_separates_complete_time_from_multiline_content(self):
        for text, content, minute in (
            ("明天 9:30 开会\n带电脑", "开会\n带电脑", 30),
            ("明天9点半 2号楼开会", "2号楼开会", 30),
            ("明天9点05 取件", "取件", 5),
            ("明天9点 123 取件", "123 取件", 0),
            ("明天 9点 30分 提醒我 开会", "开会", 30),
            ("明天9点提醒我取件\n再买水", "取件\n再买水", 0),
            ("明天 取件", "取件", 0),
            ("提醒我明天9点 取件", "取件", 0),
        ):
            with self.subTest(text=text), patch.object(time_parser, "_now", return_value=_MONDAY):
                result = time_parser.parse_reminder_message(text)
                self.assert_time(result, _MONDAY.replace(day=22, hour=9, minute=minute))
                self.assertEqual(result["content"], content)

    def test_malformed_times_and_non_requests_create_nothing(self):
        for text in ("明天25:05", "明天14:65", "明天9点60", "明天9点 60分", "明天9点半半",
                     "113月8日9点", "每月1日20点", "每周八9点", "每隔1小时", "明天下午",
                     "明天9：30分60秒", "明天99:00", "9" * 5000 + "分钟后"):
            with self.subTest(text=text[:40]):
                self.assertIsNone(self.parse(text))
                self.assertIsNone(time_parser.parse_reminder_message(text + " 开会"))
        for text in ("不要明天9点提醒我开会", "你明天9点提醒我了吗", "30分钟后提醒我",
                     "明天 9点", "明天 14:30", "明天 25:00 开会", "明天9点 提醒我"):
            with self.subTest(text=text):
                self.assertIsNone(time_parser.parse_reminder_message(text))


if __name__ == "__main__":
    unittest.main()
