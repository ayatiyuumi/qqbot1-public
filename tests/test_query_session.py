"""共享查询和推送使用合成事件、临时文件和假连接。"""

from datetime import date, datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from nonebot.adapters.onebot.v11 import Bot
from nonebot.exception import FinishedException

from src.bot_core import query_session
from src.bot_core.beijing_time import beijing_today
from src.bot_core.json_store import atomic_write_json, load_json
from src.bot_core.qq_outbound import connected_bot


class QueryTests(unittest.IsolatedAsyncioTestCase):
    async def test_exact_cooldown_count_and_first_request(self):
        matcher = SimpleNamespace(finish=AsyncMock(side_effect=FinishedException))
        with patch.object(query_session.time, "time", return_value=2.0):
            self.assertEqual(await query_session.check_cooldown(matcher, "k", {}, 8, "天气"), 2.0)
            with self.assertRaises(FinishedException):
                await query_session.check_cooldown(matcher, "k", {"k": 2.0}, 8, "天气")
            self.assertIn("8 秒", matcher.finish.await_args.args[0])

    def test_session_scope(self):
        key = query_session.session_key
        self.assertEqual(key(SimpleNamespace(user_id=1)), "user:1")
        self.assertEqual(key(SimpleNamespace(user_id=1, group_id=1)), "group:1")
        self.assertEqual(key(SimpleNamespace(user_id=2, group_id=1)), "group:1")

    async def test_cooldown_does_not_commit_on_behalf_of_command(self):
        matcher = SimpleNamespace(finish=AsyncMock(side_effect=FinishedException))
        last = {"group:1": 100.0}
        with patch.object(query_session.time, "time", return_value=105.5), \
             patch("src.bot_core.interaction_text.cute_reply", side_effect=lambda text, tone: text):
            with self.assertRaises(FinishedException):
                await query_session.check_cooldown(matcher, "group:1", last, 8, "假期")
            matcher.finish.assert_awaited_once_with("假期冷却中，大约 3 秒后再试。")
            self.assertEqual(await query_session.check_cooldown(matcher, "user:1", last, 8, "假期"), 105.5)
            self.assertEqual(await query_session.check_cooldown(matcher, "group:1", {}, 8, "其他"), 105.5)
            self.assertEqual(last, {"group:1": 100.0})

    async def test_card_only_remembers_success_and_handles_disk_failure(self):
        used = {}
        remember = Mock(side_effect=OSError("full"))
        matcher = SimpleNamespace(finish=AsyncMock(side_effect=FinishedException))
        with patch.object(query_session.time, "time", return_value=105.5), \
                patch("src.bot_core.interaction_text.cute_reply", side_effect=lambda text, tone: (text, tone)):
            card = await query_session.CardQuery.start(matcher, "group:1", used, 30, "天气")
            with self.assertRaises(FinishedException):
                await card.finish("未找到", "【天气", remember=remember)
            matcher.finish.assert_awaited_with(("未找到", "error"))
            self.assertFalse(used)
            remember.assert_not_called()
            with self.assertRaises(FinishedException):
                await card.finish("【天气】晴", "【天气", remember=remember)
            matcher.finish.assert_awaited_with(("【天气】晴", "info"))
            remember.assert_called_once_with()
            self.assertEqual(used, {"group:1": 105.5})
            with self.assertRaises(FinishedException):
                await query_session.CardQuery.start(matcher, "group:1", used, 30, "天气")

    async def test_old_response_cannot_replace_a_more_recent_query(self):
        matcher = SimpleNamespace(finish=AsyncMock(side_effect=FinishedException))
        used = {}
        older = query_session.CardQuery(matcher, "group:1", used, 110.0)
        newer = query_session.CardQuery(matcher, "group:1", used, 111.0)
        remembered = []
        for query, name in [(newer, "上海"), (older, "北京")]:
            with self.assertRaises(FinishedException):
                await query.finish("【天气】" + name, "【天气", remember=lambda: remembered.append(name))
        self.assertEqual(remembered, ["上海"])
        self.assertEqual(used["group:1"], 111.0)

    async def test_failed_qq_send_does_not_consume_cooldown_or_remember(self):
        matcher = SimpleNamespace(finish=AsyncMock(side_effect=OSError("QQ offline")))
        used, remember = {}, Mock()
        query = query_session.CardQuery(matcher, "group:1", used, 110.0)
        with self.assertRaises(OSError):
            await query.finish("【油价】结果", "【油价", remember=remember)
        self.assertFalse(used)
        remember.assert_not_called()

    async def test_help_and_invalid_location_do_not_query_the_previous_city(self):
        import nonebot
        from nonebot.adapters.onebot.v11 import Message

        try:
            nonebot.get_driver()
        except ValueError:
            nonebot.init(_env_file=None)
        from src.plugins.oil_price import handlers as oil
        from src.plugins.weather import handlers as weather

        event = SimpleNamespace(user_id=100, group_id=70)
        for module, handler, fetch, previous in (
            (oil, oil.handle_oil, "fetch_card", "get_last_region"),
            (weather, weather.handle_weather, "fetch_weather", "get_last_city"),
        ):
            for raw in ("帮助", "help", "https://example.invalid", "？"):
                matcher = SimpleNamespace(finish=AsyncMock(side_effect=FinishedException))
                with self.subTest(raw=raw, source=fetch), \
                        patch.object(module.config, previous, return_value="北京") as last, \
                        patch.object(module.client, fetch, AsyncMock(return_value="未找到")) as api:
                    with self.assertRaises(FinishedException):
                        await handler(event, matcher, Message(raw))
                    last.assert_not_called()
                    api.assert_not_awaited()
                    self.assertIn(module.usage_text(), matcher.finish.await_args.args[0])

    async def test_help_stays_available_while_query_is_on_cooldown(self):
        import nonebot
        from importlib import import_module
        from nonebot.adapters.onebot.v11 import Message

        try:
            nonebot.get_driver()
        except ValueError:
            nonebot.init(_env_file=None)
        event = SimpleNamespace(user_id=100)
        for name, method, command in (
            ("answer_book", "handle_answer", "答案之书"),
            ("gold_price", "handle_gold", "金价"),
            ("exchange_rate", "handle_exchange", "汇率"),
            ("hot_search", "handle_hot", "热搜"),
            ("hitokoto", "handle_hitokoto", "一言"),
            ("today_history", "handle_history", "历史上的今天"),
            ("translate", "handle_translate", "翻译"),
            ("traffic_limit", "handle_limit", "限行"),
            ("holiday", "handle_holiday", "假期"),
            ("pick_one", "handle_draw", "抽人"),
        ):
            module = import_module(f"src.plugins.{name}.handlers")
            for raw in ("帮助", "？", "--help"):
                matcher = SimpleNamespace(finish=AsyncMock(side_effect=FinishedException))
                extras = {"bot": None} if name == "pick_one" else {}
                with self.subTest(name=name, text=raw), patch.object(module, "_last_used", {"user:100": 100.0}), \
                        patch.object(query_session.time, "time", return_value=101.0):
                    with self.assertRaises(FinishedException):
                        await getattr(module, method)(event=event, matcher=matcher, args=Message(raw), **extras)
                    self.assertIn("/" + command, str(matcher.finish.await_args.args[0]))
                    self.assertEqual(module._last_used, {"user:100": 100.0})

    async def test_local_query_delivery_failure_allows_retry(self):
        import nonebot
        from importlib import import_module
        from nonebot.adapters.onebot.v11 import Message

        try:
            nonebot.get_driver()
        except ValueError:
            nonebot.init(_env_file=None)
        for name, method, raw in (
            ("answer_book", "handle_answer", "今天出门吗"),
            ("traffic_limit", "handle_limit", "明天"),
            ("holiday", "handle_holiday", ""),
            ("pick_one", "handle_draw", "红 蓝"),
            ("pick_one", "handle_draw", "100"),
        ):
            module = import_module(f"src.plugins.{name}.handlers")
            event = SimpleNamespace(user_id=100)
            matcher = SimpleNamespace(finish=AsyncMock(side_effect=OSError("test QQ unavailable")))
            extras = {"bot": None} if name == "pick_one" else {}
            with self.subTest(name=name, raw=raw), patch.object(module, "_last_used", {}):
                with self.assertRaises(OSError):
                    await getattr(module, method)(event=event, matcher=matcher, args=Message(raw), **extras)
                self.assertEqual(module._last_used, {})

    def test_local_and_aware_dates(self):
        self.assertEqual(beijing_today(date(2025, 12, 31)), date(2025, 12, 31))
        self.assertEqual(beijing_today(datetime(2025, 12, 31, 23)), date(2025, 12, 31))
        self.assertEqual(beijing_today(datetime(2025, 12, 31, 16, tzinfo=timezone.utc)), date(2026, 1, 1))

    def test_bot_selection_and_disconnect(self):
        online = Mock(spec=Bot)
        with patch("nonebot.get_bot", return_value=online) as default, patch("nonebot.get_bots") as all_bots:
            self.assertIs(connected_bot(), online)
            all_bots.assert_not_called()
            default.side_effect = ValueError()
            all_bots.return_value = {1: object(), 2: online}
            self.assertIs(connected_bot(), online)
            all_bots.return_value = {}
            self.assertIsNone(connected_bot())


class LastQueryTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "last.json"
        self.store = query_session.LastQuery(self.path, 3)

    def test_legacy_file_capacity_and_restart(self):
        atomic_write_json(self.path, {"v": 1, "last": {str(i): str(i) for i in range(400)}})
        self.store.set("group:1", "  海南三亚 ")
        self.assertEqual(self.store.get("0"), "")
        self.assertEqual(len(load_json(self.path)["last"]), 400)
        self.assertEqual(query_session.LastQuery(self.path, 3).get("group:1"), "海南三")

    def test_recently_reused_entries_survive_eviction(self):
        atomic_write_json(self.path, {"v": 1, "last": {str(i): str(i) for i in range(400)}})
        self.store.set("0", "上海")
        self.store.set("401", "北京")
        self.assertEqual(self.store.get("0"), "上海")
        self.assertEqual(self.store.get("1"), "")
        self.assertEqual(len(load_json(self.path)["last"]), 400)

    def test_bad_locations_are_ignored_without_dropping_unrelated_fields(self):
        atomic_write_json(self.path, {"v": 1, "other": 5, "last": {"0": None, "1": ["bad"]}})
        self.assertEqual(self.store.get("0"), "")
        self.assertEqual(self.store.get("1"), "")
        self.store.set("2", "重庆")
        self.assertEqual(load_json(self.path)["other"], 5)

    def test_failed_read_preserves_file_then_retries(self):
        for invalid in ("{", '{"last":[]}', "null"):
            with self.subTest(invalid=invalid):
                self.path.write_text(invalid, encoding="utf-8")
                self.store.set("new", "上海")
                self.assertEqual(self.path.read_text(encoding="utf-8"), invalid)
        atomic_write_json(self.path, {"v": 1, "last": {"old": "北京"}})
        self.store.set("new", "上海")
        self.assertEqual(load_json(self.path)["last"], {"old": "北京", "new": "上海"})

    def test_failed_save_does_not_publish_new_value(self):
        self.store.set("user:1", "旧")
        with patch.object(query_session, "atomic_write_json", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.store.set("user:1", "新")
        self.assertEqual(self.store.get("user:1"), "旧")
        self.assertEqual(load_json(self.path)["last"], {"user:1": "旧"})
