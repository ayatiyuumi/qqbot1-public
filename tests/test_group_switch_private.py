"""group switch private gid and antirecall sync regression."""

import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, GroupMessageEvent, Message, PrivateMessageEvent
from nonebot.exception import FinishedException

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.group_settings import config as gs_config, handlers


class SwitchCommandTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.manage = self.enterContext(patch.object(handlers, "_can_manage", return_value=True))
        self.enable = self.enterContext(patch.object(gs_config, "enable_plugin", return_value="已开启"))
        self.disable = self.enterContext(patch.object(gs_config, "disable_plugin", return_value="已关闭"))
        self.settings = self.enterContext(patch.object(gs_config, "get_group_settings", return_value={}))
        self.enterContext(patch.object(handlers, "cute_reply", side_effect=lambda text, kind: (text, kind)))

    async def send_command(self, text, *, private=False):
        event = Mock(spec=PrivateMessageEvent if private else GroupMessageEvent, user_id=101)
        if not private:
            event.group_id = 12345
        matcher = Mock(finish=AsyncMock(side_effect=FinishedException))
        with self.assertRaises(FinishedException):
            await handlers.handle_group_switch(event, None, matcher, Message(text))
        matcher.finish.assert_awaited_once()
        return matcher.finish.await_args.args[0]

    async def test_zero_excess_and_invalid_targets_do_not_change_settings(self):
        for text in ("关 echo 00000", "关 echo 9007199254740993", "列表 12345 23456"):
            with self.subTest(text=text):
                self.assertEqual((await self.send_command(text))[1], "usage")
        self.disable.assert_not_called()
        self.settings.assert_not_called()
        await self.send_command("关 echo １２３４５")
        self.disable.assert_called_once_with("12345", "echo")

    async def test_switch_save_error_is_explicit(self):
        self.disable.side_effect = OSError("disk full")
        reply, kind = await self.send_command("关 echo")
        self.assertEqual(kind, "error")
        self.assertIn("失败", reply)

    async def quiet(self, text=""):
        event = Mock(spec=GroupMessageEvent, user_id=101, group_id=12345)
        matcher = Mock(finish=AsyncMock(side_effect=FinishedException))
        with self.assertRaises(FinishedException):
            await handlers.handle_quiet(event, None, matcher, Message(text))
        return matcher.finish.await_args.args[0]

    async def test_quiet_status_keeps_remaining_seconds_and_nightly_interval(self):
        self.settings.return_value = {"quiet_until": 130, "quiet_hours": {"start": 23, "end": 7}}
        with patch.object(handlers.time, "time", return_value=100.1):
            reply, kind = await self.quiet()
            self.assertIn("30秒", reply)
            self.assertIn("23:00", reply)
            self.assertIn("07:00", reply)
            self.assertEqual(kind, "info")

    async def test_invalid_quiet_settings_do_not_crash_status_or_hide_write_failure(self):
        self.settings.return_value = {"quiet_until": "损坏", "quiet_hours": {"start": "x"}}
        reply, _ = await self.quiet()
        self.assertIn("异常", reply)
        with patch.object(gs_config, "set_quiet", side_effect=OSError("disk full")):
            reply, kind = await self.quiet("30秒")
            self.assertEqual(kind, "error")
            self.assertIn("失败", reply)

    def test_unrepresentable_duration_does_not_reach_the_store(self):
        for text in ("9" * 5000, "9" * 5000 + "秒", "999999999天", "1分2秒过"):
            with self.subTest(text=text[:24]):
                self.assertIsNone(handlers._parse_duration(text))

    async def test_admin_check_precedes_read_and_write(self):
        self.manage.return_value = False
        for text in ("ls", "开 antirecall", "关 echo"):
            reply, kind = await self.send_command(text)
            self.assertEqual(kind, "permission")
            self.assertIn("group_settings", reply)
        self.settings.assert_not_called()
        self.disable.assert_not_called()
        self.enable.assert_not_called()

    async def test_missing_or_invalid_target_never_falls_back_to_this_group(self):
        for text in ("", "列表 abc", "开", "off", "on echo 12", "关 echo abc", "关 echo 100000 多余", "x echo"):
            with self.subTest(text=text):
                self.assertEqual((await self.send_command(text))[1], "usage")
        for text in ("ls", "on echo", "关 antirecall"):
            reply, kind = await self.send_command(text, private=True)
            self.assertEqual(kind, "usage")
            self.assertIn("私聊请带群号", reply)
        self.settings.assert_not_called()
        self.enable.assert_not_called()
        self.disable.assert_not_called()

    async def test_group_defaults_and_explicit_private_target(self):
        for action in ("开", "开启", "on", "enable"):
            self.assertEqual(await self.send_command(f"{action} antirecall"), ("已开启", "info"))
            self.enable.assert_called_once_with("12345", "antirecall")
            self.enable.reset_mock()
        for action in ("关", "关闭", "off", "disable"):
            self.assertEqual(await self.send_command(f"{action} echo 23456", private=True), ("群 23456：已关闭", "info"))
            self.disable.assert_called_once_with("23456", "echo")
            self.disable.reset_mock()
        await self.send_command("关 echo 34567")
        self.disable.assert_called_once_with("34567", "echo")

    async def test_list_uses_explicit_group_and_does_not_change_settings(self):
        self.settings.return_value = {"enabled_opt_in_plugins": ["antirecall"], "disabled_plugins": ["echo"]}
        for alias in ("列表", "list", "ls"):
            reply, kind = await self.send_command(f"{alias} 23456", private=True)
            self.assertEqual(kind, "info")
            self.assertIn("群聊防撤回（antirecall）：开", reply)
            self.assertIn("- 内置回声（echo）", reply)
            self.settings.assert_called_once_with("23456")
            self.settings.reset_mock()
        self.enable.assert_not_called()
        self.disable.assert_not_called()


class GroupSwitchPrivateTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(gs_config, "_data", {"groups": {}}))

    def test_sync_failure_is_visible_and_retry_repairs_the_same_setting(self):
        sync = Mock(side_effect=OSError("synthetic private error"))
        fake = SimpleNamespace(sync_enablelist_from_group_settings=sync)
        with patch.dict("sys.modules", {"src.plugins.antirecall": fake}), \
                patch.object(gs_config, "_collection"), patch.object(gs_config, "atomic_write_json") as save, \
                patch.object(gs_config, "_resolve_plugin_name", return_value="antirecall"):
            for action, enabled in ((gs_config.enable_plugin, True), (gs_config.disable_plugin, False)):
                with self.subTest(enabled=enabled):
                    sync.side_effect = OSError("synthetic private error")
                    result = action(1, "antirecall")
                    self.assertIn("同步失败", result)
                    self.assertNotIn("立即生效", result)
                    self.assertNotIn("private", result)
                    self.assertEqual(gs_config.is_plugin_disabled(1, "antirecall"), not enabled)
                    sync.side_effect = None
                    calls = sync.call_count
                    self.assertNotIn("失败", action(1, "antirecall"))
                    self.assertEqual(sync.call_count, calls + 1)
                    sync.assert_called_with(1, enabled)
            self.assertEqual(save.call_count, 2)

    def test_web_switch_and_qq_quiet_updates_do_not_overwrite_each_other(self):
        writing, started, released = Event(), Event(), Event()
        persisted = []

        def write(path, data):
            if not writing.is_set():
                writing.set()
                self.assertTrue(released.wait(3))
            persisted.append(data)

        def quiet():
            started.set()
            gs_config.set_quiet(1, 120)

        with patch.object(gs_config, "_collection"), patch.object(gs_config, "atomic_write_json", side_effect=write), \
                patch.object(gs_config, "_resolve_plugin_name", return_value="repeat_machine"), \
                ThreadPoolExecutor(max_workers=2) as pool:
            switch = pool.submit(gs_config.disable_plugin, 1, "repeat_machine")
            self.assertTrue(writing.wait(2))
            second = pool.submit(quiet)
            try:
                self.assertTrue(started.wait(1))
                try:
                    second.result(timeout=0.15)
                except TimeoutError:
                    pass
            finally:
                released.set()
            switch.result(timeout=2)
            second.result(timeout=2)
        self.assertEqual(len(persisted), 2)
        self.assertTrue(gs_config.is_plugin_disabled(1, "repeat_machine"))
        self.assertTrue(gs_config.is_quiet(1))
        self.assertEqual(gs_config._data, persisted[-1])

    def test_expire_only_clears_elapsed_and_keeps_state_if_save_fails(self):
        groups = {
            "group_1": {"quiet_until": 10, "quiet_hours": {"start": 23, "end": 7}},
            "group_2": {"quiet_until": 11}, "group_3": {"quiet_until": False},
        }
        gs_config._data["groups"] = groups
        with patch.object(gs_config, "_collection"), patch.object(gs_config, "atomic_write_json") as write:
            write.side_effect = OSError("synthetic")
            with self.assertRaises(OSError):
                gs_config.expire_quiet(10)
            self.assertEqual(gs_config.get_group_settings(1)["quiet_until"], 10)
            write.side_effect = None
            gs_config.expire_quiet(10)
            self.assertIsNone(gs_config.get_group_settings(1)["quiet_until"])
            self.assertEqual(gs_config.get_group_settings(1)["quiet_hours"]["start"], 23)
            self.assertEqual(gs_config.get_group_settings(2)["quiet_until"], 11)
            self.assertIs(gs_config.get_group_settings(3)["quiet_until"], False)
            gs_config.expire_quiet(10)
            self.assertEqual(write.call_count, 2)

    def test_malformed_disabled_list_cannot_be_overwritten(self):
        gs_config._data["groups"]["group_1"] = {"disabled_plugins": "bad"}
        with patch.object(gs_config, "_save") as write, self.assertRaises(ValueError):
            gs_config.disable_plugin(1, "repeat_machine")
        write.assert_not_called()

    def test_opt_in_sync_only_after_save_and_repeat_enable(self):
        with patch.object(gs_config, "_save", side_effect=OSError("disk full")), \
                patch.object(gs_config, "_sync_antirecall") as sync:
            with self.assertRaises(OSError):
                gs_config.enable_plugin(1, "antirecall")
            sync.assert_not_called()
            self.assertTrue(gs_config.is_plugin_disabled(1, "antirecall"))

        gs_config._data["groups"]["group_1"] = {"enabled_opt_in_plugins": ["antirecall"]}
        with patch.object(gs_config, "_save") as save, patch.object(gs_config, "_sync_antirecall") as sync:
            self.assertIn("已经", gs_config.enable_plugin(1, "antirecall"))
            save.assert_not_called()
            sync.assert_called_once_with(1, True)

    def test_invalid_opt_in_string_does_not_grant_access(self):
        gs_config._data["groups"]["group_1"] = {"enabled_opt_in_plugins": "antirecall"}
        self.assertTrue(gs_config.is_plugin_disabled(1, "antirecall"))

    def test_enable_disable_opt_in_calls_sync(self):
        gs_config._data = {"groups": {}}

        def _fake_save(updated=None):
            if updated is not None:
                gs_config._data = updated

        with patch.object(gs_config, "_save", side_effect=_fake_save), patch.object(
            gs_config, "_sync_antirecall"
        ) as sync, patch.object(
            gs_config, "_resolve_plugin_name", return_value="antirecall"
        ):
            msg = gs_config.enable_plugin(20002, "antirecall")
            self.assertIn("开启", msg)
            sync.assert_called_once_with(20002, True)
            sync.reset_mock()
            msg = gs_config.disable_plugin(20002, "antirecall")
            self.assertIn("关闭", msg)
            sync.assert_called_once_with(20002, False)

    def test_opt_in_is_plugin_disabled(self):
        """Web group_enabled must use is_plugin_disabled (not only disabled_plugins)."""
        gs_config._data = {
            "groups": {
                "group_1": {
                    "disabled_plugins": [],
                    "enabled_opt_in_plugins": [],
                },
                "group_2": {
                    "disabled_plugins": [],
                    "enabled_opt_in_plugins": ["antirecall"],
                },
            }
        }
        self.assertTrue(gs_config.is_plugin_disabled(1, "antirecall"))
        self.assertFalse(gs_config.is_plugin_disabled(2, "antirecall"))
        # Ordinary plugins stay default-on unless listed in disabled_plugins.
        self.assertFalse(gs_config.is_plugin_disabled(1, "repeat_machine"))
        gs_config._data["groups"]["group_1"]["disabled_plugins"] = ["repeat_machine"]
        self.assertTrue(gs_config.is_plugin_disabled(1, "repeat_machine"))

if __name__ == "__main__":
    unittest.main()
