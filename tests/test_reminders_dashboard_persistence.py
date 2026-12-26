r"""提醒持久化与监控台发送取消的回归检查。

只把指定源码复制到临时目录后加载，注入最小 NoneBot 类型，不导入插件入口，
不读生产 reminders.json，不连接 QQ。数据库和提醒文件均留在临时目录。
运行：.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_reminders_dashboard_persistence.py -v
"""

from __future__ import annotations

import asyncio
import copy
from datetime import datetime
from contextlib import ExitStack
import importlib.util
import json
import logging
import shutil
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from src import command_catalog
from src.bot_core import beijing_time, command_args, debug_trace, interaction_text, left_group, qq_ids, qq_mentions, qq_outbound


PROJECT = Path(__file__).resolve().parents[1]


def load_module(path: Path, name: str):
    """加载临时副本；不通过 src.plugins 的入口注册真实插件。"""
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class IsolatedSources:
    def __enter__(self):
        self.temp = tempfile.TemporaryDirectory(prefix="qqbot-persistence-test-")
        self.root = Path(self.temp.name)
        for source, target in (
            ("src/bot_core/json_store.py", "json_store.py"),
            ("src/plugins/reminders/config.py", "reminders/config.py"),
            ("src/plugins/reminders/handlers.py", "reminders/handlers.py"),
            ("src/plugins/reminders/notice.py", "reminders/notice.py"),
            ("src/plugins/reminders/time_parser.py", "reminders/time_parser.py"),
            ("src/plugins/_message_dashboard/store.py", "dashboard/store.py"),
            ("src/plugins/_message_dashboard/sending.py", "dashboard/sending.py"),
        ):
            destination = self.root / target
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(PROJECT / source, destination)

        nonebot_log = types.ModuleType("nonebot.log")
        nonebot_log.logger = logging.getLogger("isolated-reminders")
        onebot = types.ModuleType("nonebot.adapters.onebot.v11")
        onebot.ActionFailed = type("ActionFailed", (Exception,), {})
        json_store = load_module(self.root / "json_store.py", "isolated_json_store")
        self.modules = patch.dict("sys.modules", {
            "nonebot": types.ModuleType("nonebot"),
            "nonebot.log": nonebot_log,
            "nonebot.adapters": types.ModuleType("nonebot.adapters"),
            "nonebot.adapters.onebot": types.ModuleType("nonebot.adapters.onebot"),
            "nonebot.adapters.onebot.v11": onebot,
            "src": types.ModuleType("src"),
            "src.bot_core": types.ModuleType("src.bot_core"),
            "src.bot_core.json_store": json_store,
            "src.bot_core.command_args": command_args,
            "src.bot_core.qq_ids": qq_ids,
            "src.bot_core.interaction_text": interaction_text,
            "src.bot_core.debug_trace": debug_trace,
            "src.bot_core.left_group": left_group,
            "src.bot_core.qq_outbound": qq_outbound,
            "src.bot_core.qq_mentions": qq_mentions,
            "src.bot_core.beijing_time": beijing_time,
            "src.command_catalog": command_catalog,
        })
        self.modules.start()
        return self

    def __exit__(self, *exc):
        self.modules.stop()
        self.temp.cleanup()

    def reminders(self):
        return load_module(self.root / "reminders/config.py", "isolated_reminders")

    def dashboard(self):
        store_module = load_module(self.root / "dashboard/store.py", "isolated_dashboard_store")
        sending_module = load_module(self.root / "dashboard/sending.py", "isolated_dashboard_sending")
        store = store_module.MessageStore(self.root / "dashboard/messages.sqlite3")
        store.initialize()
        return store, sending_module.GroupSender

    def reminder_handlers(self, config):
        """注入只接受注册、不运行回调的框架，加载临时 handlers 副本。"""
        class FakeMatcher:
            def handle(self):
                return lambda callback: callback

        class FakeDriver:
            on_startup = staticmethod(lambda callback: callback)
            on_shutdown = staticmethod(lambda callback: callback)

        class FakeBackgroundTask:
            def __init__(self, *args):
                pass

        nonebot = sys.modules["nonebot"]
        nonebot.get_bot = lambda: None
        nonebot.get_bots = lambda: {}
        nonebot.get_driver = lambda: FakeDriver()
        nonebot.on_command = lambda *args, **kwargs: FakeMatcher()
        nonebot.on_message = lambda *args, **kwargs: FakeMatcher()
        onebot = sys.modules["nonebot.adapters.onebot.v11"]
        class MessageSegment:
            def __init__(self, kind, data):
                self.type = kind
                self.data = data

            @classmethod
            def text(cls, text):
                return cls("text", {"text": text})

            @classmethod
            def at(cls, user_id):
                return cls("at", {"qq": str(user_id)})

            def __str__(self):
                if self.type == "text":
                    return str(self.data.get("text", ""))
                return f"[CQ:at,qq={self.data.get('qq', '')}]"

            def __add__(self, other):
                return str(self) + str(other)

        onebot.Bot = type("Bot", (), {})
        onebot.Message = str
        onebot.MessageSegment = MessageSegment
        onebot.MessageEvent = type("MessageEvent", (), {})
        onebot.GroupMessageEvent = type("GroupMessageEvent", (onebot.MessageEvent,), {})
        matcher = types.ModuleType("nonebot.matcher")
        matcher.Matcher = FakeMatcher
        params = types.ModuleType("nonebot.params")
        params.CommandArg = lambda: None
        background = types.ModuleType("src.bot_core.background")
        background.BackgroundTask = FakeBackgroundTask
        group_settings = types.ModuleType("src.group_settings_access")
        group_settings.is_plugin_disabled = lambda *args: False
        package = types.ModuleType("isolated_reminders_package")
        package.__path__ = [str(self.root / "reminders")]
        package.config = config
        notice = load_module(self.root / "reminders/notice.py", f"{package.__name__}.notice")
        sys.modules.update({
            "nonebot.matcher": matcher, "nonebot.params": params,
            "src.bot_core.background": background,
            "src.group_settings_access": group_settings,
            package.__name__: package,
            f"{package.__name__}.config": config,
            f"{package.__name__}.notice": notice,
        })
        return load_module(self.root / "reminders/handlers.py", f"{package.__name__}.handlers")


class ReminderPersistenceTests(unittest.TestCase):
    NOW = 1_791_372_600.0

    def setUp(self):
        self.contexts = ExitStack()
        self.addCleanup(self.contexts.close)
        self.sources = self.contexts.enter_context(IsolatedSources())
        self.config = self.sources.reminders()
        self.clock = self.contexts.enter_context(patch.object(self.config.time, "time", return_value=self.NOW))
        self.reminder = self.config.add_reminder({
            "user_id": "123", "group_id": None, "content": "隔离测试",
            "trigger_ts": self.NOW - 60, "fired": False,
            "cron": {"weekday": 2, "hour": 9, "minute": 0},
        })

    def assert_failed_save_preserves_state(self, operation):
        before_memory = copy.deepcopy(self.config._data)
        before_disk = self.config.DATA_FILE.read_bytes()
        with patch.object(self.config, "atomic_write_json", side_effect=OSError("simulated disk failure")):
            with self.assertRaises(OSError):
                operation()
        self.assertEqual(self.config._data, before_memory)
        self.assertEqual(self.config.DATA_FILE.read_bytes(), before_disk)

    def test_recurring_advance_is_saved_without_deleting_records(self):
        self.config.mark_fired(self.reminder["id"])
        self.assertEqual(self.config.remove_fired_older_than(3600), 0)
        saved = json.loads(self.config.DATA_FILE.read_text(encoding="utf-8"))["reminders"][0]
        self.assertGreater(saved["trigger_ts"], self.NOW)
        self.assertFalse(saved["fired"])
        self.assertNotIn("fired_at", saved)
        # 重新加载副本相当于一次进程重启，仍应只等待下一次周期。
        restarted = self.sources.reminders()
        self.assertEqual(restarted.get_due_reminders(self.NOW), [])
        self.assertEqual(restarted._data["reminders"][0], saved)

    def test_add_failure_does_not_create_unsaved_reminder(self):
        candidate = {"user_id": "456", "trigger_ts": self.NOW, "fired": False}
        self.assert_failed_save_preserves_state(lambda: self.config.add_reminder(candidate))
        self.assertNotIn("id", candidate)

    def test_delete_failure_preserves_reminder(self):
        self.assert_failed_save_preserves_state(
            lambda: self.config.remove_reminder(self.reminder["id"], "123"),
        )

    def test_fire_failure_preserves_due_status(self):
        self.assert_failed_save_preserves_state(lambda: self.config.mark_fired(self.reminder["id"]))

    def test_recurring_advance_failure_preserves_fired_status(self):
        self.config.mark_fired(self.reminder["id"])
        self.assert_failed_save_preserves_state(lambda: self.config.remove_fired_older_than(3600))

    def test_before_todays_weekly_occurrence_after_downtime(self):
        now = datetime(2026, 9, 21, 8, tzinfo=beijing_time.BEIJING)
        cron = {"weekday": 0, "hour": 9}
        self.assertEqual(self.config._next_cron(cron, now.timestamp()), now.replace(hour=9).timestamp())

    def test_bad_record_neither_blocks_healthy_reminders_nor_gets_overwritten(self):
        invalid = [None, {"id": 2, "user_id": "123", "trigger_ts": "未知"},
                   {"id": 3, "user_id": "123", "trigger_ts": self.NOW, "fired": True,
                    "cron": {"hour": 24}}]
        self.config._data["reminders"][:0] = copy.deepcopy(invalid)
        self.assertEqual(self.config.list_reminders("123"), [self.reminder])
        self.assertEqual(self.config.get_due_reminders(self.NOW), [self.reminder])
        self.assertEqual(self.config.remove_fired_older_than(0), 0)
        item = self.config.add_reminder({"user_id": "456", "trigger_ts": self.NOW})
        self.assertEqual(item["id"], 4)
        self.assertTrue(self.config.remove_reminder(item["id"], "456"))
        self.assertEqual(self.sources.reminders()._data["reminders"][:3], invalid)

    def test_completed_one_time_reminders_are_still_pruned(self):
        one_time = self.config.add_reminder({"user_id": "123", "trigger_ts": self.NOW, "fired": False})
        self.config.mark_fired(one_time["id"])
        with patch.object(self.config.time, "time", return_value=self.NOW + 3601):
            self.assertEqual(self.config.remove_fired_older_than(3600), 1)
        self.assertEqual([r["id"] for r in self.sources.reminders()._data["reminders"]], [self.reminder["id"]])

    def test_cleanup_preserves_identity_of_unmodified_reminders(self):
        self.assertEqual(self.config.remove_fired_older_than(3600), 0)
        self.assertTrue(self.config.is_current_reminder(self.reminder))
        fired = self.config.add_reminder({"user_id": "456", "trigger_ts": self.NOW, "fired": False})
        self.config.mark_fired(fired["id"])
        with patch.object(self.config.time, "time", return_value=self.NOW + 3601):
            self.config.remove_fired_older_than(3600)
        self.assertTrue(self.config.is_current_reminder(self.reminder))


class ReminderCancellationTests(unittest.IsolatedAsyncioTestCase):
    NOW = 1_791_372_600.0

    def setUp(self):
        self.contexts = ExitStack()
        self.addCleanup(self.contexts.close)
        self.sources = self.contexts.enter_context(IsolatedSources())
        self.config = self.sources.reminders()
        self.handlers = self.sources.reminder_handlers(self.config)
        self.contexts.enter_context(patch.object(self.config.time, "time", return_value=self.NOW))
        self.contexts.enter_context(patch.object(
            self.handlers.time_parser, "_now", return_value=datetime.fromtimestamp(self.NOW, tz=beijing_time.BEIJING),
        ))

    def add(self, content):
        return self.config.add_reminder({
            "user_id": "123", "group_id": None, "content": content,
            "trigger_ts": self.NOW - 60, "fired": False,
        })

    def controlled_bot(self):
        class FakeBot:
            def __init__(self):
                self.messages = []
                self.started = asyncio.Event()
                self.release = asyncio.Event()

            async def send_private_msg(self, *, user_id, message):
                self.messages.append(str(message))
                if len(self.messages) == 1:
                    self.started.set()
                    await self.release.wait()
                return {"message_id": len(self.messages)}

        bot = FakeBot()
        self.contexts.enter_context(patch.object(self.handlers, "_get_bot", return_value=bot))
        return bot

    async def test_finished_delivery_retries_only_disk_write(self):
        reminder = self.add("只发一次")
        bot = self.controlled_bot()
        bot.release.set()
        with patch.object(self.config, "atomic_write_json", side_effect=OSError("disk full")):
            await self.handlers._fire_reminder(reminder, self.NOW)
            await self.handlers._fire_reminder(reminder, self.NOW + 10)
        await self.handlers._fire_reminder(reminder, self.NOW + 20)
        self.assertEqual(len(bot.messages), 1)
        self.assertEqual(self.sources.reminders().get_due_reminders(self.NOW + 20), [])

    async def test_chatty_private_message_does_not_create_a_reminder(self):
        for text, accepted in (("明天9点 怎么坐车", False), ("30分钟后 吃饭", False),
                               ("不要明天9点提醒我开会", False), ("明天9点提醒我开会", True)):
            event = types.SimpleNamespace(get_plaintext=lambda: text)
            with self.subTest(text=text):
                self.assertEqual(await self.handlers._is_reminder_message(event), accepted)

    async def test_invalid_explicit_time_explains_failure_without_saving(self):
        event = types.SimpleNamespace(get_plaintext=lambda: "明天25:30提醒我开会")
        self.assertTrue(await self.handlers._is_reminder_message(event))
        matcher = types.SimpleNamespace(finish=AsyncMock())
        await self.handlers.handle_natural_remind(event, None, matcher)
        self.assertIn("没有设置提醒", str(matcher.finish.await_args.args[0]))
        self.assertFalse(self.config._data["reminders"])

    async def test_storage_failure_does_not_claim_success(self):
        event = types.SimpleNamespace(user_id="123")
        matcher = types.SimpleNamespace(finish=AsyncMock())
        args = types.SimpleNamespace(extract_plain_text=lambda: "30分钟后 开会")
        with patch.object(self.config, "atomic_write_json", side_effect=OSError("disk full")):
            await self.handlers.handle_remind(event, None, matcher, args)
        matcher.finish.assert_awaited_once()
        self.assertIn("没能保存", str(matcher.finish.await_args.args[0]))
        self.assertFalse(self.config.get_due_reminders(self.NOW + 3600))

    async def test_cancel_accepts_the_displayed_id_but_rejects_extra_text(self):
        reminder = self.add("取包裹")
        event = types.SimpleNamespace(user_id=123)
        class Finished(Exception):
            pass

        matcher = types.SimpleNamespace(finish=AsyncMock(side_effect=Finished))
        for text, deleted in (("1 2", False), ("-1", False), ("#1", True)):
            with self.subTest(text=text), self.assertRaises(Finished):
                await self.handlers.handle_cancel_remind(
                    event, None, matcher, types.SimpleNamespace(extract_plain_text=lambda: text),
                )
            self.assertEqual(self.config.is_current_reminder(reminder), not deleted)

    async def test_cancel_and_reuse_later_due_id_while_first_is_sending(self):
        first = self.add("第一条")
        second = self.add("被取消的旧第二条")
        due = self.config.get_due_reminders(self.NOW)
        bot = self.controlled_bot()

        async def send_due():
            for reminder in due:
                await self.handlers._fire_reminder(reminder, self.NOW)

        task = asyncio.create_task(send_due())
        try:
            await asyncio.wait_for(bot.started.wait(), timeout=2)
            self.assertTrue(self.config.remove_reminder(second["id"], "123"))
            replacement = self.add("同号的新第二条")
            self.assertEqual(replacement["id"], second["id"])
        finally:
            bot.release.set()
        await task
        self.assertEqual(len(bot.messages), 1)
        self.assertIn(first["content"], bot.messages[0])
        self.assertFalse(replacement["fired"])
        self.assertIn(replacement, self.config.get_due_reminders(self.NOW))
        await self.handlers._fire_reminder(replacement, self.NOW)
        self.assertEqual(len(bot.messages), 2)
        self.assertIn(replacement["content"], bot.messages[1])

    async def test_cancel_and_reuse_current_id_during_qq_send(self):
        original = self.add("已开始发送的旧提醒")
        bot = self.controlled_bot()
        task = asyncio.create_task(self.handlers._fire_reminder(original, self.NOW))
        try:
            await asyncio.wait_for(bot.started.wait(), timeout=2)
            self.assertTrue(self.config.remove_reminder(original["id"], "123"))
            replacement = self.add("同号的新提醒")
            self.assertEqual(replacement["id"], original["id"])
        finally:
            bot.release.set()
        await task
        self.assertFalse(replacement["fired"])
        self.assertNotIn("fired_at", replacement)
        restarted = self.sources.reminders()
        self.assertEqual(restarted.get_due_reminders(self.NOW), [replacement])
        await self.handlers._fire_reminder(replacement, self.NOW)
        self.assertEqual(len(bot.messages), 2)
        self.assertIn(replacement["content"], bot.messages[1])


class DashboardCancellationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.contexts = ExitStack()
        self.addCleanup(self.contexts.close)
        self.sources = self.contexts.enter_context(IsolatedSources())
        self.store, self.sender_class = self.sources.dashboard()

    async def cancel_during_reservation(self, request_id, existing=False, repeat_cancel=False):
        started = threading.Event()
        release = threading.Event()
        reserve = self.store.reserve_send

        def slow_reserve(*args):
            started.set()
            if not release.wait(timeout=5):
                raise TimeoutError("test reservation was not released")
            return reserve(*args)

        if existing:
            reserve(request_id, "1", "2", "测试文字")
            self.store.finish_send(request_id, "sent", "已发送", "789")

        # bots_provider 也不应被调用：取消发生在检查 Bot 与发送之前。
        provider = unittest.mock.Mock(side_effect=AssertionError("must not access QQ"))
        sender = self.sender_class(self.store, provider)
        with patch.object(self.store, "reserve_send", side_effect=slow_reserve):
            task = asyncio.create_task(sender.send(request_id, "1", "2", "测试文字"))
            try:
                self.assertTrue(await asyncio.to_thread(started.wait, 5))
                task.cancel()
                await asyncio.sleep(0)
                if repeat_cancel:
                    task.cancel()
                    await asyncio.sleep(0)
                    self.assertFalse(task.done(), "must wait for reservation cleanup")
            finally:
                release.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
        provider.assert_not_called()
        return self.store.get_send(request_id)

    async def test_cancelled_reservation_is_finished_without_dispatch(self):
        receipt = await self.cancel_during_reservation("new-request")
        self.assertEqual(receipt["status"], "failed")
        self.assertIn("本次未发送", receipt["detail"])

    async def test_cancelled_duplicate_does_not_overwrite_original_receipt(self):
        receipt = await self.cancel_during_reservation("existing-request", existing=True)
        self.assertEqual(receipt["status"], "sent")
        self.assertEqual(receipt["message_id"], "789")

    async def test_repeated_cancellation_waits_for_receipt_cleanup(self):
        receipt = await self.cancel_during_reservation("twice-cancelled", repeat_cancel=True)
        self.assertEqual(receipt["status"], "failed")

    async def test_cancelled_cleanup_task_does_not_spin_during_shutdown(self):
        started = threading.Event()
        release = threading.Event()
        finished = threading.Event()
        cleanup_started = asyncio.Event()
        cleanup_tasks = []
        reserve = self.store.reserve_send
        sender = self.sender_class(self.store, lambda: {})
        finish_cancelled = sender._finish_cancelled_reservation

        def slow_reserve(*args):
            started.set()
            try:
                if not release.wait(timeout=5):
                    raise TimeoutError("test reservation was not released")
                return reserve(*args)
            finally:
                finished.set()

        async def capture_cleanup(reservation, request_id):
            cleanup_tasks.append(asyncio.current_task())
            cleanup_started.set()
            return await finish_cancelled(reservation, request_id)

        with patch.object(self.store, "reserve_send", side_effect=slow_reserve), patch.object(
            sender, "_finish_cancelled_reservation", side_effect=capture_cleanup,
        ):
            task = asyncio.create_task(sender.send("shutdown-request", "1", "2", "测试文字"))
            try:
                self.assertTrue(await asyncio.to_thread(started.wait, 5))
                task.cancel()
                await asyncio.wait_for(cleanup_started.wait(), timeout=2)
                # 模拟事件循环停机：除了请求任务，收尾子任务也被批量取消。
                cleanup_tasks[0].cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(task, timeout=2)
                self.assertTrue(task.done())
            finally:
                # 被取消的线程包装不会停止 SQLite 线程。等实际线程完成，
                # 再让临时目录析构，避免测试自身制造数据库删除竞态。
                release.set()
                self.assertTrue(await asyncio.to_thread(finished.wait, 5))

    async def test_concurrent_duplicate_dispatches_once(self):
        class FakeBot:
            def __init__(self):
                self.dispatches = 0

            async def get_group_list(self):
                return [{"group_id": 2, "group_name": "测试群"}]

            async def call_api(self, action, **kwargs):
                self.dispatches += 1
                await asyncio.sleep(0)
                return {"message_id": 789}

        bot = FakeBot()
        sender = self.sender_class(self.store, lambda: {"1": bot})
        await asyncio.gather(*(
            sender.send("same-request", "1", "2", "[CQ:at,qq=123]") for _ in range(2)
        ))
        self.assertEqual(bot.dispatches, 1)
        self.assertEqual(self.store.get_send("same-request")["status"], "sent")


if __name__ == "__main__":
    unittest.main()
