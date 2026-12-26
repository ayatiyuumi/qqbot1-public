# -*- coding: utf-8 -*-
"""早报：主题裁剪、简报格式、定时窗口；不访问外网。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, Message
from nonebot.exception import FinishedException

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.morning_news import config, handlers, push

BEIJING = timezone(timedelta(hours=8))


class MorningNewsTests(unittest.IsolatedAsyncioTestCase):
    async def test_help_never_calls_a_model_and_failure_can_be_retried(self):
        event = SimpleNamespace(user_id=99)
        matcher = SimpleNamespace(finish=AsyncMock(side_effect=FinishedException))
        with patch.object(handlers, "_last_used", {}), patch.object(
            handlers, "build_brief", AsyncMock(return_value="暂时没有可用数据"),
        ) as build:
            with self.assertRaises(FinishedException):
                await handlers.handle_morning(event, matcher, Message("帮助"))
            build.assert_not_awaited()
            self.assertIn("/早报", matcher.finish.await_args.args[0])
            for _ in range(2):
                with self.assertRaises(FinishedException):
                    await handlers.handle_morning(event, matcher, Message("科技"))
            self.assertEqual(build.await_count, 2)
            self.assertFalse(handlers._last_used)

    def test_clip_and_format(self) -> None:
        self.assertEqual(handlers._clip_topic(""), config.DEFAULT_TOPIC)
        self.assertEqual(handlers._clip_topic("  游戏  "), "游戏")
        long_topic = "哈" * 80
        self.assertEqual(len(handlers._clip_topic(long_topic)), config.MAX_TOPIC_CHARS)
        text = handlers.format_brief("一条新闻", topic="科技")
        self.assertTrue(text.startswith("【早报 · 科技】"))
        self.assertIn("一条新闻", text)
        self.assertEqual(handlers.format_brief("  ", topic="科技"), "")

    async def test_grok_handles_search_and_writing_in_one_request(self) -> None:
        grok = {"command": "grok", "base_url": "http://127.0.0.1:18787/v1", "model": "test-grok", "api_key": "k"}
        with patch.object(config, "_load_models", return_value=[grok]), (
            patch("src.plugins.ai_chat.llm.native_web_answer", new=AsyncMock(return_value="Grok 简报"))
        ) as native, patch("src.plugins.ai_chat.llm.call_model", new_callable=AsyncMock) as write:
            text = await handlers.build_brief("科技")
        self.assertIs(native.await_args.args[0], grok)
        self.assertIn("科技", native.await_args.args[1])
        write.assert_not_awaited()
        self.assertIn("Grok 简报", text)

    async def test_failed_grok_then_wbflash_and_deepseek_finishes_its_own_brief(self) -> None:
        from src.plugins.ai_chat import llm

        ds = {"command": "deepseek", "base_url": "https://api.deepseek.com", "model": "ds", "api_key": "k"}
        wb = {"command": "wbflash", "base_url": "http://127.0.0.1:8787/v1", "model": "wb", "api_key": "k"}
        grok = {"command": "grok", "base_url": "http://127.0.0.1:18787/v1", "model": "grok", "api_key": "k"}
        with (
            patch.object(config, "_load_models", return_value=[ds, wb, grok]),
            patch.object(llm, "native_web_answer", new=AsyncMock(return_value=None)) as native,
            patch.object(llm, "search_web", new=AsyncMock(return_value="网页搜索「科技」结果：\n1. 新闻")) as search,
            patch.object(llm, "call_model", new=AsyncMock(return_value=llm.ModelReply("标题 —— 一句话"))) as write,
        ):
            text = await handlers.build_brief("科技")
        self.assertEqual([call.args[0] for call in native.await_args_list], [grok, wb])
        search.assert_awaited_once_with(ds, "科技 简报", ori_question="科技")
        self.assertIs(write.await_args.args[0], ds)
        self.assertIn("标题 —— 一句话", text)

    async def test_build_brief_without_model(self) -> None:
        with patch.object(config, "_load_models", return_value=[]):
            text = await handlers.build_brief("科技")
        self.assertIn("找不到可用的 AI 模型", text)



class MorningNewsPushTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="morning-push-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self._old_data = push.DATA_FILE
        push.reset_for_tests(self.root / "push.json")
        handlers._brief_cache.clear()

    def tearDown(self) -> None:
        push.reset_for_tests(self._old_data)
        handlers._brief_cache.clear()

    def test_failed_config_change_is_not_published(self):
        push.set_group(202, enabled=True, hour=8, minute=0, topic="科技")
        with patch("src.bot_core.json_store.atomic_write_json", side_effect=OSError("full")):
            with self.assertRaises(OSError):
                push.set_group(202, enabled=False)
            self.assertTrue(push.get_group(202)["enabled"])
            with self.assertRaises(OSError):
                push.remove_group("202")
            push.mark_sent(202, "2026-10-30")
        self.assertTrue(push.get_group(202)["enabled"])
        self.assertEqual(push.due_jobs(datetime(2026, 10, 30, 8, 1)), [])
        self.assertTrue(push.remove_group("202"))
        push.mark_sent(202, "2026-10-31")
        self.assertFalse(push.get_group("202")["enabled"])
        self.assertFalse(push.remove_group("202"))

    async def test_schedule_change_or_removal_during_generation_does_not_send(self):
        when = datetime(2026, 10, 30, 8, 1)
        bot = AsyncMock()
        for change in (
            lambda: push.set_group(202, enabled=False),
            lambda: push.set_group(202, enabled=True, topic="其他"),
            lambda: push.remove_group(202),
        ):
            push.set_group(202, enabled=True, hour=8, minute=0, topic="科技")

            async def generate(topic, today):
                change()
                return "【早报】内容"

            with patch.object(handlers, "_gs_skip_push", return_value=False), \
                    patch.object(handlers, "_get_bot", return_value=bot), \
                    patch.object(handlers, "brief_for_push", side_effect=generate):
                self.assertEqual(await handlers.push_due(when), [])
        bot.send_group_msg.assert_not_awaited()
        self.assertFalse(handlers._in_flight)

    async def test_recheck_quiet_after_generation_and_reject_overlap(self):
        when = datetime(2026, 10, 30, 8, 1)
        push.set_group(202, enabled=True, hour=8, minute=0, topic="科技")
        bot = AsyncMock()

        async def generate(topic, today):
            self.assertEqual(await handlers.push_due(when), [])
            return "【早报】内容"

        with patch.object(handlers, "_gs_skip_push", side_effect=[False, True]), \
                patch.object(handlers, "_get_bot", return_value=bot), \
                patch.object(handlers, "brief_for_push", side_effect=generate) as build:
            self.assertEqual(await handlers.push_due(when), ["202"])
            build.assert_awaited_once()
        bot.send_group_msg.assert_not_awaited()
        self.assertEqual(push.due_jobs(when), [])

    async def manage(self, args):
        matcher = SimpleNamespace(finish=AsyncMock(side_effect=FinishedException))
        with patch.object(handlers, "_event_group_id", return_value=10001), self.assertRaises(FinishedException):
            await handlers._admin_push(SimpleNamespace(user_id=2), matcher, args)
        return str(matcher.finish.await_args.args[0])

    async def test_invalid_clock_or_target_cannot_enable_the_wrong_schedule(self):
        for args in ("开 24:00 新闻", "开 9:87 科技", "开 2500", "开 12点70分", "开 8: 科技",
                     "开 08:00 科技 00000", "开 08:00 -12345", "开 8点 9007199254740992", "开 0"):
            with self.subTest(args=args):
                reply = await self.manage(args)
                self.assertNotIn("已为群", reply)
                self.assertFalse(push._records.keys())
        await self.manage("开 08：05 科技 １２３４５")
        self.assertTrue(push.get_group(12345)["enabled"])
        self.assertFalse(push.get_group(10001)["enabled"])

    async def test_reopen_keeps_schedule_and_topic_without_overwriting_on_save_error(self):
        await self.manage("开 09:35 科技")
        await self.manage("关")
        await self.manage("开")
        rec = push.get_group(10001)
        self.assertEqual((rec["hour"], rec["minute"], rec["topic"]), (9, 35, "科技"))
        with patch.object(push._records, "replace", side_effect=OSError("file error")):
            reply = await self.manage("关")
        self.assertIn("保存", reply)
        self.assertTrue(push.get_group(10001)["enabled"])

    async def test_late_retry_crossing_midnight_does_not_consume_the_next_evening(self):
        push.set_group(202, enabled=True, hour=23, minute=55, topic="科技")
        now = datetime(2026, 11, 1, 0, 3, tzinfo=BEIJING)
        bot = AsyncMock()
        with patch.object(handlers, "_gs_skip_push", return_value=False), \
                patch.object(handlers, "_get_bot", return_value=bot), \
                patch.object(handlers, "brief_for_push", AsyncMock(return_value="【早报】示例")):
            self.assertEqual(await handlers.push_due(now), ["202"])
            self.assertEqual(await handlers.push_due(now), [])
            self.assertEqual(push.get_group(202)["last_sent_date"], "2026-10-31")
            self.assertEqual(await handlers.push_due(now.replace(hour=23, minute=56)), ["202"])
        self.assertEqual(bot.send_group_msg.await_count, 2)

    def test_damaged_config_does_not_activate_a_push(self):
        for group, extra in (("123", {"enabled": "false"}), ("124", {"hour": "坏数据"}),
                             ("125", {"minute": True}), ("0", {}), ("bad", {})):
            push._records.replace(group, {"enabled": True, "hour": 8, "minute": 0, **extra})
        push.set_group(202, enabled=True, hour=8, minute=0)
        jobs = push.due_jobs(datetime(2026, 10, 30, 8, 2))
        self.assertEqual([job["group_id"] for job in jobs], ["202"])
        self.assertEqual(push._records.get("124")["hour"], "坏数据")

    def test_send_receipt_retries_after_temporary_disk_error(self):
        push.set_group(202, enabled=True, hour=8, minute=0)
        with patch.object(push._records, "replace", side_effect=OSError("full")):
            push.mark_sent(202, "2026-10-30")
            self.assertEqual(push.due_jobs(datetime(2026, 10, 30, 8, 1)), [])
        self.assertEqual(push.due_jobs(datetime(2026, 10, 30, 8, 2)), [])
        push.reset_for_tests(push.DATA_FILE)
        self.assertEqual(push.due_jobs(datetime(2026, 10, 30, 8, 3)), [])

    def test_parse_clock(self) -> None:
        self.assertEqual(push.parse_clock("8:00"), (8, 0))
        self.assertEqual(push.parse_clock("08：30"), (8, 30))
        self.assertEqual(push.parse_clock("8点"), (8, 0))
        self.assertEqual(push.parse_clock("8点05"), (8, 5))
        self.assertEqual(push.parse_clock("0830"), (8, 30))
        self.assertIsNone(push.parse_clock("24:00"))
        self.assertIsNone(push.parse_clock("科技"))

    def test_default_off_and_status(self) -> None:
        rec = push.get_group(202)
        self.assertFalse(rec["enabled"])
        text = push.format_status(202)
        self.assertIn("已关闭", text)
        self.assertIn("08:00", text)

    def test_enable_due_and_mark_sent(self) -> None:
        push.set_group(202, enabled=True, hour=8, minute=0, topic="科技")
        at_time = datetime(2026, 10, 30, 8, 1, tzinfo=BEIJING)
        jobs = push.due_jobs(at_time)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["group_id"], "202")
        self.assertEqual(jobs[0]["topic"], "科技")
        push.mark_sent(202, "2026-10-30")
        self.assertEqual(push.due_jobs(at_time), [])

    def test_outside_window_and_before_schedule(self) -> None:
        push.set_group(202, enabled=True, hour=8, minute=0)
        too_early = datetime(2026, 10, 30, 7, 59, tzinfo=BEIJING)
        too_late = datetime(2026, 10, 30, 8, 16, tzinfo=BEIJING)
        self.assertEqual(push.due_jobs(too_early), [])
        self.assertEqual(push.due_jobs(too_late), [])

    def test_disabled_group_not_due(self) -> None:
        push.set_group(202, enabled=False, hour=8, minute=0)
        at_time = datetime(2026, 10, 30, 8, 1, tzinfo=BEIJING)
        self.assertEqual(push.due_jobs(at_time), [])

    def test_take_group_id_from_tail(self) -> None:
        gid, rest = push.take_group_id(["08:00", "科技", "123456"])
        self.assertEqual(gid, "123456")
        self.assertEqual(rest, ["08:00", "科技"])
        gid, rest = push.take_group_id(["科技"])
        self.assertIsNone(gid)
        err_gid, _, error = push.resolve_group_id(None, ["科技"])
        self.assertIsNone(err_gid)
        self.assertIn("群号", error)

    async def test_push_due_skips_quiet_and_does_not_send(self) -> None:
        push.set_group(202, enabled=True, hour=8, minute=0, topic="科技")
        at_time = datetime(2026, 10, 30, 8, 1, tzinfo=BEIJING)
        bot = AsyncMock()
        with patch.object(handlers, "_gs_skip_push", return_value=True), \
             patch.object(handlers, "_get_bot", return_value=bot), \
             patch.object(handlers, "brief_for_push", new_callable=AsyncMock) as brief:
            handled = await handlers.push_due(at_time)
        self.assertEqual(handled, ["202"])
        bot.send_group_msg.assert_not_awaited()
        brief.assert_not_awaited()
        self.assertEqual(push.get_group(202)["last_sent_date"], "2026-10-30")
        self.assertEqual(push.due_jobs(at_time), [])

    async def test_push_due_sends_and_marks(self) -> None:
        push.set_group(202, enabled=True, hour=8, minute=0, topic="科技")
        at_time = datetime(2026, 10, 30, 8, 1, tzinfo=BEIJING)
        bot = AsyncMock()
        with patch.object(handlers, "_gs_skip_push", return_value=False), \
             patch.object(handlers, "_get_bot", return_value=bot), \
             patch.object(handlers, "brief_for_push", new_callable=AsyncMock, return_value="【早报 · 科技】\n[CQ:at,qq=all]"):
            handled = await handlers.push_due(at_time)
        self.assertEqual(handled, ["202"])
        bot.send_group_msg.assert_awaited_once()
        self.assertEqual(bot.send_group_msg.await_args.kwargs["group_id"], 202)
        sent = bot.send_group_msg.await_args.kwargs["message"]
        self.assertEqual(sent[0].type, "text")
        self.assertIn("[CQ:at,qq=all]", sent[0].data["text"])
        self.assertEqual(push.get_group(202)["last_sent_date"], "2026-10-30")

    async def test_push_due_send_failure_retries_in_window(self) -> None:
        push.set_group(202, enabled=True, hour=8, minute=0, topic="科技")
        at_time = datetime(2026, 10, 30, 8, 1, tzinfo=BEIJING)
        bot = AsyncMock()
        bot.send_group_msg.side_effect = RuntimeError("qq down")
        with patch.object(handlers, "_gs_skip_push", return_value=False), \
             patch.object(handlers, "_get_bot", return_value=bot), \
             patch.object(handlers, "brief_for_push", new_callable=AsyncMock, return_value="【早报 · 科技】\n一条"):
            handled = await handlers.push_due(at_time)
        self.assertEqual(handled, [])
        self.assertEqual(push.get_group(202)["last_sent_date"], "")
        self.assertEqual(len(push.due_jobs(at_time)), 1)


if __name__ == "__main__":
    unittest.main()
