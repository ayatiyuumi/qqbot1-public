"""本次工具插件审查：隔离状态、磁盘失败、已处理的 @ 与非法时间。

只执行源码函数，不注册响应器，不读取生产 JSON，不访问网络或 QQ。
磁盘检查全部使用临时目录；期望覆盖的是用户可见行为，而不是实现行数。
"""

import ast
import copy
import importlib.util
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import tempfile
import time
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock

from nonebot.adapters.onebot.v11 import (
    Bot, GroupMessageEvent, Message, MessageEvent, MessageSegment, PokeNotifyEvent,
)
from nonebot.matcher import Matcher

from src.bot_core.group_policy import MAX_QUIET_TIME, SETTINGS_LOCK, is_disabled, quiet_at, valid_quiet_time
from src.bot_core.json_store import JsonCollection, atomic_write_json, load_json
from src.bot_core.qq_mentions import addressed_to_bot


PROJECT = Path(__file__).resolve().parents[1]


def functions(relative, *, data=None):
    """保留实际函数，跳过导入时自动读盘和响应器装饰器。"""
    source = PROJECT / "src/plugins" / relative
    module = ModuleType("isolated_utility_functions")
    module.__dict__.update(
        __file__=str(source), time=time, re=re, Path=Path, copy=copy, deepcopy=copy.deepcopy,
        datetime=datetime, timedelta=timedelta, timezone=timezone,
        JsonCollection=JsonCollection, atomic_write_json=atomic_write_json, load_json=load_json,
        addressed_to_bot=addressed_to_bot,
        logger=SimpleNamespace(warning=Mock(), info=Mock(), debug=Mock()),
        MessageEvent=MessageEvent, GroupMessageEvent=GroupMessageEvent,
        Bot=Bot, Matcher=Matcher, Message=Message, CommandArg=lambda: None,
        MessageSegment=MessageSegment, PokeNotifyEvent=PokeNotifyEvent,
        Word=SimpleNamespace, Example=SimpleNamespace,
        DETAIL_PAGE="https://www.mojidict.com/details/",
        _DEBUG=False, _TZ=timezone(timedelta(hours=8)),
        _WEEKDAYS={"周一": 0, "周二": 1, "周三": 2, "周四": 3,
                   "周五": 4, "周六": 5, "周日": 6},
        _DAY_SHIFT={"明天": 1, "后天": 2, "大后天": 3,
                    "明日": 1, "后日": 2, "大后日": 3},
        PAGE_SIZE=15, PROTECTED_PLUGINS={"group_settings", "plugin_manager", "whitelist"},
        OPT_IN_PLUGINS={"antirecall"}, is_disabled=is_disabled, quiet_at=quiet_at,
        SETTINGS_LOCK=SETTINGS_LOCK, MAX_QUIET_TIME=MAX_QUIET_TIME, valid_quiet_time=valid_quiet_time,
        QUIET_WHITELIST_PLUGINS=set(),
        _resolve_plugin_name=lambda name: name,
    )
    nodes = []
    for node in ast.parse(source.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "_collection" for target in node.targets
        ):
            nodes.append(node)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            node.decorator_list = []
            # 此帮助函数本次只测设置的持久化，不做目录解析。
            if node.name != "_resolve_plugin_name":
                nodes.append(node)
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(source), "exec"), module.__dict__)
    if data is not None:
        module._data = data
    return module


def group_event(text, *, to_me=False):
    return GroupMessageEvent.model_validate(dict(
        time=0, self_id=11, post_type="message", message_type="group", sub_type="normal",
        message_id=1, user_id=101, group_id=202, message=text, original_message=text,
        raw_message=text, font=0, sender={}, to_me=to_me,
    ))


class UtilityPersistenceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def prepare(self, plugin, data):
        module = functions(f"{plugin}/config.py", data=copy.deepcopy(data))
        module.DATA_FILE = self.root / f"{plugin}.json"
        atomic_write_json(module.DATA_FILE, module._data)
        return module

    def failed_write_preserves(self, module, operation):
        memory = copy.deepcopy(module._data)
        disk = module.DATA_FILE.read_bytes()
        module.atomic_write_json = Mock(side_effect=OSError("simulated disk full"))
        with self.assertRaises(OSError):
            operation()
        self.assertEqual(module._data, memory)
        self.assertEqual(module.DATA_FILE.read_bytes(), disk)

    def test_bad_collection_cannot_be_overwritten_and_reloading_restores_writes(self):
        for plugin, initial in [("group_knowledge", {"entries": []}), ("_game_party", {"parties": {}})]:
            with self.subTest(plugin=plugin):
                module = self.prepare(plugin, initial)
                load, save = (module._load, module._save) if plugin == "group_knowledge" else (
                    module._load_parties, module._save_parties,
                )
                original = module._data
                for raw in (b"{", b"[]", b'{"other": []}'):
                    module.DATA_FILE.write_bytes(raw)
                    load()
                    with self.assertRaises(OSError):
                        save()
                    self.assertIs(module._data, original)
                    self.assertEqual(module.DATA_FILE.read_bytes(), raw)
                atomic_write_json(module.DATA_FILE, initial)
                load()
                save()
                self.assertEqual(load_json(module.DATA_FILE), initial)

    def test_knowledge_add_failed_write_does_not_create_entry(self):
        module = self.prepare("group_knowledge", {"entries": []})
        self.failed_write_preserves(module, lambda: module.add_entry("group:202", "地址", [], "101"))

    def test_knowledge_remove_failed_write_does_not_delete_entry(self):
        module = self.prepare("group_knowledge", {"entries": [{"id": 1, "scope": "group:202"}]})
        self.failed_write_preserves(module, lambda: module.remove_entry(1, "group:202"))

    def test_knowledge_success_is_saved_and_scope_stays_isolated(self):
        module = self.prepare("group_knowledge", {"entries": []})
        entry = module.add_entry("group:202", "服务器地址", ["服务器"], "101")
        self.assertEqual(json.loads(module.DATA_FILE.read_text(encoding="utf-8")), module._data)
        self.assertEqual(module.search_entries("private:101"), [])
        self.assertFalse(module.remove_entry(entry["id"], "group:303"))
        self.assertEqual(len(module.search_entries("group:202", "地址", ["服务器"])), 1)
        hits = module.match_for_query("group:202", "服务器地址是多少")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["content"], "服务器地址")
        self.assertEqual(module.match_for_query("group:202", "哈哈"), [])

    def test_party_create_failed_write_does_not_create_party(self):
        module = self.prepare("_game_party", {"parties": {}})
        self.failed_write_preserves(module, lambda: module.set_party("202", {"members": ["101"]}))

    def test_party_delete_failed_write_does_not_delete_party(self):
        module = self.prepare("_game_party", {"parties": {"group_202": {"members": ["101"]}}})
        self.failed_write_preserves(module, lambda: module.set_party("202", None))

    def test_party_cleanup_failed_write_preserves_expired_party(self):
        module = self.prepare("_game_party", {"parties": {"group_202": {"expires_ts": 1}}})
        self.failed_write_preserves(module, module.cleanup_expired)

    def test_party_getter_cannot_mutate_persisted_members_before_save(self):
        module = self.prepare("_game_party", {"parties": {"group_202": {"members": ["101"]}}})
        party = module.get_party("202")
        party["members"].append("102")
        self.assertEqual(module._data["parties"]["group_202"]["members"], ["101"])

    def test_expired_party_is_not_joinable_or_blocking_new_creation(self):
        module = self.prepare("_game_party", {"parties": {"group_202": {"expires_ts": 1}}})
        self.assertIsNone(module.get_party("202"))

    def test_group_disable_failed_write_does_not_disable(self):
        module = self.prepare("group_settings", {"groups": {}})
        self.failed_write_preserves(module, lambda: module.disable_plugin("202", "repeat_machine"))

    def test_group_enable_failed_write_does_not_enable(self):
        module = self.prepare("group_settings", {"groups": {"group_202": {
            "disabled_plugins": ["repeat_machine"], "quiet_until": None, "quiet_hours": None}}})
        self.failed_write_preserves(module, lambda: module.enable_plugin("202", "repeat_machine"))

    def test_group_quiet_failed_write_does_not_silence(self):
        module = self.prepare("group_settings", {"groups": {}})
        self.failed_write_preserves(module, lambda: module.set_quiet("202", 60))

    def test_group_settings_success_is_visible_on_disk(self):
        module = self.prepare("group_settings", {"groups": {}})
        module.disable_plugin("202", "repeat_machine")
        self.assertTrue(module.is_plugin_disabled("202", "repeat_machine"))
        self.assertFalse(module.is_plugin_disabled("303", "repeat_machine"))
        module.set_quiet("202", 60)
        self.assertTrue(module.is_quiet("202"))
        self.assertEqual(json.loads(module.DATA_FILE.read_text(encoding="utf-8")), module._data)

    def test_opt_in_plugin_is_off_until_group_enables_it(self):
        module = self.prepare("group_settings", {"groups": {}})
        self.assertTrue(module.is_plugin_disabled("202", "antirecall"))
        self.assertFalse(module.is_plugin_disabled("202", "repeat_machine"))

    def test_quiet_reply_preserves_seconds(self):
        module = self.prepare("group_settings", {"groups": {}})
        self.assertIn("1分钟30秒", module.set_quiet("202", 90))
        self.assertIn("30秒", module.set_quiet("202", 30))


class NaturalMentionTests(unittest.IsolatedAsyncioTestCase):
    def test_knowledge_filters_keep_numeric_terms_in_quick_search(self):
        module = functions("group_knowledge/handlers.py")
        text = "二号 123 服务器 #地址 #开黑"
        self.assertEqual(module._search_filters(text, allow_page=True), (123, "二号 服务器", ["地址", "开黑"]))
        self.assertEqual(module._search_filters(text, allow_page=False), (1, "二号 123 服务器", ["地址", "开黑"]))
        self.assertEqual(module._knowledge_content("  #  123  #测试  服务器 "), ("123 服务器", ["测试"]))

    def test_party_sizes_count_the_creator_and_keep_a_numeric_game_name(self):
        module = functions("_game_party/handlers.py")
        module.config = SimpleNamespace(DEFAULT_MAX_MEMBERS=5)
        for text, expected in [
            ("CS2", ("CS2", 5)), ("CS2 还差2人", ("CS2", 3)), ("游戏 99人", ("游戏", 50)),
            ("游戏 1人", ("游戏", 1)), ("游戏 还差 0 人", ("游戏", 2)),
        ]:
            with self.subTest(text=text):
                self.assertEqual(module._party_size(text), expected)

    async def test_processed_bot_mention_triggers_natural_reminder(self):
        module = functions("reminders/handlers.py")
        module.time_parser = SimpleNamespace(parse_reminder_message=lambda text: {"content": "收菜"})
        self.assertTrue(await module._is_reminder_message(group_event("30分钟后提醒我收菜", to_me=True)))
        self.assertFalse(await module._is_reminder_message(group_event("30分钟后提醒我收菜")))

    async def test_processed_bot_mention_triggers_natural_knowledge(self):
        module = functions("group_knowledge/handlers.py")
        self.assertTrue(await module._is_remember_message(group_event("记住，服务器地址", to_me=True)))
        self.assertFalse(await module._is_remember_message(group_event("记住，服务器地址")))


class UtilityTimeTests(unittest.TestCase):
    def setUp(self):
        # 这是只依赖标准库和时区常量的纯解析器。加载完整源码，让预编译规则也参加测试。
        spec = importlib.util.spec_from_file_location(
            "isolated_reminder_time", PROJECT / "src/plugins/reminders/time_parser.py",
        )
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.module._now = lambda: datetime(2026, 10, 8, 8, 0, tzinfo=timezone(timedelta(hours=8)))

    def test_invalid_explicit_clock_cannot_fall_back_to_nine(self):
        for text in ("明天25点", "明天9点60分", "下周四24点", "明天123点", "明天9点120分", "明天-1点"):
            with self.subTest(text=text):
                self.assertIsNone(self.module.parse_time(text))

    def test_invalid_month_day_cannot_fall_back_to_today(self):
        for text in ("13月8日9点", "0月8日9点", "12月32日9点"):
            with self.subTest(text=text):
                self.assertIsNone(self.module.parse_time(text))

    def test_negative_relative_duration_is_rejected(self):
        self.assertIsNone(self.module.parse_time("-1分钟后"))

    def test_huge_relative_duration_returns_parse_failure(self):
        self.assertIsNone(self.module.parse_time("999999999999999999999天后"))

    def test_leap_day_next_year_does_not_raise(self):
        self.module._now = lambda: datetime(2028, 3, 1, tzinfo=timezone(timedelta(hours=8)))
        # 下一年没有 2 月 29 日，须明确解析失败，不能让命令抛异常。
        self.assertIsNone(self.module.parse_time("2月29日9点"))

    def test_quiet_duration_rejects_negative_zero_and_unparsed_text(self):
        module = functions("group_settings/handlers.py")
        for text in ("-1", "0", "-1分钟", "2小时垃圾", "半小时"):
            with self.subTest(text=text):
                self.assertIsNone(module._parse_duration(text))

    def test_quiet_duration_keeps_all_units(self):
        module = functions("group_settings/handlers.py")
        self.assertEqual(module._parse_duration("1小时30分钟15秒"), 5415)
        self.assertEqual(module._parse_duration("90秒"), 90)
        self.assertEqual(module._parse_duration("2"), 120)


class ExternalBoundaryTests(unittest.IsolatedAsyncioTestCase):
    """使用受控 API 替身检查请求/回执边界，所有动作都留在本机。"""

    class Finished(Exception):
        pass

    class HTTPClient:
        def __init__(self, response):
            self.get = AsyncMock(return_value=response)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    async def test_web_pokemon_reply_finishes_once_and_preserves_data(self):
        module = functions("web_demo/__init__.py")
        response = SimpleNamespace(status_code=200, json=lambda: {
            "name": "pikachu", "types": [{"type": {"name": "electric"}}]})
        client = self.HTTPClient(response)
        module.httpx = SimpleNamespace(AsyncClient=lambda **kwargs: client)
        module.cute_reply = lambda text, tone: text
        matcher = SimpleNamespace(finish=AsyncMock(side_effect=self.Finished))
        with self.assertRaises(self.Finished):
            await module.handle_poke(matcher, Message("25"))
        matcher.finish.assert_awaited_once_with("#25 是 pikachu，属性：electric")
        client.get.assert_awaited_once_with("https://pokeapi.co/api/v2/pokemon/25")

    async def test_web_empty_cat_response_returns_error_text_once(self):
        module = functions("web_demo/__init__.py")
        client = self.HTTPClient(SimpleNamespace(status_code=200, content=b""))
        module.httpx = SimpleNamespace(AsyncClient=lambda **kwargs: client)
        module.cute_reply = lambda text, tone: text
        matcher = SimpleNamespace(finish=AsyncMock(side_effect=self.Finished))
        with self.assertRaises(self.Finished):
            await module.handle_cat(matcher, Message("404"))
        matcher.finish.assert_awaited_once()
        self.assertIn("空的", matcher.finish.await_args.args[0])

    async def test_poke_same_user_cooldown_and_other_group_are_independent(self):
        module = functions("poke_back/__init__.py")
        module._last_poke = {}
        module.COOLDOWN_SECONDS = 30
        module.time = SimpleNamespace(monotonic=lambda: 100)
        bot = SimpleNamespace(call_api=AsyncMock())
        event = SimpleNamespace(group_id=202, user_id=101, is_tome=lambda: True)
        await module.handle_poke(event, bot)
        await module.handle_poke(event, bot)
        bot.call_api.assert_awaited_once_with("send_poke", user_id="101", group_id="202", target_id="101")
        event.group_id = 303
        await module.handle_poke(event, bot)
        self.assertEqual(bot.call_api.await_count, 2)

    async def test_exact_poke_cooldown_removes_only_expired_records(self):
        module = functions("poke_back/__init__.py")
        module._last_poke = {}
        module.COOLDOWN_SECONDS = 30
        module.time = SimpleNamespace(monotonic=Mock(side_effect=[10, 12, 40, 41, 42]))
        self.assertTrue(module._reserve("first"))
        self.assertTrue(module._reserve("second"))
        self.assertTrue(module._reserve("first"))
        self.assertFalse(module._reserve("second"))
        self.assertTrue(module._reserve("third"))
        self.assertEqual(list(module._last_poke), ["first", "third"])

    async def test_web_invalid_path_skips_request_and_error_keeps_details_private(self):
        module = functions("web_demo/__init__.py")
        client = self.HTTPClient(None)
        client.get.side_effect = OSError("private-response")
        module.httpx = SimpleNamespace(AsyncClient=lambda **kwargs: client)
        module.cute_reply = lambda text, tone: text
        matcher = SimpleNamespace(finish=AsyncMock(side_effect=self.Finished))
        with self.assertRaises(self.Finished):
            await module.handle_poke(matcher, Message("../other"))
        client.get.assert_not_awaited()
        with self.assertRaises(self.Finished):
            await module.handle_cat(matcher, Message("503"))
        client.get.assert_awaited_once_with("https://http.cat/503")
        self.assertNotIn("private-response", str(matcher.finish.await_args_list))
        self.assertNotIn("private-response", str(module.logger.warning.call_args_list))

    async def test_poke_failure_still_respects_cooldown(self):
        module = functions("poke_back/__init__.py")
        module._last_poke = {}
        module.COOLDOWN_SECONDS = 30
        module.time = SimpleNamespace(monotonic=lambda: 100)
        bot = SimpleNamespace(call_api=AsyncMock(side_effect=OSError("offline")))
        event = SimpleNamespace(group_id=None, user_id=101, is_tome=lambda: True)
        await module.handle_poke(event, bot)
        await module.handle_poke(event, bot)
        bot.call_api.assert_awaited_once_with("send_poke", user_id="101")

    async def test_moji_public_examples_filter_invalid_private_and_duplicate_rows(self):
        module = functions("moji_dict/client.py")
        examples = module.parse_examples({"result": {"examples": [
            {"isFree": False, "title": "非公开", "trans": "不展示"},
            {"title": "猫がいる。", "trans": "有猫。"},
            {"title": "猫がいる。", "trans": "重复。"},
            {"title": "犬がいる。", "trans": "有狗。"},
            {"title": "鳥がいる。", "trans": "有鸟。"},
        ]}})
        self.assertEqual([item.japanese for item in examples], ["猫がいる。", "犬がいる。"])


if __name__ == "__main__":
    unittest.main()
