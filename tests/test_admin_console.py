"""统一管理员控制台的纯配置回归测试。"""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch
from types import SimpleNamespace

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, GroupMessageEvent, PrivateMessageEvent
from nonebot.exception import FinishedException
from nonebot.rule import TrieRule

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.admin_console import has_admin_role
from src import admin_console


class AdminRoleTests(unittest.TestCase):
    """空名单和异常配置必须保持“默认拒绝”的安全语义。"""

    # 角色配置兼容整数/字符串 QQ 号；同一身份可获权，但无关用户仍拒绝。
    def test_role_accepts_numeric_or_string_qq(self) -> None:
        with patch(
            "src.admin_console.load_json",
            return_value={"roles": {"ai_memory": [10001, "100"]}},
        ):
            self.assertTrue(has_admin_role("10001", "ai_memory"))
            self.assertTrue(has_admin_role(100, "ai_memory"))
            self.assertFalse(has_admin_role(200, "ai_memory"))

    # 空角色名单与配置读取异常都默认拒绝，不能把配置出错变成人人有管理权限。
    def test_empty_or_invalid_role_is_denied(self) -> None:
        with patch(
            "src.admin_console.load_json",
            return_value={"roles": {"ai_memory": []}},
        ):
            self.assertFalse(has_admin_role(10001, "ai_memory"))

        with patch("src.admin_console.load_json", side_effect=OSError("broken file")):
            self.assertFalse(has_admin_role(10001, "ai_memory"))


class DirectAdminRouteTests(unittest.IsolatedAsyncioTestCase):
    # 构造符合 OneBot 模型的群消息，让命令规则经过框架真实解析；不建立真实 QQ 连接。
    def event(self, text):
        return GroupMessageEvent.model_validate(dict(time=0, self_id=11, post_type="message",
            message_type="group", sub_type="normal", message_id=1, user_id=101, group_id=202,
            message=text, original_message=text, raw_message=text, font=0, sender={}))

    # 无角色用户调用直接管理命令时，应得到权限提示，业务处理函数连一次都不能执行。
    async def test_unauthorized_direct_command_never_calls_business_handler(self):
        handler = AsyncMock()
        matcher = SimpleNamespace(finish=AsyncMock())
        with patch.dict(admin_console._routes, {("twitter", "sub"): ("subscriptions", handler)}, clear=True), patch.object(
            admin_console, "has_admin_role", return_value=False
        ):
            await admin_console.dispatch_admin_command("twitter", SimpleNamespace(user_id=101), matcher, "sub @demo 202")
        handler.assert_not_awaited()
        self.assertIn("没有这条命令的管理权限", matcher.finish.await_args.args[0])

    # group quiet 优先于 group；分派器应只交出剩余的 2小时 参数，并校验子路由对应角色。
    async def test_longest_route_gets_only_remaining_arguments(self):
        parent, child = AsyncMock(), AsyncMock()
        event, matcher = SimpleNamespace(user_id=101), SimpleNamespace(finish=AsyncMock())
        with patch.dict(admin_console._routes, {
            ("group",): ("group_settings", parent),
            ("group", "quiet"): ("group_settings", child),
        }, clear=True), patch.object(admin_console, "has_admin_role", return_value=True) as check:
            await admin_console.dispatch_admin_command("group", event, matcher, "QUIET 2小时")
        check.assert_called_once_with(101, "group_settings")
        child.assert_awaited_once_with(event, matcher, "2小时")
        parent.assert_not_awaited()

    async def test_denied_subcommand_cannot_fall_back_to_allowed_parent(self):
        parent, child = AsyncMock(), AsyncMock()
        matcher = SimpleNamespace(finish=AsyncMock())
        routes = {
            ("group",): ("basic", parent),
            ("group", "set", "role"): ("owner", child),
        }
        with patch.dict(admin_console._routes, routes, clear=True), patch.object(
            admin_console, "has_admin_role", side_effect=lambda uid, role: role == "basic"
        ) as check:
            await admin_console.dispatch_admin_command("group", SimpleNamespace(user_id=101), matcher, "SET Role Demo")
        check.assert_called_once_with(101, "owner")
        matcher.finish.assert_awaited_once()
        child.assert_not_awaited()
        parent.assert_not_awaited()

    # 未知操作返回 /adm cmd 的查阅方法，避免让用户把查询菜单误认为执行入口。
    async def test_unknown_operation_returns_menu_instructions(self):
        matcher = SimpleNamespace(finish=AsyncMock())
        with patch.dict(admin_console._routes, {}, clear=True):
            await admin_console.dispatch_admin_command("twitter", SimpleNamespace(user_id=101), matcher, "unknown")
        self.assertIn("/adm cmd", matcher.finish.await_args.args[0])

    # 用真实命令解析核对 /clrm me 与管理清除的分流；额外参数、大小写和普通聊天不能误选管理分支。
    async def test_clrm_personal_and_management_use_different_rules(self):
        from tests.test_ai_chat_help import handlers
        from src.command_access import is_admin_command
        root = admin_console._root_matchers["clrm"]
        self.assertTrue(is_admin_command(root()))
        self.assertFalse(is_admin_command(handlers.clear_personal()))
        # 使用框架真实解析结果，避免测试自己拼一份可能与运行时不一致的状态。
        for text, expected in (("/clrm", False), ("/clrm me", False), ("/clrm ME extra", False),
                               ("/voice hi", False), ("普通聊天", False), ("/clrm ctx", True),
                               ("/clrm group", True), ("/clrm 123456789 202", True)):
            event, state = self.event(text), {}
            TrieRule.get_value(None, event, state)
            self.assertEqual(await root.rule(None, event, state), expected, text)

    # /人设 查看留给普通入口；切换 / 全局 / 本群 / 群号 进入管理权限检查。
    async def test_persona_view_and_management_use_different_rules(self):
        from tests.test_ai_chat_help import handlers
        from src.command_access import is_admin_command
        root = admin_console._root_matchers["人设"]
        self.assertTrue(is_admin_command(root()))
        self.assertFalse(is_admin_command(handlers.persona_view()))
        for text, expected in (("/人设", False), ("/人设 列表", False), ("/人设 当前", False),
                               ("/人设 list", False), ("/persona", False), ("普通聊天", False),
                               ("/人设 切换 千花", True), ("/人设 全局 chika", True),
                               ("/人设 本群 清除", True), ("/人设 20002 锋刃", True)):
            event, state = self.event(text), {}
            TrieRule.get_value(None, event, state)
            self.assertEqual(await root.rule(None, event, state), expected, text)

    async def test_persona_view_and_alias_only_read_the_selected_group(self):
        from src.bot_core import persona
        from tests.test_ai_chat_help import handlers

        event = self.event("/人设")
        async def show(args):
            matcher = SimpleNamespace(finish=AsyncMock(side_effect=FinishedException))
            with self.assertRaises(FinishedException):
                await handlers.handle_persona_view(event, matcher, handlers.Message(args))
            return str(matcher.finish.await_args.args[0])

        with TemporaryDirectory() as temp, patch.object(handlers.config, "_PLUGIN_DIR", Path(temp)):
            plugin = Path(temp)
            folder = plugin / "personas"
            folder.mkdir()
            (folder / "first.txt").write_text("# 名称：甲\n测试甲", encoding="utf-8")
            (folder / "second.txt").write_text("# 名称：乙\n测试乙", encoding="utf-8")
            persona.set_global_persona(plugin, "first")
            persona.set_group_persona(plugin, event.group_id, "second")
            before = persona.load_state(plugin)
            self.assertIn("当前人设：乙（second）", await show("当前"))
            self.assertIn("乙（second）  ← 当前", await show("list"))
            self.assertIn("别名 /persona 只用于查看", await show("切换 first"))
            self.assertEqual(persona.load_state(plugin), before)

    async def test_private_persona_command_changes_only_the_selected_group(self):
        from src.bot_core import persona
        from tests.test_ai_chat_help import handlers

        root = admin_console._root_matchers["人设"]
        target, other = 20002, 202

        async def run(event):
            state = {}
            TrieRule.get_value(None, event, state)
            self.assertTrue(await root.rule(None, event, state))
            matcher = SimpleNamespace(finish=AsyncMock(side_effect=FinishedException))
            with self.assertRaises(FinishedException):
                await root.handlers[0].call(event, matcher, state["_prefix"]["command_arg"])
            return matcher.finish.await_args.args[0]

        def private(user_id, text):
            return PrivateMessageEvent.model_validate(dict(
                time=0, self_id=11, post_type="message", message_type="private", sub_type="friend",
                message_id=1, user_id=user_id, message=text, original_message=text,
                raw_message=text, font=0, sender={"user_id": user_id},
            ))

        with TemporaryDirectory() as temp:
            plugin = Path(temp)
            folder = plugin / "personas"
            folder.mkdir()
            (folder / "zy.txt").write_text("# 名称：纸鸢\n正常人设", encoding="utf-8")
            (folder / "z_fengren.txt").write_text("# 名称：锋刃\n锋刃人设", encoding="utf-8")
            persona.set_global_persona(plugin, "zy")
            persona.set_group_persona(plugin, other, "z_fengren")
            roles = plugin / "roles.json"
            roles.write_text('{"roles":{"ai_memory":[101]}}', encoding="utf-8")
            before = persona.load_state(plugin)
            text = f"/人设 {target} 锋刃"
            with patch.object(handlers.config, "_PLUGIN_DIR", plugin), patch.object(admin_console, "_ROLES_FILE", roles):
                self.assertIn("没有这条命令的管理权限", await run(private(102, text)))
                self.assertIn("请在私聊", await run(self.event(text)))
                self.assertEqual(persona.load_state(plugin), before)
                self.assertIn("私聊用法", await run(private(101, "/人设 0 锋刃")))
                self.assertEqual(persona.load_state(plugin), before)
                self.assertIn(str(target), await run(private(101, text)))
                self.assertEqual(persona.load_state(plugin), {
                    "active": "zy", "groups": {str(other): "z_fengren", str(target): "z_fengren"},
                })
                self.assertIn("跟随全局默认", await run(private(101, f"/人设 {target} 清除")))
                self.assertEqual(persona.load_state(plugin), before)

    # 标记为管理入口的响应器由角色系统判权；个人清除仍须经过 ai_chat 普通白名单。
    async def test_whitelist_allows_marked_admin_but_still_blocks_personal(self):
        from nonebot.exception import IgnoredException
        from src.plugins import whitelist
        from tests.test_ai_chat_help import handlers
        event = self.event("/clrm me")
        with patch.object(whitelist, "local_plugin_name", return_value="ai_chat"), patch.object(
            whitelist, "_load_config", return_value={"ai_chat": [999]}
        ), patch.object(whitelist, "_is_command", return_value=True):
            await whitelist._whitelist_gate(admin_console._root_matchers["clrm"](), event)
            with self.assertRaises(IgnoredException):
                await whitelist._whitelist_gate(handlers.clear_personal(), event)


if __name__ == "__main__":
    unittest.main()
