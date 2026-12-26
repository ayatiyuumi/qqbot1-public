"""插件目录与两个管理入口的回归：只改临时目录，不加载机器人插件。"""

import importlib.util
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx

from src import command_access
from src.bot_core import plugin_catalog as catalog
from tests.test_message_dashboard import web_module


ROOT = Path(__file__).resolve().parents[1]
dashboard_control = sys.modules[web_module.__package__ + ".plugin_control"]


def make_plugin(root, name):
    """模拟目录入口及一份运行数据，内容都由测试创建。"""
    folder = root / name
    folder.mkdir()
    (folder / "__init__.py").write_text("", encoding="utf-8")
    (folder / "state.json").write_text('{"fixture": true}', encoding="utf-8")
    return folder


def qq_helpers(root):
    """加载真实 QQ 命令模块，仅替换管理路由注册与目录，避免读取生产权限配置。"""
    source = ROOT / "src/plugins/plugin_manager/handlers.py"
    spec = importlib.util.spec_from_file_location("_test_plugin_manager", source)
    module = importlib.util.module_from_spec(spec)
    admin = SimpleNamespace(register_admin_route=Mock(), has_admin_role=Mock(return_value=False))
    with patch.dict(sys.modules, {"src.admin_console": admin}):
        spec.loader.exec_module(module)
    module.PLUGINS_DIR = root
    admin.register_admin_route.assert_called_once_with("plugin", "plugin_manager", module._admin_manage)
    return module


class PluginCatalogTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_discovery_only_counts_first_level_plugin_entries(self):
        make_plugin(self.root, "alpha")
        make_plugin(self.root, "_beta")
        data = self.root / "data"
        data.mkdir()
        make_plugin(data, "nested")
        (self.root / "__pycache__").mkdir()
        items = catalog.iter_plugin_dirs(self.root)
        self.assertEqual([(item.name, item.enabled) for item in items], [("beta", False), ("alpha", True)])
        self.assertEqual({item.path.parent for item in items}, {self.root})

    def test_prefix_and_legacy_names_resolve_to_installed_plugin(self):
        make_plugin(self.root, "_oopz_monitor")
        for name in ("oopz_monitor", "_oopz_monitor", "oopz_voice_push", " _oopz_voice_push "):
            self.assertEqual(catalog.resolve_plugin_name(name, self.root), "oopz_monitor")
            self.assertFalse(catalog.plugin_directory_enabled(name, self.root))

    def test_live_directory_checks_avoid_rechecking_active_entry_or_caching_a_switch(self):
        make_plugin(self.root, "alpha")
        check = Path.is_file
        with patch.object(Path, "is_file", autospec=True, side_effect=check) as entry:
            self.assertTrue(catalog.plugin_directory_enabled("alpha", self.root))
            entry.assert_called_once_with(self.root / "alpha" / "__init__.py")
        catalog.set_plugin_directory_enabled("alpha", False, self.root)
        self.assertFalse(catalog.plugin_directory_enabled("alpha", self.root))
        self.assertEqual(catalog.resolve_plugin_name("alpha", self.root), "alpha")
        make_plugin(self.root, "alpha")
        self.assertTrue(catalog.plugin_directory_enabled("alpha", self.root))

    def test_non_plugin_files_and_invalid_names_have_no_directory_state(self):
        (self.root / "plain").write_text("data", encoding="utf-8")
        for name in ("plain", "../alpha", "__alpha", "missing"):
            with self.subTest(name=name):
                self.assertIsNone(catalog.plugin_directory_enabled(name, self.root))

    def test_builtin_is_only_accepted_when_caller_explicitly_allows_it(self):
        self.assertIsNone(catalog.resolve_plugin_name("echo", self.root))
        self.assertEqual(catalog.resolve_plugin_name("echo", self.root, builtin_plugins=catalog.BUILTIN_PLUGINS), "echo")
        self.assertIsNone(catalog.resolve_plugin_name("missing", self.root, builtin_plugins=catalog.BUILTIN_PLUGINS))
        with self.assertRaises(LookupError):
            catalog.set_plugin_directory_enabled("echo", False, self.root)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_round_trip_moves_entry_and_runtime_data_together(self):
        original = make_plugin(self.root, "alpha")
        state = (original / "state.json").read_bytes()
        self.assertTrue(catalog.set_plugin_directory_enabled("alpha", False, self.root))
        self.assertFalse(original.exists())
        self.assertEqual((self.root / "_alpha/state.json").read_bytes(), state)
        self.assertTrue(catalog.set_plugin_directory_enabled("_alpha", True, self.root))
        self.assertEqual((original / "state.json").read_bytes(), state)
        self.assertEqual([item.name for item in self.root.iterdir()], ["alpha"])

    def test_repeated_requests_do_not_rename_again(self):
        make_plugin(self.root, "alpha")
        with patch.object(Path, "rename") as rename:
            self.assertFalse(catalog.set_plugin_directory_enabled("alpha", True, self.root))
        rename.assert_not_called()
        catalog.set_plugin_directory_enabled("alpha", False, self.root)
        self.assertFalse(catalog.set_plugin_directory_enabled("alpha", False, self.root))

    def test_invalid_names_cannot_move_any_directory(self):
        make_plugin(self.root, "alpha")
        for name in ("", ".", "..", "../alpha", "alpha/child", "alpha\\child", "C:alpha",
                     "__alpha", "alpha beta", "a" * 65):
            with self.subTest(name=name), self.assertRaises(ValueError):
                catalog.set_plugin_directory_enabled(name, False, self.root)
        self.assertEqual([item.name for item in self.root.iterdir()], ["alpha"])

    def test_folder_without_plugin_entry_cannot_be_toggled(self):
        (self.root / "data").mkdir()
        with self.assertRaises(LookupError):
            catalog.set_plugin_directory_enabled("data", False, self.root)
        self.assertTrue((self.root / "data").is_dir())
        self.assertFalse((self.root / "_data").exists())

    def test_duplicate_state_directories_are_not_overwritten(self):
        make_plugin(self.root, "alpha")
        make_plugin(self.root, "_alpha")
        for enabled in (True, False):
            with self.assertRaisesRegex(ValueError, "同时存在"):
                catalog.set_plugin_directory_enabled("alpha", enabled, self.root)
        self.assertTrue((self.root / "alpha/state.json").exists())
        self.assertTrue((self.root / "_alpha/state.json").exists())

    def test_target_occupied_by_plain_file_is_preserved(self):
        make_plugin(self.root, "alpha")
        target = self.root / "_alpha"
        target.write_text("other file", encoding="utf-8")
        with self.assertRaises((ValueError, FileExistsError)):
            catalog.set_plugin_directory_enabled("alpha", False, self.root)
        self.assertEqual(target.read_text(encoding="utf-8"), "other file")
        self.assertTrue((self.root / "alpha/__init__.py").exists())

    def test_protection_applies_after_name_normalization(self):
        make_plugin(self.root, "oopz_monitor")
        for name in ("oopz_monitor", "_oopz_monitor", "oopz_voice_push"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                catalog.set_plugin_directory_enabled(name, False, self.root, protected={"oopz_monitor"})
        self.assertTrue((self.root / "oopz_monitor").is_dir())

    def test_disk_failure_leaves_the_original_plugin_in_place(self):
        make_plugin(self.root, "alpha")
        with patch.object(Path, "rename", side_effect=PermissionError("fixture")), self.assertRaises(OSError):
            catalog.set_plugin_directory_enabled("alpha", False, self.root)
        self.assertTrue((self.root / "alpha/state.json").exists())
        self.assertFalse((self.root / "_alpha").exists())

    def test_concurrent_enable_requests_keep_one_complete_directory(self):
        make_plugin(self.root, "_alpha")
        with ThreadPoolExecutor(max_workers=8) as executor:
            results = list(executor.map(lambda _: catalog.set_plugin_directory_enabled("alpha", True, self.root), range(8)))
        self.assertEqual(sum(results), 1)
        self.assertEqual([item.name for item in self.root.iterdir()], ["alpha"])
        self.assertTrue((self.root / "alpha/state.json").exists())

    def test_help_keeps_builtin_visibility_and_uses_shared_disabled_state(self):
        make_plugin(self.root, "_alpha")
        with patch.object(command_access, "_PLUGINS_DIR", self.root):
            self.assertFalse(command_access.is_plugin_enabled("alpha"))
            self.assertTrue(command_access.is_plugin_enabled("echo"))
            catalog.set_plugin_directory_enabled("alpha", True, self.root)
            self.assertTrue(command_access.is_plugin_enabled("alpha"))

    def test_qq_and_dashboard_labels_keep_stable_ids_and_unknown_plugins(self):
        make_plugin(self.root, "_weather")
        make_plugin(self.root, "extra")
        qq = qq_helpers(self.root)
        self.assertIn("天气查询（weather）：关闭", qq._render_list())
        self.assertIn("extra：开启", qq._render_list())
        items = {row["name"]: row for row in dashboard_control.list_plugins(self.root)}
        self.assertEqual(items["weather"]["label"], "天气查询（weather）")
        self.assertEqual(items["extra"]["label"], "extra")
        self.assertFalse(items["weather"]["enabled"])
        self.assertIn("已开启", qq._toggle("weather", True))
        self.assertTrue((self.root / "weather/state.json").is_file())

    def test_qq_and_dashboard_share_state_but_keep_their_protection_ranges(self):
        make_plugin(self.root, "alpha")
        make_plugin(self.root, "message_dashboard")
        qq = qq_helpers(self.root)
        self.assertIn("已关闭", qq._toggle("alpha", False))
        items = dashboard_control.list_plugins(self.root)
        self.assertFalse(next(item["enabled"] for item in items if item["name"] == "alpha"))
        self.assertTrue(dashboard_control.set_global_plugin("alpha", True, self.root)["changed"])
        self.assertIn(("alpha", True), qq._list_plugins())
        # QQ 仍然只保护自身，监控台额外保护自己的管理/监控入口。
        with self.assertRaises(ValueError):
            dashboard_control.set_global_plugin("message_dashboard", False, self.root)
        self.assertIn("已关闭", qq._toggle("message_dashboard", False))
        self.assertIn("不能关闭", qq._toggle("_plugin_manager", False))

    def test_bulk_action_with_extra_names_never_changes_any_plugin(self):
        for name in ("alpha", "_beta", "plugin_manager"):
            make_plugin(self.root, name)
        qq = qq_helpers(self.root)
        before = qq._list_plugins()
        for action in ("全部关 alpha", "全部开 beta", "alloff alpha beta", "全关 除了 alpha"):
            with self.subTest(action=action):
                text, kind = qq._switch_reply(action)
                self.assertEqual(kind, "usage")
                self.assertIn("插件名", text)
                self.assertEqual(qq._list_plugins(), before)
        self.assertIn("已经开启", qq._switch_reply("开 plugin_manager")[0])
        self.assertIn("不能关闭", qq._switch_reply("关 plugin_manager")[0])

    def test_bulk_changes_preserve_management_and_only_target_actual_plugins(self):
        for name in ("alpha", "beta", "_gamma", "plugin_manager"):
            make_plugin(self.root, name)
        qq = qq_helpers(self.root)
        text, kind = qq._switch_reply("alloff")
        self.assertEqual(kind, "info")
        self.assertIn("已关闭「alpha」", text)
        self.assertNotIn("gamma", text)
        self.assertEqual(dict(qq._list_plugins()), {"alpha": False, "beta": False, "gamma": False, "plugin_manager": True})
        self.assertIn("已经是全部关闭", qq._switch_reply("全部关")[0])
        qq._switch_reply("开 alpha gamma")
        self.assertEqual(dict(qq._list_plugins()), {"alpha": True, "beta": False, "gamma": True, "plugin_manager": True})
        qq._switch_reply("全开")
        self.assertTrue(all(enabled for _, enabled in qq._list_plugins()))
        self.assertEqual(qq._switch_reply("enable")[1], "usage")

    def test_directory_error_does_not_publish_local_path(self):
        qq = qq_helpers(self.root)
        with patch.object(qq, "set_plugin_directory_enabled", side_effect=PermissionError("/local/file")):
            text = qq._toggle("alpha", False)
        self.assertIn("失败", text)
        self.assertNotIn("/local/file", text)

    def test_shared_catalog_import_has_no_plugin_or_framework_side_effect(self):
        code = (
            "import sys; from src.bot_core import plugin_catalog; "
            "assert 'nonebot' not in sys.modules; "
            "assert not any(name.startswith('src.plugins') for name in sys.modules)"
        )
        result = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)


class PluginSwitchPermissionTests(unittest.IsolatedAsyncioTestCase):
    async def test_denied_command_never_touches_directories(self):
        with tempfile.TemporaryDirectory() as folder:
            qq = qq_helpers(Path(folder))
            matcher = SimpleNamespace(finish=AsyncMock())
            with patch.object(qq, "_switch_reply") as switch:
                await qq.handle_switch(SimpleNamespace(user_id=123), matcher, qq.Message("全部关"))
            matcher.finish.assert_awaited_once()
            switch.assert_not_called()


class DashboardPluginApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        make_plugin(self.root, "alpha")
        make_plugin(self.root, "message_dashboard")
        # Web 路由调用真实目录适配层，只把默认插件根目录改到临时目录。
        self.root_patch = patch.object(dashboard_control, "PLUGINS_DIR", self.root)
        self.root_patch.start()
        self.addCleanup(self.root_patch.stop)
        app = web_module.create_dashboard_app(object(), token="fixture-token")
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("192.0.2.8", 12345)),
            base_url="http://bot.example",
        )
        self.addAsyncCleanup(self.client.aclose)
        self.headers = {"Authorization": "Bearer fixture-token", "X-Dashboard-Request": "1"}

    async def test_global_api_checks_authorization_before_any_directory_change(self):
        payload = {"plugin_name": "alpha", "enabled": False}
        denied = await self.client.post("/api/plugins/global", json=payload, headers={"X-Dashboard-Request": "1"})
        self.assertEqual(denied.status_code, 401)
        self.assertTrue((self.root / "alpha").is_dir())
        accepted = await self.client.post("/api/plugins/global", json=payload, headers=self.headers)
        self.assertEqual(accepted.status_code, 200)
        self.assertTrue(accepted.json()["changed"])
        self.assertTrue((self.root / "_alpha/state.json").exists())
        repeated = await self.client.post("/api/plugins/global", json=payload, headers=self.headers)
        self.assertFalse(repeated.json()["changed"])
        listing = await self.client.get("/api/plugins", headers=self.headers)
        self.assertFalse(next(item["enabled"] for item in listing.json()["items"] if item["name"] == "alpha"))

    async def test_protected_unknown_and_path_requests_have_distinct_http_errors(self):
        for name, status in (("message_dashboard", 409), ("missing", 404), ("../alpha", 422)):
            with self.subTest(name=name):
                response = await self.client.post("/api/plugins/global", headers=self.headers,
                                                  json={"plugin_name": name, "enabled": False})
                self.assertEqual(response.status_code, status)
        self.assertTrue((self.root / "alpha/state.json").exists())
        self.assertTrue((self.root / "message_dashboard").is_dir())

    async def test_conflicting_directories_return_conflict_without_moving_data(self):
        make_plugin(self.root, "_alpha")
        response = await self.client.post("/api/plugins/global", headers=self.headers,
                                          json={"plugin_name": "alpha", "enabled": False})
        self.assertEqual(response.status_code, 409)
        self.assertTrue((self.root / "alpha/state.json").exists())
        self.assertTrue((self.root / "_alpha/state.json").exists())
