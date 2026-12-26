"""临时白名单与合成 QQ 号。缺文件和损坏配置必须区别处理。"""

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import nonebot
from nonebot.adapters.onebot.v11 import GroupMessageEvent, PrivateMessageEvent
from nonebot.exception import FinishedException

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init(_env_file=None)

from src import admin_console, command_access
from src.plugins import whitelist


class WhitelistConfigTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.path = root / "list.json"
        self.enterContext(patch.object(command_access, "_WHITELIST_CONFIG", self.path))
        self.enterContext(patch.object(whitelist, "_CONFIG_PATH", self.path))

    def allowed(self, plugin="weather", user=100):
        return command_access.command_allowed(command_access.load_config(self.path), plugin, user)

    def test_default_open_and_explicit_empty_list_stay_public(self):
        self.assertTrue(self.allowed())
        for value in ("{}", '{"weather":[]}', '{"other":[555]}'):
            self.path.write_text(value, encoding="utf-8")
            self.assertTrue(self.allowed())

    def test_unreadable_or_incomplete_file_does_not_expand_access(self):
        for data in ("", '{"weather":[', '[]', 'null', '{"weather":false}', '{"weather":null}',
                     '{"weather":"100"}', '{"weather": {}}', '{"weather":[" "]}'):
            with self.subTest(data=data):
                self.path.write_text(data, encoding="utf-8")
                self.assertFalse(self.allowed())
                self.assertFalse(command_access.menu_whitelist()("weather", 100))
                self.assertEqual(self.path.read_text(encoding="utf-8"), data)
        self.path.write_text('{"weather": [" 100 "], "other": false}', encoding="utf-8")
        self.assertTrue(self.allowed())
        self.assertFalse(self.allowed(user=101))
        self.assertFalse(self.allowed(plugin="other"))
        with patch.object(command_access, "load_json", side_effect=PermissionError()):
            self.assertFalse(self.allowed())

    def test_bad_snapshot_is_read_once_per_menu_and_recovers(self):
        with patch.object(command_access, "load_json", side_effect=[ValueError("bad"), {"weather": [100]}]) as read:
            menu = command_access.menu_whitelist()
            self.assertFalse(menu("weather", 100))
            self.assertFalse(menu("oil_price", 100))
            self.assertEqual(read.call_count, 1)
            self.assertTrue(command_access.menu_whitelist()("weather", 100))

    def test_legacy_plugin_names_and_explicit_new_key(self):
        self.path.write_text('{"oopz_voice_push":[123]}', encoding="utf-8")
        self.assertFalse(self.allowed("oopz_monitor"))
        self.assertTrue(self.allowed("oopz_monitor", 123))
        self.path.write_text('{"oopz_voice_push":[123], "oopz_monitor":[]}', encoding="utf-8")
        self.assertTrue(self.allowed("oopz_monitor"))

    async def test_public_list_does_not_publish_other_users_qq_numbers(self):
        self.path.write_text('{"weather":[100,887766],"gold_price":[887766],"oil_price":[]}', encoding="utf-8")
        group = GroupMessageEvent.model_construct(user_id=100, group_id=8)
        private = PrivateMessageEvent.model_construct(user_id=100)
        for event, manager in ((group, True), (group, False), (private, False), (private, True)):
            matcher = SimpleNamespace(send=AsyncMock(), finish=AsyncMock(side_effect=FinishedException))
            with self.subTest(group=event is group, manager=manager), \
                    patch.object(admin_console, "has_admin_role", return_value=manager), self.assertRaises(FinishedException):
                await whitelist._show(matcher, event)
            text = str(matcher.finish.await_args.args[0])
            self.assertEqual("887766" in text, manager and event is private)
            self.assertIn("天气查询（weather）", text)
            self.assertIn("油价查询（oil_price）", text)

    async def test_long_list_is_split_without_splitting_away_entries(self):
        event = GroupMessageEvent.model_construct(user_id=100, group_id=8)
        matcher = SimpleNamespace(send=AsyncMock(), finish=AsyncMock(side_effect=FinishedException))
        with patch.object(whitelist, "_load_config", return_value={f"demo_{i}": [100] for i in range(280)}), \
                self.assertRaises(FinishedException):
            await whitelist._show(matcher, event)
        parts = [str(call.args[0]) for call in matcher.send.await_args_list + matcher.finish.await_args_list]
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(len(part) <= 2200 for part in parts))
        self.assertEqual("".join(parts).count("demo_"), 280)
