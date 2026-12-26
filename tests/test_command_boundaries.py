"""命令前缀与本群插件名称的隔离回归，不加载业务插件或生产配置。"""

import ast
import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from nonebot.adapters.onebot.v11 import GroupMessageEvent, MessageEvent
from nonebot.exception import IgnoredException

from src.bot_core.group_policy import OPT_IN_PLUGINS, PROTECTED_PLUGINS, SETTINGS_LOCK, is_disabled
from src.bot_core.json_store import JsonCollection, atomic_write_json
from src.bot_core.plugin_catalog import BUILTIN_PLUGINS, PLUGIN_ALIASES, resolve_plugin_name
from src.command_access import command_allowed, is_admin_command, is_public_help, starts_command
from src.community_plugins import local_plugin_name


_SRC = Path(__file__).resolve().parents[1] / "src"


def _load_functions(relative_path, names, namespace, constants=()):
    """执行目标文件里的实际函数；跳过导入期的配置读取、响应器注册和后台任务。"""
    path = _SRC / relative_path
    tree = ast.parse(path.read_text(encoding="utf-8"))
    nodes = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in names:
            node.decorator_list = []
            nodes.append(node)
        elif isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id in constants for target in node.targets
        ):
            nodes.append(node)
    module = ast.Module(body=nodes, type_ignores=[])
    exec(compile(module, str(path), "exec"), namespace)
    return namespace


def _group_event(text):
    """只构造框架消息模型，不建立 QQ 连接，也不启动 NoneBot。"""
    return GroupMessageEvent.model_validate(dict(
        time=0, self_id=11, post_type="message", message_type="group", sub_type="normal",
        message_id=1, user_id=101, group_id=202, message=text, original_message=text,
        raw_message=text, font=0, sender={},
    ))


class CommandPrefixTests(unittest.IsolatedAsyncioTestCase):
    async def test_leading_whitespace_cannot_skip_ordinary_whitelist(self):
        namespace = _load_functions("plugins/whitelist/__init__.py", {
            "_is_command", "_whitelist_gate",
        }, {
            "MessageEvent": MessageEvent, "starts_command": starts_command, "_COMMAND_START": {"/"},
            "local_plugin_name": local_plugin_name, "is_public_help": is_public_help,
            "is_admin_command": is_admin_command, "command_allowed": command_allowed,
            "_load_config": lambda: {"ai_chat": [999]}, "IgnoredException": IgnoredException,
            "logger": SimpleNamespace(debug=Mock()),
        })
        matcher = SimpleNamespace(plugin_name="ai_chat")
        for text in ("/voice test", " /voice test", "\t/voice test", "\u3000/voice test"):
            with self.subTest(text=text), self.assertRaises(IgnoredException):
                await namespace["_whitelist_gate"](matcher, _group_event(text))
        for call in namespace["logger"].debug.call_args_list:
            self.assertNotIn("voice test", str(call))
        # 非命令仍是自然消息，不受普通命令名单影响。
        await namespace["_whitelist_gate"](matcher, _group_event("hello"))

    def test_prefix_matching_respects_empty_start_and_full_tokens(self):
        self.assertTrue(starts_command("普通文字", {""}))
        self.assertFalse(starts_command("普通文字", {""}, ignore_empty=True))
        self.assertFalse(starts_command("!文字", {"!!", "/"}, ignore_empty=True))
        self.assertTrue(starts_command("\u3000!!文字", {"!!", ""}, ignore_empty=True))

    def test_ai_filters_complete_multi_character_prefix(self):
        namespace = _load_functions("plugins/ai_chat/handlers.py", {"_is_slash_command"}, {
            "MessageEvent": MessageEvent, "starts_command": starts_command, "_COMMAND_START": {"/", "!!"},
        })
        is_command = namespace["_is_slash_command"]
        for text in ("/twitter test", " /twitter test", "!!twitter test", "\t!!unknown"):
            with self.subTest(text=text):
                self.assertTrue(is_command(_group_event(text)))
        for text in ("!hello", "hello", " "):
            with self.subTest(text=text):
                self.assertFalse(is_command(_group_event(text)))


class GroupPluginNameTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        directory = Path(self.temp.name)
        plugins = directory / "plugins"
        plugins.mkdir()
        for name in ("group_settings", "twitter_monitor", "_repeat_machine", "oopz_monitor"):
            plugin = plugins / name
            plugin.mkdir()
            (plugin / "__init__.py").write_text("", encoding="utf-8")
        self.ns = _load_functions("plugins/group_settings/config.py", {
            "_group_key", "_ensure_group", "get_group_settings", "is_plugin_disabled",
            "_resolve_plugin_name", "_save", "_set_plugin_enabled", "disable_plugin", "enable_plugin",
        }, {
            "_PLUGINS_DIR": plugins, "DATA_FILE": directory / "settings.json",
            "_data": {"groups": {}}, "atomic_write_json": atomic_write_json,
            "_collection": JsonCollection("groups", dict),
            "BUILTIN_PLUGINS": BUILTIN_PLUGINS, "PLUGIN_ALIASES": PLUGIN_ALIASES,
            "resolve_plugin_name": resolve_plugin_name, "SETTINGS_LOCK": SETTINGS_LOCK, "deepcopy": deepcopy,
            "is_disabled": is_disabled, "PROTECTED_PLUGINS": PROTECTED_PLUGINS,
            "OPT_IN_PLUGINS": OPT_IN_PLUGINS,
            "_sync_antirecall": lambda *_args, **_kwargs: None,
        }, constants={"RENAMED_PLUGINS", "_BUILTIN_PLUGINS"})
        self.save = Mock(wraps=self.ns["_save"])
        self.ns["_save"] = self.save

    def test_unknown_names_do_not_change_memory_or_write_file(self):
        for operation in ("disable_plugin", "enable_plugin"):
            for name in ("twitter", "推特", "missing", "../twitter_monitor"):
                with self.subTest(operation=operation, name=name):
                    result = self.ns[operation](202, name)
                    self.assertIn("未找到插件", result)
                    self.assertIn("twitter_monitor", result)
        self.assertEqual(self.ns["_data"], {"groups": {}})
        self.save.assert_not_called()
        self.assertFalse(self.ns["DATA_FILE"].exists())

    def test_disabled_directory_prefix_uses_real_logical_name(self):
        result = self.ns["disable_plugin"](202, "_repeat_machine")
        self.assertIn("关闭「repeat_machine」", result)
        self.assertTrue(self.ns["is_plugin_disabled"](202, "repeat_machine"))
        stored = json.loads(self.ns["DATA_FILE"].read_text(encoding="utf-8"))
        self.assertEqual(stored["groups"]["group_202"]["disabled_plugins"], ["repeat_machine"])
        self.ns["enable_plugin"](202, "_repeat_machine")
        self.assertFalse(self.ns["is_plugin_disabled"](202, "repeat_machine"))
        self.assertEqual(self.save.call_count, 2)

    def test_existing_renamed_plugins_share_one_setting(self):
        self.ns["disable_plugin"](202, "oopz_voice_push")
        self.assertTrue(self.ns["is_plugin_disabled"](202, "oopz_monitor"))
        self.ns["enable_plugin"](202, "oopz_monitor")
        self.assertFalse(self.ns["is_plugin_disabled"](202, "oopz_monitor"))

    def test_declared_builtin_echo_can_be_disabled_and_enabled(self):
        self.assertFalse((self.ns["_PLUGINS_DIR"] / "echo").exists())
        self.assertIn("关闭「echo」", self.ns["disable_plugin"](202, "echo"))
        self.assertTrue(self.ns["is_plugin_disabled"](202, "echo"))
        stored = json.loads(self.ns["DATA_FILE"].read_text(encoding="utf-8"))
        self.assertEqual(stored["groups"]["group_202"]["disabled_plugins"], ["echo"])
        self.assertIn("开启「echo」", self.ns["enable_plugin"](202, "echo"))
        self.assertFalse(self.ns["is_plugin_disabled"](202, "echo"))
        stored = json.loads(self.ns["DATA_FILE"].read_text(encoding="utf-8"))
        self.assertEqual(stored["groups"]["group_202"]["disabled_plugins"], [])
        self.assertEqual(self.save.call_count, 2)

    def test_prefix_cannot_bypass_protected_plugin(self):
        result = self.ns["disable_plugin"](202, "_group_settings")
        self.assertIn("不能关闭", result)
        self.save.assert_not_called()
        self.assertEqual(self.ns["_data"], {"groups": {}})


if __name__ == "__main__":
    unittest.main()
