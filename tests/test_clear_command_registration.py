"""个人清除改名后，保留 clrm 别名也必须复用前缀；不读取真实命令或模型配置。"""

import ast
from pathlib import Path
import unittest
from unittest.mock import AsyncMock, patch

import nonebot
from nonebot import on_command
from nonebot.adapters.onebot.v11 import Adapter, GroupMessageEvent
from nonebot.rule import TrieRule

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init(_env_file=None)
    nonebot.get_driver().register_adapter(Adapter)

from src import admin_console


class ClearCommandRegistrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_renamed_personal_command_reuses_its_clrm_alias(self):
        """执行真实注册语句；管理入口不能重复注册普通入口已有的 /clrm。"""
        source = Path(__file__).resolve().parents[1] / "src/plugins/ai_chat/handlers.py"
        tree = ast.parse(source.read_text(encoding="utf-8-sig"))
        statements = []
        for node in tree.body:
            if (isinstance(node, ast.Assign)
                    and any(isinstance(target, ast.Name) and target.id == "clear_personal" for target in node.targets)):
                statements.append(node)
            if (isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)
                    and isinstance(node.value.func, ast.Name) and node.value.func.id == "register_admin_route"
                    and node.value.args and isinstance(node.value.args[0], ast.Constant)
                    and node.value.args[0].value == "clrm"):
                statements.append(node)
        self.assertEqual(len(statements), 2)
        created = []

        def ordinary_command(*args, **kwargs):
            matcher = on_command(*args, **kwargs)
            created.append(matcher)
            return matcher

        # 在独立前缀树和路由表里登记两条入口；不导入 AI 插件，因此不读模型密钥/记忆。
        with patch.object(TrieRule, "prefix", type(TrieRule.prefix)()), patch.dict(
            admin_console._routes, {}, clear=True
        ), patch.dict(admin_console._root_matchers, {}, clear=True), patch.object(
            admin_console, "on_command", side_effect=AssertionError("clrm prefix must be reused")
        ):
            namespace = {"on_command": ordinary_command, "register_admin_route": admin_console.register_admin_route,
                         "_CLEAR_PERSONAL_COMMAND": "clear", "_CLEAR_PERSONAL_ALIASES": {"clrm"},
                         "_clear_admin_memory": AsyncMock()}
            try:
                exec(compile(ast.Module(body=statements, type_ignores=[]), str(source), "exec"), namespace)
                root = admin_console._root_matchers["clrm"]
                created.append(root)
                for text, managed in (("/clrm me", False), ("/clrm ctx", True),
                                      ("/clrm group", True), ("/clear me", False)):
                    event = GroupMessageEvent.model_validate(dict(time=0, self_id=11, post_type="message",
                        message_type="group", sub_type="normal", message_id=1, user_id=101, group_id=202,
                        message=text, original_message=text, raw_message=text, font=0, sender={}))
                    state = {}
                    TrieRule.get_value(None, event, state)
                    self.assertTrue(await namespace["clear_personal"].rule(None, event, state), text)
                    self.assertEqual(await root.rule(None, event, state), managed, text)
            finally:
                for matcher in created:
                    matcher.destroy()


if __name__ == "__main__":
    unittest.main()
