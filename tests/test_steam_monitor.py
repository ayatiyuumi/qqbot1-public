"""Steam 可靠性回归：临时目录、假 Steam 响应和假 Bot，不读账号、不发 QQ。"""

import asyncio
import copy
import importlib
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from src.bot_core.json_store import atomic_write_json

# 不加载插件入口，避免注册真实启动任务；只加载待验证的几个职责模块。
package = types.ModuleType("_steam_monitor_test")
package.__path__ = [str(Path(__file__).resolve().parents[1] / "src/plugins/steam_monitor")]
package.card = types.ModuleType(package.__name__ + ".card")
package.card._render_notify_card = Mock(return_value=b"image")
sys.modules[package.__name__] = package
sys.modules[package.card.__name__] = package.card
config = importlib.import_module(package.__name__ + ".config")
monitor = importlib.import_module(package.__name__ + ".monitor")
transitions = importlib.import_module(package.__name__ + ".transitions")
image_cache = importlib.import_module(package.__name__ + ".image_cache")


class TransitionTests(unittest.TestCase):
    def test_duration_is_displayed_in_hours_and_minutes(self):
        for seconds, expected in [
            (0, "不到 1 分钟"),
            (59.9, "不到 1 分钟"),
            (60, "1 分钟"),
            (125, "2 分钟"),
            (3599, "59 分钟"),
            (3659, "1小时"),
            (3725, "1小时2分钟"),
            (11365, "3小时9分钟"),
        ]:
            with self.subTest(seconds=seconds):
                self.assertEqual(transitions.fmt_duration(seconds), expected)

    def test_one_missing_game_then_recovery_keeps_start_time(self):
        old = {"gameid": "730", "game_name": "CS2", "started_at": 100}
        pending, events = transitions.observe(old, {}, 200)
        self.assertEqual(events, [])
        recovered, events = transitions.observe(pending, {"gameid": 730}, 260)
        self.assertEqual(recovered, old)
        self.assertEqual(events, [])
        self.assertNotIn("pending_stop_count", old)

    def test_confirmed_stop_counts_first_missing_time_even_after_restart(self):
        old = {"gameid": "730", "game_name": "CS2", "started_at": 0}
        pending, _ = transitions.observe(old, {}, 200)
        stopped, events = transitions.observe(copy.deepcopy(pending), {}, 260)
        self.assertEqual(events[0]["duration"], 200)
        self.assertEqual(stopped["gameid"], "0")
        self.assertIsNone(stopped["started_at"])

    def test_bad_pending_state_restarts_confirmation_without_mutating_input(self):
        old = {"gameid": "1", "started_at": 20, "pending_stop_at": "未知", "pending_stop_count": "损坏"}
        pending, events = transitions.observe(old, {}, 40)
        self.assertEqual(events, [])
        self.assertEqual(pending["pending_stop_count"], 1)
        self.assertEqual(old["pending_stop_at"], "未知")
        stopped, events = transitions.observe(pending, {}, 60)
        self.assertEqual(events, [{"kind": "stop", "game_name": "AppID 1", "duration": 20}])
        self.assertNotIn("pending_stop_at", stopped)

    def test_switch_after_one_missing_sample_preserves_first_stop_time(self):
        old = {"gameid": "1", "started_at": 0}
        pending, _ = transitions.observe(old, {}, 50)
        new, events = transitions.observe(pending, {"gameid": 2}, 80)
        self.assertEqual(events[0]["duration"], 50)
        self.assertEqual([item["kind"] for item in events], ["stop", "start"])
        self.assertEqual(new["started_at"], 80)
        self.assertNotIn("pending_stop_count", new)

    def test_unknown_result_interrupts_stop_confirmation(self):
        old = {"gameid": "730", "game_name": "CS2", "started_at": 100}
        pending, _ = transitions.observe(old, {}, 200)
        unknown, events = transitions.observe(pending, None, 260)
        pending_again, events = transitions.observe(unknown, {}, 320)
        self.assertEqual(events, [])
        self.assertEqual(pending_again["pending_stop_count"], 1)
        self.assertEqual(pending_again["pending_stop_at"], 320)

    def test_switch_preserves_stop_then_start_order_and_duration(self):
        old = {"gameid": "730", "game_name": "CS2", "started_at": 100}
        new, events = transitions.observe(old, {"gameid": "570", "gameextrainfo": "Dota 2"}, 220)
        self.assertEqual([event["kind"] for event in events], ["stop", "start"])
        self.assertEqual(events[0]["duration"], 120)
        self.assertEqual(new["started_at"], 220)


class MonitorTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.now = 1000.0
        self.bot = types.SimpleNamespace(send_group_msg=AsyncMock(), send_private_msg=AsyncMock())
        self.patches = [
            patch.object(config, "BINDINGS_FILE", root / "bindings.json"),
            patch.object(config, "STATE_FILE", root / "state.json"),
            patch.object(config, "MONITOR_FILE", root / "monitor.json"),
            patch.object(config, "LIBRARY_SETTINGS_FILE", root / "library_settings.json"),
            patch.object(config, "_cfg", lambda key, default="": "offline" if key == "steam_api_key" else default),
            patch.object(monitor.time, "time", lambda: self.now),
            patch.object(monitor.asyncio, "sleep", AsyncMock()),
            patch.object(monitor, "should_skip_push", return_value=False),
            patch.object(monitor.api, "_download_image", AsyncMock(return_value=b"avatar")),
            patch.object(monitor.api, "_get_profile_equipped_cached", AsyncMock(return_value={})),
            patch.object(monitor.api, "_get_summaries", AsyncMock()),
            patch.object(monitor.api, "_get_owned_games_full", AsyncMock()),
            patch.object(package.card, "_render_notify_card", Mock(return_value=b"image")),
            patch.object(monitor, "_poll_lock", asyncio.Lock()),
            patch.object(monitor, "_library_lock", asyncio.Lock()),
            patch.object(monitor, "_delivery_lock", asyncio.Lock()),
        ]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)
        monitor._group_send_pause.clear()
        self.bindings = {"11": {"steamid": "s1", "group_id": 123, "token": "original"}}
        config._save_bindings(self.bindings)
        config._save_state({"s1": {"gameid": "0", "game_name": "", "started_at": None}})

    def playing(self, sid="s1", game="730"):
        return {sid: {"gameid": game, "gameextrainfo": "Game " + game,
                      "personaname": sid, "avatarfull": "https://cdn.example/avatar"}}

    async def poll(self, response=None):
        monitor.api._get_summaries.return_value = response if response is not None else self.playing()
        await monitor.poll_once(self.bot)

    async def test_group_targets_deduplicate_while_private_targets_remain(self):
        self.bindings["22"] = {"steamid": "s1", "group_id": "123", "token": "second"}
        self.bindings["33"] = {"steamid": "s1", "group_id": None, "token": "third"}
        config._save_bindings(self.bindings)
        await self.poll()
        monitor.api._get_summaries.assert_awaited_once_with(["s1"])
        for send, recipient in ((self.bot.send_group_msg, {"group_id": 123}),
                                (self.bot.send_private_msg, {"user_id": 33})):
            send.assert_awaited_once()
            self.assertEqual(send.await_args.kwargs, {
                **recipient, "message": [monitor.MessageSegment.image(b"image")],
            })
        self.assertEqual(config._load_monitor()["events"], [])

    async def test_status_targets_keep_accounts_separate_in_a_shared_group(self):
        self.bindings.update({
            "22": {"steamid": "s2", "group_id": 123, "token": "other"},
            "33": {"steamid": "s1", "group_id": "123", "token": "second"},
            "44": "s2",  # 旧版私聊绑定
        })
        config._save_bindings(self.bindings)
        config._save_state({sid: {"gameid": "0"} for sid in ("s1", "s2")})
        with patch.object(monitor, "drain_events", AsyncMock()):
            await self.poll({**self.playing("s1"), **self.playing("s2")})

        events = config._load_monitor()["events"]
        self.assertEqual(len(events), 2)
        recipients = {
            event["steamid"]: [(t["key"], [(m["qq"], m["token"]) for m in t["members"]])
                               for t in event["targets"]]
            for event in events
        }
        self.assertEqual(recipients, {
            "s1": [("group:123", [("11", "original"), ("33", "second")])],
            "s2": [("group:123", [("22", "other")]), ("private:44", [("44", "")])],
        })

    async def test_transition_and_queue_are_persisted_before_qq_send(self):
        async def check(**kwargs):
            record = config._load_monitor()
            self.assertEqual(record["players"]["s1"]["gameid"], "730")
            self.assertEqual(len(record["events"]), 1)
            self.assertEqual(record["events"][0]["messages"], [{"card_game": "Game 730"}])
        self.bot.send_group_msg.side_effect = check
        await self.poll()
        await self.poll()
        self.bot.send_group_msg.assert_awaited_once()

    async def test_failed_target_retries_after_restart_without_resending_successful_group(self):
        self.bindings["22"] = {"steamid": "s1", "group_id": 456, "token": "second"}
        config._save_bindings(self.bindings)
        calls = []
        async def send(**kwargs):
            calls.append(kwargs["group_id"])
            if kwargs["group_id"] == 456 and calls.count(456) == 1:
                raise RuntimeError("temporary")
        self.bot.send_group_msg.side_effect = send
        await self.poll()
        # 队列来自磁盘，发送器没有依赖进程内的成功/失败缓存。
        self.assertEqual(len(config._load_monitor()["events"]), 1)
        self.now += 60
        await monitor.drain_events(self.bot)
        self.assertEqual(calls, [123, 456, 456])
        self.assertEqual(config._load_monitor()["events"], [])

    async def test_switch_partial_success_only_retries_second_message(self):
        self.now = 20_000
        started_at = self.now - (189 * 60 + 25)
        config._save_state({"s1": {"gameid": "570", "game_name": "Dota", "started_at": started_at}})
        self.bot.send_group_msg.side_effect = [None, RuntimeError("fail"), None]
        await self.poll()
        event = config._load_monitor()["events"][0]
        self.assertEqual(event["targets"][0]["next_message"], 1)
        self.now += 60
        await monitor.drain_events(self.bot)
        messages = [call.kwargs["message"] for call in self.bot.send_group_msg.await_args_list]
        image = monitor.MessageSegment.image(b"image")
        self.assertEqual(messages, [[monitor.MessageSegment.text("s1 退出了 Dota，本次时长 3小时9分钟")],
                                    [image], [image]])

    async def test_legacy_switch_queue_skips_confirmed_exit_text_and_sends_card(self):
        journal = config._load_monitor()
        targets = transitions.targets_for(self.bindings, "s1")
        targets[0]["text_done"] = True
        monitor._append_event(journal, "s1", [
            {"text": "s1 退出了 Dota"},
            {"text": "s1 开始玩 CS2 了", "card_game": "CS2"},
        ], targets, self.now)
        config._save_monitor(journal)

        await monitor.drain_events(self.bot)

        self.bot.send_group_msg.assert_awaited_once()
        self.assertEqual(self.bot.send_group_msg.await_args.kwargs["message"],
                         [monitor.MessageSegment.image(b"image")])
        self.assertEqual(config._load_monitor()["events"], [])

    async def test_switch_second_message_does_not_inherit_first_message_retry_count(self):
        config._save_state({"s1": {"gameid": "570", "game_name": "Dota", "started_at": 800}})
        self.bot.send_group_msg.side_effect = [RuntimeError("fail"), RuntimeError("fail"),
                                               None, RuntimeError("new message failed"), None]
        await self.poll()
        self.now += 60
        await monitor.drain_events(self.bot)
        self.now += 120
        await monitor.drain_events(self.bot)
        target = config._load_monitor()["events"][0]["targets"][0]
        self.assertEqual(target["next_message"], 1)
        self.assertEqual(target["attempts"], 1)
        self.assertFalse(target["done"])
        self.now += 60
        await monitor.drain_events(self.bot)
        self.assertEqual(config._load_monitor()["events"], [])

    async def test_delivery_failure_logs_qq_retcode_without_message_body(self):
        failed = RuntimeError("send failed")
        failed.info = {
            "retcode": 1200,
            "wording": "发送消息失败",
            "message": "不要把正文写进日志 开始玩",
        }
        self.bot.send_group_msg.side_effect = failed
        with patch.object(monitor.logger, "warning") as warning:
            await self.poll()
        text = " ".join(str(call.args[0]) for call in warning.call_args_list if call.args)
        self.assertIn("retcode=1200", text)
        self.assertIn("wording=发送消息失败", text)
        self.assertNotIn("开始玩", text)

    async def test_queue_failure_prevents_send_and_does_not_advance_player(self):
        with patch.object(config, "_save_monitor", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                await self.poll()
        self.bot.send_group_msg.assert_not_awaited()
        self.assertEqual(config._load_state()["s1"]["gameid"], "0")

    async def test_failed_ack_write_stops_before_sending_to_next_group(self):
        self.bindings["22"] = {"steamid": "s1", "group_id": 456, "token": "second"}
        config._save_bindings(self.bindings)
        save = config._save_monitor
        writes = 0
        def fail_ack(journal):
            nonlocal writes
            writes += 1
            if writes == 2:
                raise OSError("disk full after send")
            save(journal)
        with patch.object(config, "_save_monitor", side_effect=fail_ack):
            with self.assertRaises(OSError):
                await self.poll()
        self.bot.send_group_msg.assert_awaited_once()
        self.assertEqual(config._load_state()["s1"]["gameid"], "730")

    async def test_failed_earlier_event_blocks_later_switch_until_retry_is_due(self):
        self.bot.send_group_msg.side_effect = RuntimeError("offline")
        await self.poll()
        self.now += 30
        self.bot.send_group_msg.side_effect = None
        await self.poll(self.playing(game="570"))
        self.assertEqual(self.bot.send_group_msg.await_count, 1)
        self.now += 30
        await monitor.drain_events(self.bot)
        messages = [call.kwargs["message"] for call in self.bot.send_group_msg.await_args_list[1:]]
        self.assertEqual([[segment.type for segment in message] for message in messages],
                         [["image"], ["text"], ["image"]])
        self.assertIn("退出了 Game 730", str(messages[1]))
        self.assertEqual([call.args[-1] for call in package.card._render_notify_card.call_args_list],
                         ["Game 730", "Game 730", "Game 570"])

    async def test_corrupted_journal_stops_without_resetting_or_sending(self):
        config.MONITOR_FILE.write_text("broken", encoding="utf-8")
        with self.assertRaises(ValueError):
            await self.poll()
        self.bot.send_group_msg.assert_not_awaited()
        self.assertEqual(config.MONITOR_FILE.read_text(), "broken")

    async def test_card_failure_skips_notification_and_other_players_continue(self):
        self.bindings["22"] = {"steamid": "s2", "group_id": 456, "token": "second"}
        config._save_bindings(self.bindings)
        state = config._load_state()
        state["s2"] = {"gameid": "0", "game_name": "", "started_at": None}
        config._save_state(state)
        def render(avatar, nickname, status, game):
            if nickname == "s1":
                raise ValueError("bad font")
            return b"image"
        package.card._render_notify_card.side_effect = render
        await self.poll({**self.playing(), **self.playing("s2")})
        self.bot.send_group_msg.assert_awaited_once()
        self.assertEqual(self.bot.send_group_msg.await_args.kwargs, {
            "group_id": 456, "message": [monitor.MessageSegment.image(b"image")],
        })
        self.assertEqual(config._load_monitor()["events"], [])

    async def test_unbind_or_rebind_during_image_download_invalidates_old_target(self):
        async def rebind(url):
            changed = copy.deepcopy(self.bindings)
            changed["11"]["token"] = "rebound-to-same-account"
            config._save_bindings(changed)
            return b"avatar"
        monitor.api._download_image.side_effect = rebind
        await self.poll()
        self.bot.send_group_msg.assert_not_awaited()
        self.assertEqual(config._load_monitor()["events"], [])

    async def test_unbinding_one_duplicate_member_keeps_remaining_group_target(self):
        self.bindings["22"] = {"steamid": "s1", "group_id": 123, "token": "second"}
        config._save_bindings(self.bindings)
        async def unbind(url):
            config._save_bindings({"22": self.bindings["22"]})
            return b"avatar"
        monitor.api._download_image.side_effect = unbind
        await self.poll()
        self.bot.send_group_msg.assert_awaited_once()

    async def test_quiet_target_is_consumed_without_later_backfill(self):
        with patch.object(monitor, "should_skip_push", return_value=True):
            await self.poll()
        await self.poll()
        self.bot.send_group_msg.assert_not_awaited()
        monitor.api._download_image.assert_not_awaited()

    async def test_expiration_and_retry_limit_do_not_leave_unbounded_pending_notifications(self):
        self.bot.send_group_msg.side_effect = RuntimeError("offline")
        await self.poll()
        self.now += 60
        await monitor.drain_events(self.bot)
        self.now += 120
        await monitor.drain_events(self.bot)
        self.assertEqual(self.bot.send_group_msg.await_count, 3)
        self.assertEqual(config._load_monitor()["events"], [])
        self.bot.send_group_msg.reset_mock()
        await self.poll(self.playing(game="570"))
        self.now += monitor.EVENT_TTL
        await monitor.drain_events(self.bot)
        self.assertEqual(self.bot.send_group_msg.await_count, 1)
        self.assertEqual(config._load_monitor()["events"], [])

    async def test_network_failure_does_not_report_exit_or_lose_pending_target(self):
        self.bot.send_group_msg.side_effect = RuntimeError("offline")
        await self.poll()
        self.now += 60
        monitor.api._get_summaries.side_effect = RuntimeError("API unavailable")
        self.bot.send_group_msg.side_effect = None
        await monitor.poll_once(self.bot)
        self.assertEqual(config._load_state()["s1"]["gameid"], "730")
        self.assertEqual(self.bot.send_group_msg.await_count, 2)
        self.assertEqual(config._load_monitor()["events"], [])

    def _kernel_reject(self, *, result=-1, err="rich media transfer failed", body="开始玩"):
        failed = RuntimeError("send failed")
        payload = json.dumps({"result": result, "errMsg": err}, indent=4, ensure_ascii=False)
        wording = (
            "EventChecker Failed: NTEvent serviceAndMethod:"
            "NodeIKernelMsgService/sendMsg ListenerName:"
            "NodeIKernelMsgListener/onMsgInfoListUpdate EventRet:\n"
            + payload + "\n"
        )
        failed.info = {"retcode": 1200, "wording": wording, "message": body}
        return failed

    async def test_text_kernel_reject_logs_event_ret_and_does_not_retry(self):
        config._save_state({"s1": {"gameid": "570", "game_name": "Dota", "started_at": 800}})
        self.bot.send_group_msg.side_effect = self._kernel_reject()
        self.bot.get_group_list = AsyncMock(return_value=[{"group_id": 123}])
        self.bot.self_id = "99"
        self.bot.get_group_member_info = AsyncMock(return_value={"shut_up_timestamp": 0})
        with patch.object(monitor, "drop_push_target") as drop, \
                patch.object(monitor.logger, "warning") as warning:
            await self.poll()
            self.now += 60
            await monitor.drain_events(self.bot)
        drop.assert_not_called()
        self.assertEqual(self.bot.send_group_msg.await_count, 1)
        self.assertEqual(config._load_monitor()["events"], [])
        text = " ".join(str(call.args[0]) for call in warning.call_args_list if call.args)
        self.assertIn("kernel=-1", text)
        self.assertIn("err=rich media transfer failed", text)
        self.assertIn("不再重试这条", text)
        self.assertNotIn("开始玩", text)
        self.assertNotIn("onMsgInfoListUpdate", text)

    async def test_image_kernel_reject_does_not_send_text_or_retry(self):
        async def send(**kwargs):
            if kwargs["message"]["image"]:
                raise self._kernel_reject()
        self.bot.send_group_msg.side_effect = send
        self.bot.get_group_list = AsyncMock(return_value=[{"group_id": 123}])
        self.bot.get_group_member_info = AsyncMock(return_value={"shut_up_timestamp": 0})
        with patch.object(monitor.logger, "warning") as warning:
            await self.poll()
        self.bot.get_group_list.assert_awaited_once()
        self.bot.get_group_member_info.assert_not_awaited()
        self.bot.send_group_msg.assert_awaited_once()
        self.assertEqual(config._load_monitor()["events"], [])
        self.now += 60
        await monitor.drain_events(self.bot)
        self.bot.send_group_msg.assert_awaited_once()
        text = " ".join(str(call.args[0]) for call in warning.call_args_list if call.args)
        self.assertIn("图片被 QQ 内核拒绝，不再重试这条", text)
        self.assertIn("kernel=-1", text)

    async def test_image_kernel_reject_pauses_while_muted(self):
        self.bot.self_id = 99
        self.bot.get_group_list = AsyncMock(return_value=[{"group_id": 123}])
        self.bot.get_group_member_info = AsyncMock(
            return_value={"shut_up_timestamp": int(self.now + 100)},
        )
        self.bot.send_group_msg.side_effect = self._kernel_reject(result=1, err="")
        with patch.object(monitor, "drop_push_target") as drop, \
                patch.object(monitor.logger, "warning") as warning:
            await self.poll()
            await monitor.drain_events(self.bot)
            self.assertEqual(self.bot.send_group_msg.await_count, 1)
            self.assertEqual(len(config._load_monitor()["events"]), 1)
            self.assertEqual(config._load_monitor()["events"][0]["targets"][0]["attempts"], 0)
            mute_logs = [
                str(call.args[0]) for call in warning.call_args_list
                if call.args and "禁言" in str(call.args[0])
            ]
            self.assertEqual(len(mute_logs), 1)
            self.assertIn("kernel=1", mute_logs[0])
            self.assertIn("err=空", mute_logs[0])
            self.assertNotIn("开始玩", mute_logs[0])
            drop.assert_not_called()
            self.bot.send_group_msg.side_effect = None
            self.bot.get_group_member_info.return_value = {"shut_up_timestamp": 0}
            self.now += 100
            await monitor.drain_events(self.bot)
        self.assertEqual(self.bot.send_group_msg.await_count, 2)
        self.assertEqual(config._load_monitor()["events"], [])

    async def test_image_kernel_reject_drops_group_missing_from_nonempty_list(self):
        self.bot.send_group_msg.side_effect = self._kernel_reject(result=1, err="")
        self.bot.get_group_list = AsyncMock(return_value=[{"group_id": 999}])
        self.bot.self_id = 99
        self.bot.get_group_member_info = AsyncMock(return_value={"shut_up_timestamp": int(self.now + 100)})
        with patch.object(monitor, "drop_push_target") as drop:
            await self.poll()
        drop.assert_called_once_with("123")
        self.bot.get_group_member_info.assert_not_awaited()
        self.assertEqual(self.bot.send_group_msg.await_count, 1)
        self.assertEqual(config._load_monitor()["events"], [])
        self.assertEqual(monitor._group_send_pause, {})

    async def test_empty_group_list_does_not_drop_on_kernel_reject(self):
        self.bot.send_group_msg.side_effect = self._kernel_reject()
        self.bot.get_group_list = AsyncMock(return_value=[])
        with patch.object(monitor, "drop_push_target") as drop:
            await self.poll()
            self.now += 60
            await monitor.drain_events(self.bot)
        drop.assert_not_called()
        self.assertEqual(self.bot.send_group_msg.await_count, 1)
        self.assertEqual(config._load_monitor()["events"], [])

    async def test_left_group_wording_drops_target_without_retry(self):
        failed = RuntimeError("send failed")
        failed.info = {"retcode": 1200, "wording": "已被移出该群", "message": "开始玩"}
        self.bot.send_group_msg.side_effect = failed
        with patch.object(monitor, "drop_push_target") as drop, \
                patch.object(monitor.logger, "warning") as warning:
            await self.poll()
            self.now += 60
            await monitor.drain_events(self.bot)
        drop.assert_called_once_with("123")
        self.assertEqual(self.bot.send_group_msg.await_count, 1)
        self.assertEqual(config._load_monitor()["events"], [])
        text = " ".join(str(call.args[0]) for call in warning.call_args_list if call.args)
        self.assertNotIn("开始玩", text)

    async def test_plain_retcode_1200_still_retries_and_does_not_drop_group(self):
        failed = RuntimeError("send failed")
        failed.info = {"retcode": 1200, "wording": "发送消息失败", "message": "开始玩"}
        self.bot.send_group_msg.side_effect = failed
        self.bot.get_group_list = AsyncMock(return_value=[])
        with patch.object(monitor, "drop_push_target") as drop:
            await self.poll()
            self.now += 60
            await monitor.drain_events(self.bot)
            self.now += 120
            await monitor.drain_events(self.bot)
        drop.assert_not_called()
        self.bot.get_group_list.assert_not_awaited()
        self.assertEqual(self.bot.send_group_msg.await_count, 3)
        self.assertEqual(config._load_monitor()["events"], [])

    async def test_image_failure_retries_the_same_image_only(self):
        self.bot.send_group_msg.side_effect = [RuntimeError("image failed"), None]
        await self.poll()
        target = config._load_monitor()["events"][0]["targets"][0]
        self.assertEqual(target["next_message"], 0)
        self.assertEqual(target["attempts"], 1)
        self.now += 60
        await monitor.drain_events(self.bot)
        messages = [call.kwargs["message"] for call in self.bot.send_group_msg.await_args_list]
        self.assertEqual(messages, [[monitor.MessageSegment.image(b"image")]] * 2)
        self.assertEqual(config._load_monitor()["events"], [])

    async def test_send_timeout_is_not_retried(self):
        self.bot.send_group_msg.side_effect = TimeoutError("qq silent")
        await self.poll()
        self.bot.send_group_msg.assert_awaited_once()
        self.assertEqual(config._load_monitor()["events"], [])
        await monitor.drain_events(self.bot)
        self.bot.send_group_msg.assert_awaited_once()

    async def test_concurrent_append_during_send_is_not_overwritten_by_ack(self):
        async def add_event(**kwargs):
            current = config._load_monitor()
            current["owned_games"]["new"] = {"kept": True}
            config._save_monitor(current)
        self.bot.send_group_msg.side_effect = add_event
        await self.poll()
        self.assertTrue(config._load_monitor()["owned_games"]["new"]["kept"])

    async def test_overlapping_status_polls_do_not_duplicate_event(self):
        started = asyncio.Event()
        release = asyncio.Event()
        async def fetch(sids):
            started.set()
            await release.wait()
            return self.playing()
        monitor.api._get_summaries.side_effect = fetch
        first = asyncio.create_task(monitor.poll_once(self.bot))
        second = asyncio.create_task(monitor.poll_once(self.bot))
        await started.wait()
        release.set()
        await asyncio.gather(first, second)
        self.bot.send_group_msg.assert_awaited_once()

    async def test_slow_library_query_preserves_status_saved_during_wait(self):
        self.enable_library()
        started = asyncio.Event()
        release = asyncio.Event()
        async def fetch(sid):
            started.set()
            await release.wait()
            return [{"appid": 730}]
        monitor.api._get_owned_games_full.side_effect = fetch
        library = asyncio.create_task(monitor.poll_library_once(self.bot))
        await started.wait()
        await self.poll()
        release.set()
        await library
        journal = config._load_monitor()
        self.assertEqual(journal["players"]["s1"]["gameid"], "730")
        self.assertEqual(journal["owned_games"]["123"]["s1"]["appids"], ["730"])
        self.assertEqual(journal["events"], [])

    async def test_legacy_state_is_imported_without_notifying_existing_game(self):
        config.MONITOR_FILE.unlink()
        old = {"s1": {"gameid": "730", "game_name": "Game 730", "started_at": 100}}
        atomic_write_json(config.STATE_FILE, old)
        legacy_content = config.STATE_FILE.read_text(encoding="utf-8")
        await self.poll()
        self.bot.send_group_msg.assert_not_awaited()
        self.assertEqual(config._load_state()["s1"]["started_at"], 100)
        self.assertEqual(config.STATE_FILE.read_text(encoding="utf-8"), legacy_content)

    def enable_library(self, gid="123", token="library-on"):
        settings = config._load_library_settings()
        settings[gid] = {"enabled": True, "token": token}
        config._save_library_settings(settings)

    async def library(self, games):
        monitor.api._get_owned_games_full.return_value = games
        await monitor.poll_library_once(self.bot)

    async def test_library_default_off_has_no_api_request(self):
        await monitor.poll_library_once(self.bot)
        monitor.api._get_owned_games_full.assert_not_awaited()

    async def test_library_first_baseline_then_new_game_and_low_frequency(self):
        self.enable_library()
        await self.library([{"appid": 730, "name": "CS2"}])
        self.bot.send_group_msg.assert_not_awaited()
        await self.library([])
        self.assertEqual(monitor.api._get_owned_games_full.await_count, 1)
        self.now += 3600
        await self.library([{"appid": 730, "name": "CS2"}, {"appid": 570, "name": "Dota"}])
        self.bot.send_group_msg.assert_awaited_once()
        text = str(self.bot.send_group_msg.await_args.kwargs["message"])
        self.assertIn("Dota", text)
        self.assertNotIn("CS2", text)

    async def test_library_invisible_and_partial_empty_never_erase_old_baseline(self):
        self.enable_library()
        await self.library([{"appid": 730, "name": "CS2"}])
        self.now += 3600
        await self.library(None)
        self.assertEqual(config._load_monitor()["owned_games"]["123"]["s1"]["appids"], ["730"])
        await self.library([])
        self.now += 3600
        await self.library([{"appid": 730, "name": "CS2"}])
        self.bot.send_group_msg.assert_not_awaited()

    async def test_library_request_once_for_multiple_groups_and_each_new_group_gets_own_baseline(self):
        self.enable_library()
        await self.library([{"appid": 730}])
        self.bindings["22"] = {"steamid": "s1", "group_id": 456, "token": "second"}
        config._save_bindings(self.bindings)
        self.enable_library("456")
        self.now += 3600
        monitor.api._get_owned_games_full.reset_mock()
        await self.library([{"appid": 730}, {"appid": 570}])
        monitor.api._get_owned_games_full.assert_awaited_once_with("s1")
        self.bot.send_group_msg.assert_awaited_once()
        self.assertEqual(self.bot.send_group_msg.await_args.kwargs["group_id"], 123)

    async def test_library_disable_during_query_drops_result(self):
        self.enable_library()
        async def disable(sid):
            config._save_library_settings({})
            return [{"appid": 730}]
        monitor.api._get_owned_games_full.side_effect = disable
        await monitor.poll_library_once(self.bot)
        self.assertEqual(config._load_monitor()["owned_games"], {})

    async def test_library_reenable_builds_new_baseline_instead_of_replaying_gap(self):
        self.enable_library()
        await self.library([{"appid": 730}])
        self.enable_library(token="new-enable")
        await self.library([{"appid": 730}, {"appid": 570}])
        self.bot.send_group_msg.assert_not_awaited()

    async def test_library_first_invisible_then_visible_still_only_builds_baseline(self):
        self.enable_library()
        await self.library(None)
        await self.library(None)
        self.assertEqual(monitor.api._get_owned_games_full.await_count, 1)
        self.now += 3600
        await self.library([{"appid": 730}, {"appid": 570}])
        self.bot.send_group_msg.assert_not_awaited()
        self.assertTrue(config._load_monitor()["owned_games"]["123"]["s1"]["initialized"])

    def handlers(self):
        # 只注册响应器，不触发启动钩子。独立运行本文件时使用空环境配置。
        import nonebot
        try:
            nonebot.get_driver()
        except ValueError:
            empty = Path(self.temp.name) / "empty.env"
            empty.write_text("", encoding="utf-8")
            nonebot.init(_env_file=empty, log_level="WARNING")
        from src import admin_console
        with patch.object(admin_console, "register_admin_route"):
            return importlib.import_module(package.__name__ + ".handlers")

    async def test_library_command_current_group_and_private_explicit_group(self):
        from nonebot.adapters.onebot.v11 import GroupMessageEvent, PrivateMessageEvent
        handlers = self.handlers()
        matcher = types.SimpleNamespace(finish=AsyncMock(side_effect=RuntimeError("finished")))
        group = GroupMessageEvent.model_construct(group_id=123, user_id=11)
        with self.assertRaisesRegex(RuntimeError, "finished"):
            await handlers.handle_library_setting(group, matcher, "开")
        self.assertTrue(config._load_library_settings()["123"]["enabled"])
        token = config._load_library_settings()["123"]["token"]
        with self.assertRaisesRegex(RuntimeError, "finished"):
            await handlers.handle_library_setting(group, matcher, "开")
        self.assertEqual(config._load_library_settings()["123"]["token"], token)
        private = PrivateMessageEvent.model_construct(user_id=11)
        with self.assertRaisesRegex(RuntimeError, "finished"):
            await handlers.handle_library_setting(private, matcher, "关")
        self.assertTrue(config._load_library_settings()["123"]["enabled"])
        with self.assertRaisesRegex(RuntimeError, "finished"):
            await handlers.handle_library_setting(private, matcher, "关 123")
        self.assertFalse(config._load_library_settings()["123"]["enabled"])

    async def test_rebinding_same_account_creates_new_token(self):
        from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message
        handlers = self.handlers()
        matcher = types.SimpleNamespace(finish=AsyncMock(side_effect=RuntimeError("finished")))
        group = GroupMessageEvent.model_construct(group_id=123, user_id=11)
        monitor.api._get_summaries.return_value = self.playing()
        with patch.object(handlers.steamid, "_resolve_steamid", AsyncMock(return_value=("s1", None))):
            with self.assertRaisesRegex(RuntimeError, "finished"):
                await handlers.handle_bind(group, matcher, Message("s1"))
            first = config._load_bindings()["11"]["token"]
            with self.assertRaisesRegex(RuntimeError, "finished"):
                await handlers.handle_bind(group, matcher, Message("s1"))
            self.assertNotEqual(config._load_bindings()["11"]["token"], first)

    async def test_shutdown_cancels_both_tasks_and_clears_downloads(self):
        handlers = self.handlers()
        async def waiting_loop():
            await asyncio.Event().wait()
        with patch.object(config, "_proxy", return_value=""), \
                patch.object(config, "_close_client", AsyncMock()) as close, \
                patch.object(handlers, "_poll_loop", waiting_loop), \
                patch.object(handlers, "_library_loop", waiting_loop):
            await handlers._start_polling()
            self.assertTrue(handlers._poll_task.running)
            self.assertTrue(handlers._library_task.running)
            await handlers._shutdown()
            self.assertFalse(handlers._poll_task.running)
            self.assertFalse(handlers._library_task.running)
            close.assert_awaited_once()


class ImageCacheTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await image_cache.close()
        self.addAsyncCleanup(image_cache.close)

    async def test_concurrent_requests_share_download_and_failure_is_not_cached(self):
        fetch = AsyncMock(return_value=b"image")
        result = await asyncio.gather(*(image_cache.get_image("url", fetch) for _ in range(5)))
        self.assertEqual(result, [b"image"] * 5)
        fetch.assert_awaited_once()
        fail = AsyncMock(side_effect=[None, b"recovered"])
        self.assertIsNone(await image_cache.get_image("failed", fail))
        self.assertEqual(await image_cache.get_image("failed", fail), b"recovered")
        self.assertEqual(fail.await_count, 2)

    async def test_expiry_byte_limit_and_large_item_not_cached(self):
        fetch = AsyncMock(return_value=b"abc")
        with patch.object(image_cache, "MAX_BYTES", 5), patch.object(image_cache, "TTL_SECONDS", 2), \
                patch.object(image_cache, "monotonic", return_value=100):
            await image_cache.get_image("a", fetch)
            await image_cache.get_image("b", fetch)
            self.assertNotIn("a", image_cache._items)
        with patch.object(image_cache, "monotonic", return_value=103):
            await image_cache.get_image("b", fetch)
        self.assertEqual(fetch.await_count, 3)
        with patch.object(image_cache, "MAX_ITEM_BYTES", 2):
            await image_cache.get_image("large", fetch)
            await image_cache.get_image("large", fetch)
        self.assertNotIn("large", image_cache._items)
        self.assertEqual(fetch.await_count, 5)

    async def test_cancel_one_waiter_keeps_shared_download_for_other_waiter(self):
        gate = asyncio.Event()
        async def fetch(url):
            await gate.wait()
            return b"image"
        first = asyncio.create_task(image_cache.get_image("url", fetch))
        second = asyncio.create_task(image_cache.get_image("url", fetch))
        await asyncio.sleep(0)
        first.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await first
        gate.set()
        self.assertEqual(await second, b"image")


if __name__ == "__main__":
    unittest.main()
