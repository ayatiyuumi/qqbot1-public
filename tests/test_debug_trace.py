"""全插件日志的并发隔离、权限边界、脱敏与真实 NoneBot 分发；所有 API 均模拟。"""

import asyncio
import json
import logging
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, Bot, Message, MessageSegment, PrivateMessageEvent, GroupMessageEvent
from nonebot.adapters.onebot.v11.event import GroupRecallNoticeEvent, LifecycleMetaEvent

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from nonebot import on_message, on_metaevent
from nonebot.log import logger
from nonebot.matcher import matchers
from nonebot.message import handle_event
from src.bot_core import debug_trace as trace, debug_runtime, health
from src.bot_core.interaction_text import cute_reply


def event(user=1001, message="/test", message_id=1):
    message = Message(message)
    return PrivateMessageEvent(time=0, self_id=999, post_type="message", sub_type="friend",
                               user_id=user, message_type="private", message_id=message_id,
                               message=message, original_message=message, raw_message=str(message),
                               font=0, sender={"user_id": user}, to_me=True)


class StorageTests(unittest.TestCase):
    def test_public_failure_never_uses_raw_exception_suffix(self):
        for separator in ("：", ":"):
            for label in ("上传失败", "链接解析出错", "读取异常", "请求错误"):
                text = trace.public_failure(f"{label}{separator} hidden_detail")
                self.assertEqual(text, label)
        self.assertEqual(trace.public_failure("订阅保存失败，请稍后重试。"), "订阅保存失败，请稍后重试。")

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        patcher = patch.object(trace, "ROOT", Path(self.temp.name))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_secret_headers_queries_media_and_internal_reasoning_are_not_saved(self):
        raw = {"api_key": "synthetic-key-123", "headers": {"Authorization": "Bearer header-secret", "Cookie": "cookie-secret"},
               "url": "https://example.test/?token=query-secret&x=1", "reasoning_content": "private-reasoning",
               "image": {"type": "image_url", "image_url": {"url": "data:image/png;base64,QUJDRA=="}},
               "message": "password=password-secret and Bearer bearer-secret"}
        text = json.dumps(trace.redact(raw))
        for secret in ("synthetic-key-123", "header-secret", "cookie-secret", "query-secret", "QUJDRA==", "private-reasoning", "password-secret", "bearer-secret"):
            self.assertNotIn(secret, text)
        self.assertNotIn("synthetic-key-123", trace.redact("upstream rejected synthetic-key-123"))
        raw_media = "{'data': '" + "QUJD" * 100 + "'}"
        self.assertNotIn("QUJD" * 100, trace.redact(raw_media))

    def test_non_scalar_type_does_not_skip_other_redactions(self):
        payload = {"type": ["unknown"], "other": {"token": "sample"}}
        self.assertEqual(trace.redact(payload), {"type": ["unknown"], "other": {"token": "[已隐藏]"}})

    def test_persisted_record_is_scoped_and_survives_new_lookup(self):
        record = trace.Trace("translate", "1001", "999", "7")
        record.add("request", "hello")
        trace.save(record)
        self.assertIsNotNone(trace.lookup(bot_id=999, user_id=1001, group_id="7", trace_id=record.id))
        self.assertIsNone(trace.lookup(bot_id=999, user_id=1002, trace_id=record.id))
        self.assertIsNone(trace.lookup(bot_id=888, user_id=1001, trace_id=record.id))
        self.assertIsNone(trace.lookup(bot_id=999, user_id=1001, group_id="8", trace_id=record.id))
        self.assertIsNone(trace.lookup(bot_id=999, user_id=1001, trace_id="../secret"))

    def test_retention_and_capacity_are_enforced(self):
        old = trace.Trace("old", "1", "999", started=trace.time.time() - trace.RETENTION - 1)
        trace.save(old)
        self.assertIsNone(trace.lookup(bot_id=999, user_id=1))
        with patch.object(trace, "MAX_RECORDS", 2):
            rows = [trace.Trace("test", str(i), "999") for i in range(3)]
            for row in rows:
                trace.save(row)
        self.assertIsNone(trace.lookup(bot_id=999, user_id=0))
        self.assertIsNotNone(trace.lookup(bot_id=999, user_id=2))

    def test_record_truncation_is_explicit(self):
        record = trace.Trace("test")
        with patch.object(trace, "MAX_BYTES", 1000):
            for _ in range(20):
                record.add("log", "x" * 300)
        self.assertGreater(record.omitted, 0)
        self.assertLessEqual(record.size, 1000)
        self.assertIn("已省略", trace.render(trace.snapshot(record)))

    def test_background_health_failure_can_be_queried_only_in_private(self):
        with patch.object(trace, "_background", {}):
            health.record("rss", "fetch", ok=False, error=ValueError("synthetic-error"))
        result = trace.lookup(bot_id=999, user_id=1001, background_plugin="rss")
        self.assertEqual(result["status"], "failed")
        self.assertIn("synthetic-error", trace.render(result))
        self.assertIsNone(trace.lookup(bot_id=999, user_id=1001, group_id="7", background_plugin="rss"))


class RuntimeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.old = {key: list(items) for key, items in matchers.items()}
        matchers.clear()
        self.addCleanup(self.restore)
        self.calls = []
        self.bot = Bot(Adapter(nonebot.get_driver()), "999")
        debug_runtime.install()
        for target, name, value in ((trace, "ROOT", Path(self.temp.name)), (trace, "_enabled", set()),
                                    (trace, "_background", {}), (debug_runtime, "_events", {})):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

        async def api(bot, api_name, **data):
            self.calls.append((api_name, data.copy()))
            return {"message_id": len(self.calls)}
        patcher = patch.object(Adapter, "_call_api", side_effect=api)
        patcher.start()
        self.addCleanup(patcher.stop)

    def restore(self):
        matchers.clear()
        matchers.update(self.old)

    def handler(self, func):
        matcher = on_message(priority=5, block=True)
        matcher.handle()(func)
        return matcher

    async def test_lifecycle_event_without_message_reaches_its_handler(self):
        matcher = on_metaevent(priority=5)
        reached = []

        @matcher.handle()
        async def connected():
            reached.append(trace.current())

        connected_event = LifecycleMetaEvent(time=0, self_id=999, post_type="meta_event",
                                             meta_event_type="lifecycle", sub_type="connect")
        await handle_event(self.bot, connected_event)
        self.assertEqual(len(reached), 1)
        self.assertIn("meta_event.lifecycle.connect", trace.render(trace.snapshot(reached[0])))

    async def test_rss_login_inputs_do_not_reach_trace_or_api_diagnostics(self):
        marker = "synthetic-private-cookie-body"
        for command in ("/add_cookies", "/添加cookies"):
            source = event(message=f"{command} feed session={marker}")
            current = debug_runtime.begin(self.bot, source, SimpleNamespace(plugin_name="elf_rss", handlers=[]))
            current.executed = True
            with trace.bind(current):
                debug_runtime._log("WARNING", "src.plugins.elf_rss", marker)
                await debug_runtime.api_called(self.bot, ValueError(marker), "get_msg", {}, {})
            self.assertIn(marker, source.get_plaintext())  # 上游仍需要原参数来执行合法的私聊配置。
            self.assertNotIn(marker, str(current.entries))
            await debug_runtime.finish_event(self.bot, source)
            self.assertNotIn(marker.encode(), (trace.ROOT / "traces.sqlite3").read_bytes())

    async def test_recorder_sees_no_login_argument_even_when_command_does_not_run(self):
        from nonebot.typing import T_State
        from src.bot_core import message_privacy

        marker = "synthetic-secret-123"
        seen = []

        async def reader(event: PrivateMessageEvent, state: T_State):
            self.assertNotIn(marker, str(state))
            seen.append((message_privacy.take_login_args(state), message_privacy.take_login_args(state)))

        self.handler(reader)
        for user in (1001, 1002):
            source = event(user=user, message=f"/add_cookies feed session={marker}")
            with patch.object(self.bot.config, "superusers", {"1001"}):
                await handle_event(self.bot, source)
            self.assertEqual(source.get_plaintext(), "/add_cookies")
            self.assertNotIn(marker, str(source.original_message))
            self.assertNotIn(marker, source.raw_message)
        self.assertEqual(seen, [(f"feed session={marker}", ""), ("", "")])
        ordinary = event(message="讨论 /add_cookies 的用法")
        await handle_event(self.bot, ordinary)
        self.assertIn("讨论", ordinary.get_plaintext())

    async def test_onebot_hides_login_in_initial_log_before_preprocessors_run(self):
        marker = "synthetic-original-cookie"
        for kind, expected in (("group", GroupMessageEvent), ("private", PrivateMessageEvent)):
            raw = dict(time=1, self_id=999, post_type="message", user_id=1001, message_type=kind,
                       message_id=2, font=0, sender={"user_id": 1001}, raw_message="placeholder",
                       sub_type="normal" if kind == "group" else "friend")
            if kind == "group":
                raw["group_id"] = 7
            for command in ("/add_cookies", "/添加cookies"):
                raw["message"] = [{"type": "text", "data": {"text": f" {command} demo session={marker}"}}]
                if kind == "group":
                    raw["message"].insert(0, {"type": "at", "data": {"qq": "999"}})
                source = Adapter.json_to_event(raw)
                self.assertIsInstance(source, expected)
                self.assertIn(marker, source.get_plaintext())
                self.assertNotIn(marker, source.get_log_string())
                self.assertNotIn(marker, source.get_event_description())
            raw["message"] = "ordinary-message"
            self.assertIn("ordinary-message", Adapter.json_to_event(raw).get_log_string())

    async def test_recall_traces_exclude_raw_data_and_exceptions_before_persistence(self):
        notice = GroupRecallNoticeEvent(
            time=0, self_id=999, post_type="notice", notice_type="group_recall",
            group_id=7, operator_id=1001, user_id=1001, message_id=42,
        )
        matcher = SimpleNamespace(plugin_name="antirecall", handlers=[])
        current = debug_runtime.begin(self.bot, notice, matcher)
        current.executed = True
        marker = "synthetic-private-withdrawn"
        with trace.bind(current):
            await debug_runtime.api_called(self.bot, None, "get_msg", {}, {"message": marker})
            parameters = {"group_id": 7, "message": Message(marker)}
            await debug_runtime.api_calling(self.bot, "send_group_msg", parameters)
            self.assertEqual(str(parameters["message"]), marker)
            await debug_runtime.api_called(self.bot, ValueError(marker), "send_group_msg", parameters, {})
            debug_runtime._log("WARNING", "src.plugins.antirecall", marker)
        self.assertNotIn(marker, str(current.entries))
        await debug_runtime.finish_event(self.bot, notice)
        result = trace.lookup(bot_id=999, user_id=1001, group_id=7, trace_id=current.id)
        self.assertEqual(result["status"], "failed")
        self.assertIn("get_msg", trace.render(result))
        self.assertNotIn(marker, trace.render(result))
        self.assertNotIn(marker.encode(), (trace.ROOT / "traces.sqlite3").read_bytes())

    async def test_silent_skipped_partial_and_completed_records(self):
        source = event()
        observer = trace.Trace("listen", observer=True)
        silent = trace.Trace("silent", executed=True)
        skipped = trace.Trace("skip")
        partial = trace.Trace("partial", executed=True, sends=1, stages={"query": False})
        complete = trace.Trace("done", executed=True)
        complete.add("log", "sample", level="WARNING")
        debug_runtime._events[id(source)] = [observer, silent, skipped, partial, complete]
        with patch.object(trace, "save") as save:
            await debug_runtime.finish_event(self.bot, source)
            await debug_runtime.finish_event(self.bot, source)
        self.assertTrue(observer.closed and silent.closed)
        self.assertEqual([call.args[0].state for call in save.call_args_list], ["skipped", "partial", "completed"])
        self.assertFalse(self.calls)

    async def test_success_is_recorded_without_extra_reply_when_debug_is_off(self):
        async def business(bot: Bot, event: PrivateMessageEvent):
            logger.info("synthetic normal plugin log")
            await bot.send(event, "翻译结果")
        self.handler(business)
        await handle_event(self.bot, event())
        self.assertEqual(len(self.calls), 1)
        record = trace.lookup(bot_id=999, user_id=1001)
        self.assertEqual(record["status"], "success")
        self.assertIn("synthetic normal plugin log", trace.render(record))

    async def test_success_also_gets_report_when_debug_is_on(self):
        trace.set_enabled(1001, True)
        async def business(bot: Bot, event: PrivateMessageEvent):
            await bot.send(event, "成功结果")
        self.handler(business)
        await handle_event(self.bot, event())
        self.assertEqual(len(self.calls), 2)
        self.assertIn("成功结果", str(self.calls[0]))
        self.assertIn("调试记录", str(self.calls[1]))
        record = trace.lookup(bot_id=999, user_id=1001)
        self.assertEqual(record["sent"], 1)

    async def test_caught_business_failure_remains_failure_and_details_leave_public_reply(self):
        async def business(bot: Bot, event: PrivateMessageEvent):
            try:
                raise ValueError("synthetic internal failure token=secret-value")
            except ValueError as exc:
                health.record("translate", "fetch", ok=False, error=exc)
                await bot.send(event, cute_reply(f"翻译失败：{exc}", "error"))
        self.handler(business)
        await handle_event(self.bot, event())
        self.assertEqual(len(self.calls), 1)
        self.assertNotIn("synthetic internal", str(self.calls))
        self.assertNotIn("secret-value", str(self.calls))
        record = trace.lookup(bot_id=999, user_id=1001)
        self.assertEqual(record["status"], "failed")
        self.assertIn("ValueError", trace.render(record))
        self.assertNotIn("secret-value", trace.render(record))

    async def test_uncaught_failure_gets_simple_result_and_traceback(self):
        async def business():
            raise RuntimeError("synthetic unhandled")
        self.handler(business)
        await handle_event(self.bot, event())
        self.assertEqual(len(self.calls), 1)
        self.assertNotIn("synthetic unhandled", str(self.calls))
        record = trace.lookup(bot_id=999, user_id=1001)
        self.assertEqual(record["status"], "failed")
        self.assertIn("RuntimeError", trace.render(record))

    async def test_plugin_catches_error_without_health_still_keeps_stack(self):
        async def business(bot: Bot, event: PrivateMessageEvent):
            try:
                raise TypeError("synthetic caught without health")
            except TypeError as exc:
                await bot.send(event, cute_reply(f"查询失败：{exc}", "error"))
        self.handler(business)
        await handle_event(self.bot, event())
        record = trace.lookup(bot_id=999, user_id=1001)
        self.assertEqual(record["status"], "failed")
        self.assertIn("test_debug_trace.py", trace.render(record))
        self.assertNotIn("synthetic caught", str(self.calls))

    async def test_concurrent_plugin_calls_do_not_share_logs(self):
        async def business(bot: Bot, event: PrivateMessageEvent):
            logger.info(f"only-user-{event.user_id}")
            await asyncio.sleep(0.01 if event.user_id == 1001 else 0)
            logging.getLogger("test.business").warning(f"stdlib-user-{event.user_id}")
            await bot.send(event, f"result-{event.user_id}")
        self.handler(business)
        await asyncio.gather(handle_event(self.bot, event(1001)), handle_event(self.bot, event(1002, message_id=2)))
        for user, other in ((1001, 1002), (1002, 1001)):
            record = trace.lookup(bot_id=999, user_id=user)
            text = trace.render(record)
            self.assertIn(f"only-user-{user}", text)
            self.assertIn(f"stdlib-user-{user}", text)
            self.assertNotIn(f"only-user-{other}", text)

    async def test_long_report_uses_a_text_file_without_recursive_logging(self):
        record = trace.Trace("test", "1001", "999")
        record.add("long", "x" * 4000)
        await trace.deliver(self.bot, event(), trace.snapshot(record))
        self.assertEqual([name for name, data in self.calls], ["upload_private_file", "send_private_msg"])
        path = Path(self.calls[0][1]["file"])
        self.assertTrue(path.is_relative_to(trace.ROOT))
        self.assertIn("x" * 4000, path.read_text(encoding="utf-8"))

    async def test_report_user_text_cannot_turn_into_cq_actions(self):
        record = trace.Trace("test", "1001", "999")
        record.add("input", "[CQ:at,qq=all] [CQ:image,file=https://example.test/x]")
        await trace.deliver(self.bot, event(), trace.snapshot(record))
        message = self.calls[-1][1]["message"]
        self.assertEqual([part.type for part in message], ["text"])

    async def test_model_code_answer_is_preserved(self):
        answer = 'Traceback (most recent call last):\nValueError: 示例错误\n这是错误的解释。'
        async def business(bot: Bot, event: PrivateMessageEvent):
            trace.current().stages["model"] = True
            await bot.send(event, Message(MessageSegment.text(answer)))
        self.handler(business)
        await handle_event(self.bot, event())
        self.assertIn(answer, self.calls[0][1]["message"].extract_plain_text())

    async def test_third_party_raw_sdk_error_is_kept_out_of_public_reply(self):
        async def business(bot: Bot, event: PrivateMessageEvent):
            await bot.send(event, "ActionFailed(retcode=100, token=synthetic-token)")
        self.handler(business)
        await handle_event(self.bot, event())
        self.assertNotIn("ActionFailed", str(self.calls))
        self.assertNotIn("synthetic-token", str(self.calls))
        record = trace.lookup(bot_id=999, user_id=1001)
        self.assertEqual(record["status"], "failed")
        self.assertIn("ActionFailed", trace.render(record))

    async def test_debug_recent_uses_saved_record_and_does_not_trace_itself(self):
        from src.bot_core import debug_commands
        record = trace.Trace("translate", "1001", "999")
        record.state = "success"
        record.add("result", "old translation result")
        trace.save(record)
        trace.set_enabled(1001, True)
        matchers.clear()
        matchers[5] = [debug_commands.debug_cmd]
        with patch.object(debug_commands, "_can_use_debug", return_value=True):
            await handle_event(self.bot, event(message="/debug 最近"))
        self.assertEqual(len(self.calls), 1)
        self.assertIn(record.id, str(self.calls))
        self.assertEqual(trace.lookup(bot_id=999, user_id=1001)["id"], record.id)

    async def test_debug_does_not_disclose_logs_to_non_admin(self):
        from src.bot_core import debug_commands
        matchers.clear()
        matchers[5] = [debug_commands.debug_cmd]
        with patch.object(debug_commands, "_can_use_debug", return_value=False), patch.object(trace, "lookup") as lookup:
            await handle_event(self.bot, event(message="/debug 最近"))
        lookup.assert_not_called()
        self.assertIn("只有管理员", str(self.calls))

    async def test_passive_observer_does_not_replace_last_business_call(self):
        observer = on_message(priority=1, block=False)
        @observer.handle()
        async def watch():
            logger.debug("passive observer only")
        async def business(bot: Bot, event: PrivateMessageEvent):
            await bot.send(event, "result")
        self.handler(business)
        trace.set_enabled(1001, True)
        await handle_event(self.bot, event())
        self.assertEqual(len(self.calls), 2)

    async def test_managed_background_task_can_be_queried_while_running(self):
        from src.bot_core.background import BackgroundTask
        started = asyncio.Event()
        async def worker():
            logger.info("synthetic background progress")
            started.set()
            await asyncio.Event().wait()
        managed = BackgroundTask("test-background")
        managed.start(worker)
        await asyncio.wait_for(started.wait(), 1)
        try:
            record = trace.lookup(bot_id=999, user_id=1001, background_plugin="test-background")
            self.assertEqual(record["status"], "running")
            self.assertIn("synthetic background progress", trace.render(record))
        finally:
            await managed.stop()

    async def test_scheduler_completion_failure_is_captured(self):
        from apscheduler.events import EVENT_JOB_ERROR
        import sys
        scheduler = SimpleNamespace(add_listener=unittest.mock.Mock(),
                                    get_job=lambda job_id: SimpleNamespace(func=SimpleNamespace(__module__="src.plugins.example.jobs")))
        with patch.dict(sys.modules, {"nonebot_plugin_apscheduler": SimpleNamespace(scheduler=scheduler)}), \
             patch.object(debug_runtime, "_scheduler_installed", False):
            debug_runtime.install_scheduler()
        callback = scheduler.add_listener.call_args.args[0]
        callback(SimpleNamespace(job_id="test-job", scheduled_run_time="synthetic-time", code=EVENT_JOB_ERROR,
                                 exception=RuntimeError("synthetic scheduled failure"), traceback="synthetic stack"))
        record = trace.lookup(bot_id=999, user_id=1001, background_plugin="example")
        self.assertEqual(record["status"], "failed")
        self.assertIn("synthetic stack", trace.render(record))

    async def test_debug_remains_available_when_ai_plugin_is_disabled_in_group(self):
        from src.bot_core import debug_commands
        from src import runtime_control
        from src.plugins.group_settings import config as group_config
        from src.plugins.group_settings.handlers import _group_settings_preprocessor
        runtime_control.install_runtime_control()
        matchers.clear()
        matchers[5] = [debug_commands.debug_cmd]
        data = event(message="/debug").model_dump()
        data.update(message_type="group", sub_type="normal", group_id=7)
        group = GroupMessageEvent.model_validate(data)
        with patch.object(group_config, "is_plugin_disabled", return_value=True) as disabled, \
             patch.object(group_config, "is_quiet_blocking_plugin", return_value=True) as quiet, \
             patch.object(runtime_control, "command_allowed", return_value=False), \
             patch.object(debug_commands, "_can_use_debug", return_value=True):
            await _group_settings_preprocessor(group, debug_commands.debug_cmd())
            await handle_event(self.bot, group)
        self.assertTrue(any("全插件调试模式" in str(data) for name, data in self.calls))
        disabled.assert_not_called()
        quiet.assert_not_called()


if __name__ == "__main__":
    unittest.main()
