"""用无配置的临时源码目录核对命令重名，不加载插件或读取模型密钥。"""

import json
from pathlib import Path
import tempfile
import unittest

from scripts.check_command_catalog import check_name_collisions, inspect_registrations


class CommandCollisionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="command-names-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        (self.root / "src/plugins").mkdir(parents=True)

    def plugin(self, name):
        directory = self.root / "src/plugins" / name
        directory.mkdir()
        (directory / "__init__.py").write_text("", encoding="utf-8")

    def configure(self, value):
        (self.root / "src/command_names.json").write_text(
            json.dumps(value, ensure_ascii=False), encoding="utf-8")

    # 两个插件各自的清单都正确，仍可能争用相同的别名。
    def test_alias_cannot_shadow_another_plugins_primary_name(self):
        self.plugin("first")
        self.plugin("second")
        found = {"first": {"lookup": ({"search"}, "")},
                 "second": {"search": (set(), "")}}
        errors = check_name_collisions(found, self.root)
        self.assertEqual(len(errors), 1)
        self.assertIn("/search", errors[0])
        self.assertIn("first/lookup", errors[0])
        self.assertIn("second/search", errors[0])

    def test_alias_cannot_shadow_another_command_in_same_plugin(self):
        self.plugin("first")
        errors = check_name_collisions({"first": {
            "one": ({"two"}, ""), "two": (set(), "")}}, self.root)
        self.assertTrue(any("/two" in error for error in errors))

    # 管理操作用根名注册响应器；普通入口占用这个根名会竞争匹配或权限。
    def test_ordinary_name_cannot_shadow_management_root(self):
        self.plugin("first")
        self.plugin("second")
        found = {"first": {"twitter test": (set(), "subscriptions")},
                 "second": {"list": ({"twitter"}, "")}}
        self.assertTrue(any("/twitter" in error for error in check_name_collisions(found, self.root)))

    def test_distinct_management_subroutes_can_share_a_root(self):
        self.plugin("first")
        self.plugin("second")
        found = {"first": {"group quiet": (set(), "group_settings")},
                 "second": {"group switch": (set(), "group_settings")}}
        self.assertEqual(check_name_collisions(found, self.root), [])
        found["second"]["group quiet"] = (set(), "group_settings")
        self.assertTrue(any("管理路由冲突 /group quiet" in error
                            for error in check_name_collisions(found, self.root)))

    # /人设 查看与 /人设 切换 共用根名，和 /clrm 一样走分流而不是重名冲突。
    def test_persona_view_and_admin_share_the_intended_root(self):
        self.plugin("ai_chat")
        found = {"ai_chat": {
            "人设": ({"persona"}, ""),
            "人设 切换": (set(), "ai_memory"),
            "人设 全局": (set(), "ai_memory"),
            "人设 本群": (set(), "ai_memory"),
        }}
        self.assertEqual(check_name_collisions(found, self.root), [])

    # /clrm me 与 /clrm ctx 的共用根名有专门分流，改主名但保留 clrm 别名也合法。
    def test_clear_personal_and_admin_share_only_the_intended_root(self):
        self.plugin("ai_chat")
        found = {"ai_chat": {"{clear}": (None, ""), "{admin}": (None, ""),
                             "clrm": (set(), "ai_memory")}}
        self.assertEqual(check_name_collisions(found, self.root), [])
        self.configure({"ai_chat.clear_personal": {"name": "clear", "aliases": ["clrm"]}})
        self.assertEqual(check_name_collisions(found, self.root), [])
        self.configure({"admin.root": {"name": "clrm"}})
        self.assertTrue(any("/clrm" in error for error in check_name_collisions(found, self.root)))

    def test_public_rename_configuration_is_part_of_the_namespace(self):
        self.plugin("ai_chat")
        found = {"ai_chat": {"{admin}": (None, ""), "cmd": (set(), "")}}
        self.configure({"admin.root": {"name": "管理", "aliases": ["/cmd"]}})
        self.assertTrue(any("/cmd" in error for error in check_name_collisions(found, self.root)))

    def test_disabled_plugin_has_no_active_command_collision(self):
        self.plugin("first")
        self.plugin("_second")
        found = {"first": {"status": (set(), "")}, "second": {"status": (set(), "")}}
        self.assertEqual(check_name_collisions(found, self.root), [])
        self.plugin("second")
        self.assertTrue(any("/status" in error for error in check_name_collisions(found, self.root)))

    def test_builtin_and_community_names_are_reserved_without_reading_dependencies(self):
        self.plugin("first")
        self.plugin("emojimix")
        found = {"first": {"echo": (set(), ""), "emojimix": (set(), "")}, "emojimix": {}}
        errors = check_name_collisions(found, self.root)
        self.assertTrue(any("/echo" in error for error in errors))
        self.assertTrue(any("/emojimix" in error for error in errors))

    # 不读取 models.json；使用公开命令名也能复现模型命令和普通入口的碰撞。
    def test_model_names_are_checked_for_duplicates_and_reserved_names(self):
        self.plugin("ai_chat")
        found = {"ai_chat": {"cmd": (set(), "")}}
        errors = check_name_collisions(found, self.root, model_commands=("cmd", "demo", "demo"))
        self.assertTrue(any("/cmd" in error for error in errors))
        self.assertTrue(any("/demo" in error for error in errors))
        self.assertTrue(any("命令名无效" in error for error in
                            check_name_collisions(found, self.root, model_commands=("/demo", "two words"))))

    def test_invalid_public_name_file_is_reported(self):
        self.configure([])
        self.assertTrue(any("必须是对象" in error for error in check_name_collisions({}, self.root)))

    def test_group_persona_route_retains_real_root_and_view_alias(self):
        self.plugin("ai_chat")
        self.plugin("other")
        (self.root / "src/plugins/ai_chat/handlers.py").write_text(
            'on_command("人设", aliases={"persona"})\n'
            'register_admin_route("人设", "ai_memory", change, reuse_registered_command=True)\n',
            encoding="utf-8",
        )
        found, errors = inspect_registrations(self.root)
        self.assertEqual(errors, [])
        self.assertEqual(found["ai_chat"]["人设"], ({"persona"}, ""))
        self.assertEqual(found["ai_chat"]["人设 群号"], (set(), "ai_memory"))
        self.assertEqual(check_name_collisions(found, self.root), [])
        found["other"]["人设"] = (set(), "other_role")
        self.assertTrue(any("管理路由冲突 /人设" in e for e in check_name_collisions(found, self.root)))

    def test_invalid_registrations_report_locations_without_executing(self):
        self.plugin("first")
        path = self.root / "src/plugins/first/handlers.py"
        path.write_text(
            'raise AssertionError("不能导入")\n'
            'on_command([])\n'
            'on_command("有效")\n'
            'on_command("坏别名", aliases="abc")\n'
            'register_admin_route("操作", "", handler)\n'
            'on_command("有效")\n',
            encoding="utf-8",
        )
        found, errors = inspect_registrations(self.root)
        self.assertEqual(found["first"], {"有效": (set(), "")})
        self.assertEqual(len(errors), 4)
        for number in (2, 4, 5, 6):
            self.assertTrue(any(f"handlers.py:{number} " in issue for issue in errors))

    def test_private_export_constants_still_reserve_names(self):
        self.plugin("ai_chat")
        path = self.root / "src/plugins/ai_chat/chat_export.py"
        path.write_text('_CMD = "_test"\n_ALIASES = {"别名"}\non_command(_CMD, aliases=_ALIASES)\n',
                        encoding="utf-8")
        found, errors = inspect_registrations(self.root)
        self.assertEqual(errors, [])
        self.assertEqual(found["ai_chat"]["_test"], ({"别名"}, ""))
        errors = check_name_collisions(found, self.root, model_commands=("_test", "别名"))
        self.assertEqual(len(errors), 2)
        path.write_text('on_command(unknown)\n', encoding="utf-8")
        self.assertTrue(any("未处理的动态入口" in error for error in inspect_registrations(self.root)[1]))

    def test_system_debug_alias_is_reserved_even_when_chat_is_disabled(self):
        self.plugin("_ai_chat")
        self.plugin("other")
        core = self.root / "src/bot_core"
        core.mkdir()
        (core / "debug_commands.py").write_text('on_command("debug", aliases={"调试"})', encoding="utf-8")
        found, errors = inspect_registrations(self.root)
        self.assertEqual(errors, [])
        found["other"]["调试"] = (set(), "")
        self.assertTrue(any("/调试" in error for error in check_name_collisions(found, self.root)))


if __name__ == "__main__":
    unittest.main()
