"""2026-10-08 监控审查：合成平台数据、临时文件及假连接，不登录、不推送。"""

import asyncio
import copy
import importlib
import sys
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import nonebot
from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init(_env_file=None)

from src.bot_core import digest_admin
from src.bot_core.json_store import atomic_write_json
from src.plugins.bilibili_monitor import api as ba, config as bc, forward as bf, handlers as bh
from src.plugins.twitter_monitor import config as xc, handlers as xh, feed as xf
from tests.test_steam_monitor import config as sc, monitor as sm, package as steam_package

sa = importlib.import_module(steam_package.__name__ + ".api")
oopz_package = types.ModuleType("_plugin_audit_oopz")
oopz_package.__path__ = [str(Path(__file__).resolve().parents[1] / "src/plugins/oopz_monitor")]
sys.modules[oopz_package.__name__] = oopz_package
oc = importlib.import_module(oopz_package.__name__ + ".client")


class SubscriptionAuditTests(unittest.IsolatedAsyncioTestCase):
    def group_event(self):
        return GroupMessageEvent.model_validate(dict(
            time=0, self_id=11, post_type="message", message_type="group", sub_type="normal",
            message_id=1, user_id=101, group_id=123, message="测试", original_message="测试",
            raw_message="测试", font=0, sender={},
        ))

    def test_subscription_group_never_falls_back_from_a_bad_target(self):
        event = self.group_event()
        self.assertEqual(bh._target_group(event, ["示例"]), 123)
        self.assertEqual(bh._target_group(event, ["示例", "456"]), 456)
        self.assertIsNone(bh._target_group(event, ["示例", "456", "789"]))
        for target in ("0", "-1", "²", "9" * 5000, "错误", "123abc"):
            with self.subTest(target=target[:20]):
                self.assertIsNone(bh._target_group(event, ["示例", target]))
                self.assertIsNone(xh._name_and_group(event, Message("@sample " + target))[1])
        self.assertEqual(xh._name_and_group(event, Message("名字 有空格 456")), ("名字 有空格", 456))

    async def test_bad_digest_group_does_not_change_settings(self):
        for target in ("0", "-2", "²", "0" * 5000):
            config = Mock()
            config._load_config.return_value = {}
            matcher = SimpleNamespace(finish=AsyncMock(side_effect=RuntimeError("finished")))
            with self.subTest(target=target[:20]), self.assertRaisesRegex(RuntimeError, "finished"):
                await digest_admin.handle_setting(config, "bili", self.group_event(), matcher, "开 " + target)
            config._save_config.assert_not_called()

    async def test_search_result_without_uid_cannot_be_subscribed(self):
        client = AsyncMock()
        client.__aenter__.return_value = client
        for value in (None, "", 0, "abc", -12345):
            response = Mock()
            response.json.return_value = {"code": 0, "data": {"result": [{"mid": value}]}}
            client.get.return_value = response
            with self.subTest(value=value), patch.object(ba.httpx, "AsyncClient", return_value=client):
                uid, error = await ba._resolve_uid("示例名称")
                self.assertIsNone(uid)
                self.assertTrue(error)

    async def test_stale_twitter_feed_cannot_rewind_cursor_or_enqueue_seen_tweets(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            cfg = {"subscriptions": [{"screen_name": "Author", "feed_url": "https://test.invalid/feed", "groups": [1]}],
                   "digest_groups": {"1": False}}
            with patch.object(xc, "DELIVERY_FILE", root / "delivery.json"), \
                 patch.object(xc, "STATE_FILE", root / "state.json"), \
                 patch.object(xc, "_load_config", return_value=cfg), \
                 patch.object(xh.forward, "_get_bot", return_value=Mock()), \
                 patch.object(xh.names, "_remember_name"), \
                 patch.object(xf, "_fetch_feed", AsyncMock()) as fetch:
                atomic_write_json(xc.STATE_FILE, {"last_id": {"Author": "20"}})
                fetch.return_value = [{"status_id": "15", "images": ["https://test.invalid/image"]}]
                await xh._fetch_once()
                self.assertEqual(xc._load_state()["last_id"]["Author"], "20")
                fetch.return_value = [{"status_id": "19", "images": ["https://test.invalid/image"]},
                                      {"status_id": "20", "images": ["https://test.invalid/image"]}]
                await xh._fetch_once()
                self.assertEqual(xc._load_state()["events"], [])
                fetch.return_value = [{"status_id": "21", "images": ["https://test.invalid/image"]}]
                await xh._fetch_once()
                self.assertEqual(xc._load_state()["last_id"]["Author"], "21")
                self.assertEqual([e["item"]["status_id"] for e in xc._load_state()["events"]], ["21"])

    async def test_bili_zero_image_limit_reports_success_after_text_delivery(self):
        bot = Mock(self_id="1", send_group_msg=AsyncMock(), call_api=AsyncMock())
        with patch.object(bf, "_get_bot", return_value=bot), \
             patch.object(bf, "_gs_skip_push", return_value=False), \
             patch.object(bc, "_load_config", return_value={"max_images_per_item": 0}), \
             patch.object(bf, "_download_image", AsyncMock()) as download:
            result = await bf._send_one(123, {"name": "作者"}, {"text": "正文", "images": ["https://test.invalid/image"]})
        self.assertTrue(result)
        bot.send_group_msg.assert_awaited_once()
        bot.call_api.assert_not_awaited()
        download.assert_not_awaited()


class SteamAuditTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        for item in [patch.object(sc, "CACHE_FILE", root / "cache.json"),
                     patch.object(sc, "MONITOR_FILE", root / "monitor.json"),
                     patch.object(sc, "BINDINGS_FILE", root / "bindings.json")]:
            item.start()
            self.addCleanup(item.stop)

    async def test_game_library_refresh_preserves_other_cached_profile_fields(self):
        profile = {"player_summary": {"personaname": "Alice"},
                   "profile_items": {"background_url": "https://test.invalid/bg"},
                   "background": "https://test.invalid/background"}
        sc._save_cache({"s1": copy.deepcopy(profile), "other": {"marker": "keep"}})
        with patch.object(sa, "_get_owned_games_full", AsyncMock(return_value=[])), \
             patch.object(sa, "_computing", {"s1"}):
            await sa._get_game_stats("s1")
        current = sc._load_cache()
        self.assertEqual(current["other"], {"marker": "keep"})
        for key, value in profile.items():
            self.assertEqual(current["s1"].get(key), value)
        self.assertEqual(current["s1"]["games"], [])

    async def test_concurrent_profile_refresh_keeps_other_account_and_same_account_fields(self):
        async def refresh(sid):
            # 网络等待期间另一个任务已经写入资料，返回后不能用旧快照覆盖它。
            sc._save_cache({"s1": {"games": [{"appid": 730}], "updated_at": 10},
                            "other": {"marker": "new"}})
            return {"background_url": "https://test.invalid/bg"}

        with patch.object(sa, "_get_profile_equipped", side_effect=refresh):
            await sa._get_profile_equipped_cached("s1")
        current = sc._load_cache()
        self.assertEqual(current.get("other"), {"marker": "new"})
        self.assertEqual(current["s1"].get("games"), [{"appid": 730}])
        self.assertEqual(current["s1"]["profile_items"]["background_url"], "https://test.invalid/bg")

    async def test_failed_achievement_cache_write_releases_recompute_marker(self):
        sc._save_cache({"s1": {"games": []}})
        with patch.object(sa, "_computing", {"s1"}) as computing, \
             patch.object(sa.asyncio, "sleep", AsyncMock()), \
             patch.object(sa, "_compute_achievements_summary", AsyncMock(return_value={"total": 1})), \
             patch.object(sc, "_save_cache", side_effect=OSError("test disk failure")):
            try:
                await sa._compute_and_cache_achievements("s1", [])
            except OSError:
                pass
            self.assertNotIn("s1", computing)

    async def test_cancelled_achievement_wait_releases_recompute_marker(self):
        entered = asyncio.Event()

        async def waiting(*args):
            entered.set()
            await asyncio.Event().wait()

        with patch.object(sa, "_computing", {"s1"}) as computing, \
             patch.object(sa.asyncio, "sleep", side_effect=waiting):
            task = asyncio.create_task(sa._compute_and_cache_achievements("s1", []))
            await asyncio.wait_for(entered.wait(), 1)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertNotIn("s1", computing)

    async def test_stalled_qq_target_times_out_and_other_group_still_receives(self):
        bindings = {"11": {"steamid": "s1", "group_id": 1, "token": "one"},
                    "22": {"steamid": "s1", "group_id": 2, "token": "two"}}
        sc._save_bindings(bindings)
        journal = {"version": 1, "players": {}, "events": [], "owned_games": {}}
        import time
        sm._append_event(journal, "s1", [{"text": "结束游戏"}], sm.targets_for(bindings, "s1"), time.time())
        sc._save_monitor(journal)
        received = []

        async def send(**kwargs):
            if kwargs["group_id"] == 1:
                await asyncio.Event().wait()
            received.append(kwargs["group_id"])

        bot = Mock(send_group_msg=AsyncMock(side_effect=send))
        with patch.object(sm, "SEND_TIMEOUT_SECONDS", .01), \
             patch.object(sm, "_delivery_lock", asyncio.Lock()), \
             patch.object(sm, "should_skip_push", return_value=False), \
             patch.object(sm.asyncio, "sleep", AsyncMock()):
            await asyncio.wait_for(sm.drain_events(bot), .5)
            # 超时没有明确的失败回执。第二轮也不得补发可能已经送达的通知。
            await asyncio.wait_for(sm.drain_events(bot), .5)
        self.assertEqual(received, [2])
        self.assertEqual([item.kwargs["group_id"] for item in bot.send_group_msg.await_args_list], [1, 2])
        self.assertEqual(sc._load_monitor()["events"], [])


class OopzAuditTests(unittest.IsolatedAsyncioTestCase):
    async def test_ready_subscribes_to_explicit_areas_even_if_lookup_fails(self):
        bot = Mock()
        bot.areas.get_joined_areas = AsyncMock(side_effect=OSError("offline"))
        bot.ws.send_subscribe_area_events = AsyncMock()
        with patch.object(oc.health, "service_state") as status:
            await oc._subscribe_areas(bot, ["20"])
            bot.ws.send_subscribe_area_events.assert_awaited_once_with(["20"])
            status.assert_called_with("oopz_monitor", "subscribed", subscribed_areas=1)
            await oc._subscribe_areas(bot, [])
            bot.ws.send_subscribe_area_events.assert_awaited_once()
            status.assert_called_with("oopz_monitor", "subscription_failed", error_type="OSError")

    async def test_ready_refreshes_names_and_sends_only_one_subscription(self):
        bot = Mock()
        areas = [types.SimpleNamespace(area_id=11, name="甲"), types.SimpleNamespace(area_id="", name="乙")]
        bot.areas.get_joined_areas = AsyncMock(side_effect=[areas, [], areas])
        bot.ws.send_subscribe_area_events = AsyncMock()
        with patch.object(oc, "_area_name_cache", {}), patch.object(oc.health, "service_state") as status:
            await oc._subscribe_areas(bot, [])
            self.assertEqual(oc._area_name_cache, {"11": "甲"})
            bot.ws.send_subscribe_area_events.assert_awaited_once_with(["11"])
            await oc._subscribe_areas(bot, [])
            bot.ws.send_subscribe_area_events.assert_awaited_once()
            status.assert_called_with("oopz_monitor", "no_subscriptions", subscribed_areas=0)
            bot.ws.send_subscribe_area_events.side_effect = TimeoutError
            await oc._subscribe_areas(bot, ["12"])
            bot.ws.send_subscribe_area_events.assert_awaited_with(["12"])
            status.assert_called_with("oopz_monitor", "subscription_failed", error_type="TimeoutError")

    async def test_error_rebuilds_after_cleanup_and_normal_exit_stops(self):
        first = Mock(run=AsyncMock(side_effect=OSError("offline")), stop=AsyncMock())
        second = Mock(run=AsyncMock(), stop=AsyncMock())

        def factory():
            if first.run.await_count:
                first.stop.assert_awaited_once()
                return second
            return first

        with patch.object(oc.config, "START_RETRY_MAX", 2), patch.object(oc.config, "START_RETRY_DELAY", 0):
            await asyncio.wait_for(oc._run_oopz(factory), 1)
        first.stop.assert_awaited_once()
        second.stop.assert_awaited_once()
        self.assertIsNone(oc._oopz_bot)

    async def test_login_retry_is_limited_and_errors_do_not_echo_credentials(self):
        login = AsyncMock(side_effect=OSError("synthetic-password"))
        factory = Mock(return_value=types.SimpleNamespace(login_async=login))
        with patch.object(oc.config, "START_RETRY_MAX", 2), patch.object(oc.config, "START_RETRY_DELAY", 0), \
                patch.object(oc, "logger") as logger:
            self.assertIsNone(await oc._login_oopz(factory, "user", "synthetic-password"))
        self.assertEqual(login.await_count, 2)
        self.assertEqual(login.await_args.kwargs["method"], "password")
        self.assertFalse(factory.call_args.kwargs["auto_subscribe_joined_areas"])
        self.assertNotIn("synthetic-password", repr(logger.mock_calls))

    async def test_cancelled_shutdown_waits_for_sdk_cleanup_and_stops_connection_once(self):
        running, cleaning, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def run():
            running.set()
            await asyncio.Event().wait()

        async def stop():
            cleaning.set()
            await release.wait()

        bot = Mock(run=AsyncMock(side_effect=run), stop=AsyncMock(side_effect=stop))
        bot.on.side_effect = lambda event: lambda callback: callback
        for name in ("on_error", "on_close", "on_reconnect", "on_ready"):
            getattr(bot, name).side_effect = lambda callback: callback
        sdk = types.ModuleType("oopz_sdk")
        sdk.OopzBot = Mock(return_value=bot)
        sdk.OopzConfig = Mock(return_value=types.SimpleNamespace(login_async=AsyncMock(), person_uid="self"))
        network = types.ModuleType("src.bot_core.oopz_network")
        network.use_system_dns = Mock()
        with patch.dict(sys.modules, {"oopz_sdk": sdk, "src.bot_core.oopz_network": network}), \
             patch.object(oc.config, "_cfg", return_value="synthetic-test"), \
             patch.object(oc.config, "_load_config", return_value={"areas": []}):
            await oc._start_oopz()
            await asyncio.wait_for(running.wait(), 1)
            first = asyncio.create_task(oc._stop_oopz())
            await asyncio.wait_for(cleaning.wait(), 1)
            try:
                first.cancel()
                await asyncio.sleep(0)
                self.assertFalse(first.done())
                await oc._start_oopz()
                sdk.OopzBot.assert_called_once()
                second = asyncio.create_task(oc._stop_oopz())
                await asyncio.sleep(0)
                self.assertFalse(second.done())
            finally:
                release.set()
                result = await asyncio.gather(first, return_exceptions=True)
                if 'second' in locals():
                    await second
                await oc._stop_oopz()
        self.assertIsInstance(result[0], asyncio.CancelledError)
        bot.stop.assert_awaited_once()
        self.assertIsNone(oc._oopz_task)
        self.assertIsNone(oc._oopz_bot)

    async def test_start_during_stop_cleanup_waits_and_concurrent_stops_clean_once(self):
        entered, cleaning, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
        stopped = Mock()

        async def connect():
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                cleaning.set()
                await release.wait()
                stopped()

        with patch.object(oc, "_connect_oopz", side_effect=connect) as factory:
            await oc._start_oopz()
            await asyncio.wait_for(entered.wait(), 1)
            original = oc._oopz_task
            first = asyncio.create_task(oc._stop_oopz())
            await asyncio.wait_for(cleaning.wait(), 1)
            try:
                await oc._start_oopz()
                self.assertIs(oc._oopz_task, original)
                second = asyncio.create_task(oc._stop_oopz())
                await asyncio.sleep(0)
                self.assertFalse(second.done())
                self.assertEqual(factory.call_count, 1)
            finally:
                release.set()
                await first
                if 'second' in locals():
                    await second
                await oc._stop_oopz()
        stopped.assert_called_once()
        self.assertIsNone(oc._oopz_task)


if __name__ == "__main__":
    unittest.main()
