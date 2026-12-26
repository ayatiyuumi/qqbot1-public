"""帮助菜单的普通/管理权限筛选回归测试。"""

import re
import unittest
from unittest.mock import patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.ai_chat import handlers
from src.command_access import is_public_help


class HelpMenuTests(unittest.TestCase):
    def test_menu_reads_roles_once_but_actual_commands_and_next_menu_refresh(self):
        allowed = {"roles": {"ai_memory": [101], "plugin_manager": [" 101 "]}}
        with (
            patch("src.admin_console.load_json", side_effect=[allowed, {}, OSError(), allowed]) as load,
            patch.object(handlers, "menu_whitelist", return_value=lambda name, user: True),
            patch.object(handlers, "is_plugin_enabled", return_value=True),
        ):
            handlers.build_command_text("101", is_group=True)
            load.assert_not_called()
            visible = handlers.build_command_text("101", is_group=True, admin_only=True)
            self.assertEqual(load.call_count, 1)
            self.assertIn("/clrm ctx", visible)
            self.assertIn("/plugin", visible)
            self.assertFalse(handlers.has_admin_role("101", "plugin_manager"))
            hidden = handlers.build_command_text("101", is_group=True, admin_only=True)
            self.assertNotIn("/plugin", hidden)
            self.assertNotIn("/clrm ctx", hidden)
            self.assertEqual(load.call_count, 3)
            self.assertTrue(handlers.has_admin_role(101, "ai_memory"))

    def test_menu_whitelist_reads_once_and_refreshes_on_next_menu(self):
        with (
            patch("src.command_access.load_config", side_effect=[{"weather": [2]}, {"weather": [1]}]) as load,
            patch.object(handlers, "is_plugin_enabled", return_value=True),
            patch.object(handlers.config, "_MODELS", []),
        ):
            hidden = handlers.build_command_text("1", is_group=True, topic="全部")
            self.assertEqual(load.call_count, 1)
            visible = handlers.build_command_text("1", is_group=True, topic="全部")
            self.assertEqual(load.call_count, 2)
        self.assertNotIn("/天气", hidden)
        self.assertIn("/天气", visible)

    def _render(self, roles: set[str], *, is_group: bool = True, detailed: bool = False, topic: str = "", admin_only: bool = False) -> str:
        with (
            patch.object(handlers, "menu_whitelist", return_value=lambda name, user: True),
            patch.object(handlers, "is_plugin_enabled", return_value=True),
            patch("src.admin_console.load_json", return_value={"roles": {role: [10001] for role in roles}}),
            patch.object(handlers, "admin_command_name", return_value="adm"),
            patch.object(handlers.config, "_MODELS", [{"command": "demo", "label": "🤖 演示"}]),
        ):
            render = handlers.build_command_text if detailed else handlers.build_help_text
            if detailed:
                return render("10001", is_group=is_group, topic=topic, admin_only=admin_only)
            return render("10001", is_group=is_group)

    # 概览保留功能摘要和 /cmd 导航；完整参数由命令菜单展开，避免 /help 变成冗长的指令全集。
    def test_help_is_brief_and_points_to_cmd(self) -> None:
        text = self._render(set())
        self.assertIn("【功能概览】", text)
        self.assertIn("聊天与识图", text)
        self.assertIn("天气", text)
        self.assertIn("油价", text)
        self.assertIn("翻译", text)
        self.assertIn("语录", text)
        self.assertIn("/cmd", text)
        self.assertNotIn("/voice", text)
        self.assertNotIn("/demo", text)
        self.assertNotIn("管理功能", text)
        self.assertIsNone(re.search(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]", text))

    # 概览应明确 /adm cmd 是按获权角色展示的管理菜单，让普通入口与管理入口各自可查。
    def test_help_explains_the_separate_admin_menu(self) -> None:
        text = self._render({"subscriptions", "group_settings"})
        self.assertIn("/adm cmd", text)
        self.assertIn("只查询菜单，不执行操作", text)
        self.assertIn("权限由机器人内部检查", text)
        self.assertIn("末尾加 文字", text)
        self.assertNotIn("/twitter sub", text)
        self.assertNotIn("/group quiet", text)

    # 用受控插件开关与白名单检查分类过滤，无法使用的功能不应在概览中留下可点击的空入口。
    def test_help_hides_unavailable_feature_categories(self) -> None:
        with (
            patch.object(handlers, "menu_whitelist", return_value=lambda name, user: False),
            patch.object(handlers, "is_plugin_enabled", return_value=False),
            patch.object(handlers, "menu_admin_roles", return_value=lambda user, role: False),
        ):
            text = handlers.build_help_text("10001", is_group=True)
        self.assertNotIn("聊天与识图", text)
        self.assertNotIn("图片与创作", text)
        self.assertNotIn("链接解析", text)
        self.assertIn("/cmd", text)

    # 普通 /cmd 只列普通入口，不因某个插件同时有管理功能而泄露其管理命令到普通菜单。
    def test_regular_user_cmd_only_lists_ordinary_commands(self) -> None:
        text = self._render(set(), detailed=True)
        self.assertIn("/demo 消息", text)
        self.assertIn("/help：查看图片功能概览", text)
        self.assertIn("/人设：查看当前人设", text)
        self.assertIn("【普通命令】", text)
        self.assertIn("/adm cmd", text)
        for management in ("/twitter sub", "/clrm ctx", "/人设 切换", "/plugin 开", "/group quiet"):
            self.assertNotIn(management, text)
        self.assertNotIn("🤖", text)
        self.assertIn("/emojimix 😎 😁", text)

    # 为测试用户只授予部分角色，确认管理菜单只展开对应命令，而非所有管理能力。
    def test_admin_menu_only_lists_granted_roles(self) -> None:
        text = self._render({"subscriptions", "group_settings"}, detailed=True, admin_only=True)
        self.assertIn("/twitter sub", text)
        self.assertIn("/twitter test 博主名 [群号]", text)
        self.assertIn("/bili sub", text)
        self.assertIn("/group switch", text)
        self.assertIn("/group quiet：查看", text)
        self.assertIn("/group quiet 夜间", text)
        self.assertIn("/group quiet cancel", text)
        for other in ("/clrm ctx", "/人设 切换", "/plugin 开", "/voice", "/b站测试", "/adm twitter"):
            self.assertNotIn(other, text)
        # 管理员查看普通菜单时，也不把管理操作混入普通清单。
        ordinary = self._render({"subscriptions", "group_settings"}, detailed=True)
        self.assertNotIn("/twitter sub", ordinary)

    # 私聊缺少群事件上下文；菜单应隐藏仅群聊入口，避免展示当前会话无法执行的写法。
    def test_group_commands_hidden_in_private_chat(self) -> None:
        text = self._render({"group_settings"}, is_group=False, detailed=True, admin_only=True)
        self.assertIn("/group switch", text)
        self.assertNotIn("/group quiet", text)
        ordinary = self._render({"group_settings"}, is_group=False, detailed=True)
        self.assertNotIn("/本群设置", ordinary)

    def test_group_only_persona_hidden_in_private_admin_menu(self) -> None:
        text = self._render({"ai_memory"}, is_group=False, detailed=True, admin_only=True)
        self.assertNotIn("/人设 本群", text)
        self.assertIn("/人设 切换", text)
        self.assertIn("/人设 全局", text)
        group = self._render({"ai_memory"}, is_group=True, detailed=True, admin_only=True)
        self.assertIn("/人设 本群", group)

    def test_community_group_admin_and_superuser_are_not_custom_roles(self) -> None:
        with (
            patch.object(handlers, "menu_whitelist", return_value=lambda name, user: True),
            patch.object(handlers, "is_plugin_enabled", return_value=True),
            patch.object(handlers, "menu_admin_roles", return_value=lambda user, role: True),
            patch.object(handlers, "_is_superuser", return_value=False),
        ):
            normal = handlers.build_command_text("101", is_group=True, admin_only=True)
            self.assertNotIn("设置原神签", normal)
            self.assertNotIn("开启群聊转发", normal)
            group_admin = handlers.build_command_text("101", is_group=True, admin_only=True, is_group_admin=True)
            self.assertIn("设置原神签", group_admin)
            self.assertNotIn("开启群聊转发", group_admin)

    def test_owner_and_superuser_checks_are_disjoint(self) -> None:
        with (
            patch.object(handlers, "menu_whitelist", return_value=lambda name, user: True),
            patch.object(handlers, "is_plugin_enabled", return_value=True),
            patch.object(handlers, "menu_admin_roles", return_value=lambda user, role: False),
            patch.object(handlers, "_is_superuser", side_effect=lambda uid: uid == "202"),
            patch.object(handlers.chatgpt_plus, "configured_owner", return_value="101"),
            patch.object(handlers.config, "_MODELS", []),
        ):
            owner = handlers.build_command_text("101", is_group=False)
            self.assertIn("/收 [文字", owner)
            self.assertIn("/gpt 问题", owner)
            self.assertNotIn("/收 [文字", handlers.build_command_text("101", is_group=True))
            self.assertNotIn("/收 [文字", handlers.build_command_text("202", is_group=False))
            superuser = handlers.build_command_text("202", is_group=False, admin_only=True)
            self.assertIn("/botstatus", superuser)
            self.assertNotIn("/人设 群号", superuser)

    # 普通命令白名单不能取代管理角色；已获管理角色的用户仍能查询对应管理入口。
    def test_plugin_whitelist_does_not_hide_admin_route(self) -> None:
        with (
            patch.object(handlers, "menu_whitelist", return_value=lambda name, user: False),
            patch.object(handlers, "is_plugin_enabled", return_value=True),
            patch.object(handlers, "menu_admin_roles", return_value=lambda user, role: True),
        ):
            ordinary = handlers.build_command_text("10001", is_group=True)
            text = handlers.build_command_text("10001", is_group=True, admin_only=True)
        self.assertNotIn("/voice", ordinary)
        self.assertIn("/help", ordinary)
        self.assertIn("/adm cmd", ordinary)
        self.assertIn("/clrm ctx", text)
        self.assertIn("/人设 切换", text)

    # 有角色也不能显示已禁用插件的操作；菜单筛选要同时考虑运行开关与权限。
    def test_disabled_plugin_hides_its_admin_route(self) -> None:
        with (
            patch.object(handlers, "menu_whitelist", return_value=lambda name, user: True),
            patch.object(handlers, "is_plugin_enabled", side_effect=lambda plugin: plugin != "plugin_manager"),
            patch.object(handlers, "menu_admin_roles", return_value=lambda user, role: True),
        ):
            text = handlers.build_command_text("10001", is_group=True, admin_only=True)
        self.assertNotIn("/plugin", text)

    # 公开帮助标记仅用于帮助响应器，不能让同插件的聊天、清除或语音入口一并绕过白名单。
    def test_help_and_cmd_are_public_matchers_only(self) -> None:
        self.assertTrue(is_public_help(handlers.help_cmd()))
        self.assertTrue(is_public_help(handlers.cmd_cmd()))
        self.assertTrue(is_public_help(handlers.admin_menu_cmd()))
        self.assertFalse(is_public_help(handlers.clear_personal()))
        self.assertFalse(is_public_help(handlers.persona_view()))


if __name__ == "__main__":
    unittest.main()
