"""临时日志和假发送器，验证失败重试、恢复、退订和静音，不连接 QQ。"""
import copy
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from src.bot_core.json_store import atomic_write_json
from src.bot_core.subscription_queue import (
    DeliverySkipped, PersistenceError, SubscriptionQueue, load_journal, rotate_target,
)


class QueueTests(unittest.IsolatedAsyncioTestCase):
    # 每个用例使用独立临时队列文件、可控制的时间和发送替身；重启场景只重新读取这份测试文件。
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "delivery.json"
        self.sub = {"uid": "123", "name": "Author", "groups": [1, 2]}
        self.cfg = {"subscriptions": [self.sub], "digest_groups": {"1": False, "2": False}}
        self.calls, self.failed_groups = [], {1}
        self.config = SimpleNamespace(
            _load_state=lambda: load_journal(self.path, self.path.parent / "state.json", "last_guid"),
            _save_state=lambda state: atomic_write_json(self.path, state),
            _load_config=lambda: self.cfg,
            _subscriptions=lambda cfg: cfg.get("subscriptions", []),
        )
        async def send(gid, sub, item, cursor, ack, current):
            if not current():
                self.fail_now("invalid target was sent")
            self.calls.append((gid, item["text"], cursor))
            if gid in self.failed_groups:
                raise RuntimeError("offline")
            ack(1)
        self.send = send
        self.queue = SubscriptionQueue("unit_queue", self.config, send, lambda: object())
        self.skip = patch("src.bot_core.subscription_queue.should_skip_push", return_value=False)
        self.skip.start()
        self.addCleanup(self.skip.stop)

    def add(self, text="new"):
        state = self.config._load_state()
        state["last_guid"]["123"] = text
        self.queue.enqueue(state, copy.deepcopy(self.sub), [{"text": text, "images": []}])
        self.config._save_state(state)

    def due(self):
        state = self.config._load_state()
        for event in state["events"]:
            for target in event["targets"]:
                target["next_attempt_at"] = 0
        self.config._save_state(state)

    async def test_unreadable_config_pauses_without_confusing_an_empty_subscription_list(self):
        self.add()
        before = self.path.read_bytes()
        self.failed_groups.clear()
        with patch.object(self.config, "_load_config", return_value={}):
            with self.assertRaises(PersistenceError):
                await self.queue.drain()
        self.assertEqual(self.path.read_bytes(), before)
        self.assertFalse(self.calls)
        await self.queue.drain()
        self.assertEqual([c[0] for c in self.calls], [1, 2])
        self.add("next")
        self.cfg["subscriptions"] = []
        await self.queue.drain()
        self.assertEqual(len(self.calls), 2)
        self.assertTrue(all(t["done"] for e in self.config._load_state()["events"] for t in e["targets"]))

    async def test_missing_groups_keeps_progress_but_explicit_empty_groups_cancels(self):
        from src.bot_core import subscription_config
        self.add()
        before = self.path.read_bytes()
        settings = self.path.with_name("config.json")
        self.failed_groups.clear()
        with patch.object(self.config, "_load_config", lambda: subscription_config.load_config(settings, "test")):
            atomic_write_json(settings, {"subscriptions": [{"uid": "123"}]})
            with self.assertRaises(PersistenceError):
                await self.queue.drain()
            self.assertEqual(self.path.read_bytes(), before)
            atomic_write_json(settings, {"subscriptions": [{"uid": "123", "groups": []}]})
            await self.queue.drain()
        self.assertFalse(self.calls)
        self.assertTrue(all(t["done"] for e in self.config._load_state()["events"] for t in e["targets"]))

    def test_broken_subscription_settings_are_preserved_when_an_admin_saves(self):
        from src.bot_core import subscription_config
        for blob in (
            b"bad", b'{"subscriptions": "not-a-list"}', b'{"subscriptions":[1]}',
            b'{"subscriptions":[{"groups":[1]}]}', b'{"subscriptions":[{"screen_name":123,"groups":[1]}]}',
            b'{"subscriptions":[{"uid":"123"}]}', b'{"subscriptions":[{"uid":"123","groups":[false]}]}',
            b'{"subscriptions":[{"screen_name":"test","groups":[1],"target_tokens":[]}]}',
        ):
            self.path.write_bytes(blob)
            self.assertEqual(subscription_config.load_config(self.path, "test"), {})
            with self.assertRaises(ValueError):
                subscription_config.save_config(self.path, self.cfg)
            self.assertEqual(self.path.read_bytes(), blob)

    def test_group_changes_preserve_unrelated_groups_and_renew_only_new_membership(self):
        from src.bot_core import subscription_config as settings
        tokens = {"1": "old", "2": "other"}
        sub = {"uid": 123, "groups": ["1", 1, "2"], "target_tokens": tokens}
        cfg = {"subscriptions": [sub]}
        self.assertFalse(settings.add_group(sub, 1))
        self.assertEqual(tokens["1"], "old")
        self.assertTrue(settings.remove_group(cfg, sub, 1))
        self.assertEqual(sub["groups"], ["2"])
        self.assertEqual(tokens, {"2": "other"})
        self.assertTrue(settings.add_group(sub, 1))
        self.assertNotEqual(tokens["1"], "old")
        self.assertEqual(tokens["2"], "other")
        settings.save_config(self.path, cfg)
        self.assertEqual(settings.load_config(self.path, "test"), cfg)

    async def test_invalid_progress_or_duplicate_targets_fail_before_any_send(self):
        self.add()
        state = self.config._load_state()
        for invalid in ({"done": "false"}, {"attempts": -1}, {"cursor": True}, {"next_attempt_at": "soon"}):
            changed = copy.deepcopy(state)
            changed["events"][0]["targets"][0].update(invalid)
            self.config._save_state(changed)
            with self.assertRaises(ValueError):
                await self.queue.drain()
        state["events"][0]["targets"] *= 2
        self.config._save_state(state)
        with self.assertRaises(ValueError):
            await self.queue.drain()
        self.assertFalse(self.calls)

    async def test_read_error_during_ack_is_not_a_network_retry(self):
        self.add()
        self.failed_groups.clear()
        async def send(gid, sub, item, cursor, ack, current):
            self.calls.append(gid)
            with patch.object(self.config, "_load_state", side_effect=OSError("busy")):
                ack(1)
        self.queue.sender = send
        with self.assertRaises(PersistenceError):
            await self.queue.drain()
        self.assertEqual(self.calls, [1])
        self.assertEqual(self.config._load_state()["events"][0]["targets"][0]["attempts"], 0)

    # 一群成功、另一群失败后模拟重启；成功群的确认应保留，重试只针对未完成目标。
    async def test_successful_group_not_repeated_after_failure_and_restart(self):
        self.add()
        await self.queue.drain()
        self.assertEqual([c[0] for c in self.calls], [1, 2])
        self.due()
        self.failed_groups.clear()
        restarted = SubscriptionQueue("unit_queue", self.config, self.send, lambda: object())
        await restarted.drain()
        self.assertEqual([c[0] for c in self.calls], [1, 2, 1])

    # 失败目标保持同来源的消息顺序，同时其它群仍可投递，避免一个目标阻塞所有订阅。
    async def test_failed_target_preserves_source_order_without_blocking_other_group(self):
        self.add("first")
        self.add("second")
        await self.queue.drain()
        self.assertEqual(self.calls, [(1, "first", 0), (2, "first", 0), (2, "second", 0)])
        self.due()
        self.failed_groups.clear()
        await self.queue.drain()
        self.assertEqual(self.calls[-2:], [(1, "first", 0), (1, "second", 0)])

    # 失败后先进入退避，受控时间未到期时不应立即重复请求发送。
    async def test_backoff_prevents_immediate_retry(self):
        self.add()
        await self.queue.drain()
        await self.queue.drain()
        self.assertEqual(len(self.calls), 2)

    async def test_round_budget_counts_attempts_and_skips_unsubscribed_group(self):
        self.sub["groups"] = list(range(1, 19))
        self.cfg["digest_groups"] = {str(gid): False for gid in self.sub["groups"]}
        self.failed_groups = {2}
        self.add()
        self.sub["groups"].remove(1)

        await self.queue.drain()
        self.assertEqual([gid for gid, _, _ in self.calls], list(range(2, 18)))

        await self.queue.drain()
        self.assertEqual([gid for gid, _, _ in self.calls], list(range(2, 19)))

    # 按当前队列策略，单目标达到三次失败后停止该项重试；检查不会永远占用待发队列。
    async def test_three_failures_drop_target(self):
        self.add()
        for _ in range(3):
            self.due()
            await self.queue.drain()
        self.due()
        await self.queue.drain()
        self.assertEqual(sum(c[0] == 1 for c in self.calls), 3)

    # 退订再订阅会更换目标代次 token；新订阅不能收到旧代次留下的通知。
    async def test_unsubscribe_and_readd_token_does_not_send_old_notification(self):
        self.add()
        rotate_target(self.sub, 1)
        self.failed_groups.clear()
        await self.queue.drain()
        self.assertEqual([c[0] for c in self.calls], [2])

    # 安静模式主动跳过的通知被消费，解除安静后不补发积压旧消息。
    async def test_quiet_consumes_then_does_not_backfill(self):
        self.add()
        with patch("src.bot_core.subscription_queue.should_skip_push", return_value=True):
            await self.queue.drain()
        self.failed_groups.clear()
        await self.queue.drain()
        self.assertEqual(self.calls, [])

    # Bot 离线属于暂时不可发送，应保留待发目标，不能误当成用户主动跳过。
    async def test_offline_bot_keeps_pending(self):
        self.add()
        self.queue.bot_provider = lambda: None
        await self.queue.drain()
        self.assertFalse(self.config._load_state()["events"][0]["targets"][0]["done"])

    # 过期通知在队列检查时淘汰，避免恢复运行后推送已经失去时效的历史更新。
    async def test_expired_items_are_not_sent(self):
        self.add()
        state = self.config._load_state()
        state["events"][0]["created_at"] = time.time() - 3601
        self.config._save_state(state)
        await self.queue.drain()
        self.assertEqual(self.calls, [])

    def test_prune_counts_dropped_pending_events_and_keeps_newest_in_order(self):
        state = self.config._load_state()
        items = [{"text": text} for text in ("expired", "completed", "overflow", "partial", "newest")]
        self.queue.enqueue(state, self.sub, items)
        expired, completed, _, partial, _ = state["events"]
        expired["created_at"] -= self.queue.ttl + 1
        for target in completed["targets"]:
            target["done"] = True
        partial["targets"][0]["done"] = True

        self.queue.limit = 2
        with self.assertLogs("src.bot_core.subscription_queue", level="WARNING") as logs:
            self.queue.prune(state)
        self.assertEqual([event["item"]["text"] for event in state["events"]], ["partial", "newest"])
        self.assertIn("丢弃 2 个", logs.output[0])

    # 一项通知可含多个片段；部分成功确认要持久化，重试时从未完成片段继续。
    async def test_partial_ack_survives_retry(self):
        async def partial(gid, sub, item, cursor, ack, current):
            self.calls.append((gid, cursor))
            if not cursor:
                ack(1)
                raise RuntimeError("image API failed")
            ack(2)
        self.queue.sender = partial
        self.sub["groups"] = [1]
        self.add()
        await self.queue.drain()
        self.due()
        await self.queue.drain()
        self.assertEqual(self.calls, [(1, 0), (1, 1)])

    async def test_resubscribe_during_send_consumes_target_after_partial_ack(self):
        async def send(gid, sub, item, cursor, ack, current):
            ack(1)
            if gid == 1:
                rotate_target(self.sub, gid)
            if not current():
                raise DeliverySkipped()
            ack(2)

        self.queue.sender = send
        self.add()
        await self.queue.drain()

        targets = self.config._load_state()["events"][0]["targets"]
        progress = [(t["gid"], t["cursor"], t["done"], t["attempts"]) for t in targets]
        self.assertEqual(progress, [("1", 1, True, 0), ("2", 2, True, 0)])

    # 成功确认落盘失败时应中止当前投递，避免继续发送更多无法可靠确认的目标。
    async def test_confirmation_write_failure_aborts_instead_of_continuing_other_group(self):
        self.add()
        self.failed_groups.clear()
        state = self.config._load_state()
        state["events"][0]["sealed"] = True
        self.config._save_state(state)
        self.config._save_state = lambda state: (_ for _ in ()).throw(OSError("disk full"))
        with self.assertRaises(PersistenceError):
            await self.queue.drain()
        self.assertEqual(len(self.calls), 1)

    # 旧格式迁移与损坏队列按受控分支处理，不能凭不完整状态把通知当作已安全发送。
    def test_migration_and_corruption_fail_closed(self):
        legacy = self.path.parent / "state.json"
        atomic_write_json(legacy, {"last_guid": {"123": "old"}})
        migrated = self.config._load_state()
        self.assertEqual(migrated["last_guid"], {"123": "old"})
        self.path.write_text("broken", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.config._load_state()

    async def test_left_group_drops_target_and_does_not_retry(self):
        class Gone(RuntimeError):
            def __init__(self):
                super().__init__("发送失败，你已被移出该群，请重新加群。")
                self.info = {"retcode": 1200, "wording": "发送失败，你已被移出该群，请重新加群。"}

        async def send(gid, sub, item, cursor, ack, current):
            self.calls.append((gid, item["text"], cursor))
            if gid in self.failed_groups:
                raise Gone()
            ack(1)

        self.queue.sender = send
        dropped = []
        with patch("src.bot_core.subscription_queue.drop_push_target", side_effect=lambda gid: dropped.append(gid)):
            self.add()
            await self.queue.drain()
            self.due()
            await self.queue.drain()
        self.assertEqual(dropped, ["1"])
        self.assertEqual(sum(call[0] == 1 for call in self.calls), 1)
        state = self.config._load_state()
        pending = [
            target for event in state["events"] for target in event["targets"]
            if target["gid"] == "1" and not target["done"]
        ]
        self.assertEqual(pending, [])

    async def test_retcode_1200_without_leave_wording_still_retries(self):
        class ParseFailed(RuntimeError):
            def __init__(self):
                super().__init__("消息体无法解析")
                self.info = {"retcode": 1200, "wording": "消息体无法解析"}

        async def send(gid, sub, item, cursor, ack, current):
            self.calls.append(gid)
            if gid in self.failed_groups:
                raise ParseFailed()
            ack(1)

        self.queue.sender = send
        with patch("src.bot_core.subscription_queue.drop_push_target") as drop:
            self.add()
            await self.queue.drain()
            self.due()
            self.failed_groups.clear()
            await self.queue.drain()
        drop.assert_not_called()
        self.assertEqual(self.calls.count(1), 2)

    # 队列只持久化发送所需字段，不保存来源凭证；历史记录数量也要有上限。
    def test_payload_excludes_feed_credentials_and_limits_history(self):
        self.sub["feed_url"] = "https://test.example/feed?token=private-secret"
        self.add()
        self.assertNotIn("private-secret", self.path.read_text(encoding="utf-8"))
