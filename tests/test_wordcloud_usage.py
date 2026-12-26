"""不启动聊天记录库，单独核对词云输入和错误提示。"""

import runpy
import unittest
from datetime import datetime
from pathlib import Path

usage = runpy.run_path(str(Path(__file__).resolve().parents[1] / "src/plugins/wordcloud/usage.py"))
unmatched_usage = usage["unmatched_usage"]
query_error = usage["query_error"]


class WordcloudUsageTests(unittest.TestCase):
    def test_only_intercept_real_command_names(self):
        for text in ("我喜欢词云", "词云 帮助", "/词云随笔", "？词云", "//", "/我的词云在哪里"):
            self.assertEqual(unmatched_usage(text, {"", "/", "//"}), "", text)
        for text in ("/词云 帮助", "/词云帮助", " //我的词云 ", "/词云 火星"):
            self.assertIn("/历史词云", unmatched_usage(text, {"/", "//"}), text)

    def test_admin_guide_does_not_claim_to_execute_or_expose_state(self):
        for text in ("/词云定时发送 帮助", "/词云每月定时发送状态", "/开启词云每周周期末定时发送 23:00",
                     "/关闭词云每日定时发送", "/删除词云形状", "/设置词云默认形状"):
            help_text = unmatched_usage(text, {"/"})
            self.assertIn("群管理员", help_text, text)
            self.assertNotIn("已开启", help_text)

    def test_history_range_and_interactive_query(self):
        for value in (None, "2024-02-29", "2026-12-30~2026-12-31",
                      "2026-01-01T02:00+08:00~2026-01-01T00:00+00:00"):
            self.assertEqual(query_error("历史", value, datetime.fromisoformat), "", value)
        for value in ("2026-01-01~2026-01-01", "2026-01-01~2025-12-31"):
            self.assertIn("晚于", query_error("历史", value, datetime.fromisoformat))
        for value in ("2026-02-29", "9999-12-31", "2026-01-01~", "~"):
            self.assertIn("日期无效", query_error("历史", value, datetime.fromisoformat))

    def test_prevent_help_and_extra_tokens_from_running_queries(self):
        for kind, value in (("今日", "帮助"), ("历史", "help"), ("本月", "2026-11-01")):
            self.assertIn("/历史词云", query_error(kind, value, datetime.fromisoformat))
        self.assertEqual(query_error("今日", None, datetime.fromisoformat), "")
