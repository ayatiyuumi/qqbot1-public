"""摘要持久化、逐群开关、封口期间的新更新与原有确认机制。"""
import copy
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from src.bot_core.json_store import atomic_write_json
from src.bot_core.subscription_queue import PersistenceError, SubscriptionQueue, load_journal, rotate_target
from src.bot_core.subscription_digest import make_payload, policy


class DigestTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "journal.json"
        self.sub = {"uid": "1", "groups": [11, 22]}
        self.cfg = {"subscriptions": [self.sub]}
        self.config = SimpleNamespace(_load_config=lambda: self.cfg,
            _subscriptions=lambda cfg: cfg["subscriptions"],
            _load_state=lambda: load_journal(self.path, self.path.parent / "old.json", "last_guid"),
            _save_state=lambda state: atomic_write_json(self.path, state))
        self.sent = []
        async def sender(gid, sub, payload, cursor, ack, current):
            self.sent.append((gid, copy.deepcopy(payload), cursor))
            ack(1)
        self.queue = SubscriptionQueue("digest_test", self.config, sender, lambda: object())
        skip = patch("src.bot_core.subscription_queue.should_skip_push", return_value=False)
        skip.start()
        self.addCleanup(skip.stop)

    def add(self, text):
        state = self.config._load_state()
        self.queue.enqueue(state, self.sub, [{"text": text, "link": "https://example.com/" + text,
                                              "images": ["https://example.com/image/" + text]}])
        self.config._save_state(state)

    def due(self):
        state = self.config._load_state()
        for event in state["events"]:
            event["not_before"] = 0
            for target in event["targets"]:
                target["next_attempt_at"] = 0
        self.config._save_state(state)

    async def test_default_window_merges_and_restart_keeps_confirmation(self):
        self.add("one")
        self.add("two")
        await self.queue.drain()
        self.assertEqual(self.sent, [])
        self.assertEqual(len(self.config._load_state()["events"]), 2)
        self.due()
        restarted = SubscriptionQueue("digest_test", self.config, self.queue.sender, lambda: object())
        await restarted.drain()
        self.assertEqual([gid for gid, _, _ in self.sent], [11, 22])
        for _, payload, _ in self.sent:
            self.assertEqual(payload["digest_count"], 2)
            self.assertIn("https://example.com/two", payload["text"])
        await restarted.drain()
        self.assertEqual(len(self.sent), 2)

    async def test_one_group_disables_digest_independently(self):
        self.cfg["digest_groups"] = {"11": False}
        self.add("one")
        self.add("two")
        await self.queue.drain()
        self.assertEqual([(gid, p["text"]) for gid, p, _ in self.sent], [(11, "one"), (11, "two")])
        self.due()
        await self.queue.drain()
        self.assertEqual(self.sent[-1][0], 22)
        self.assertEqual(self.sent[-1][1]["digest_count"], 2)

    async def test_full_batch_is_bounded_and_later_batch_preserves_order(self):
        self.cfg["digest_max_items"] = 2
        self.sub["groups"] = [11]
        for text in ("one", "two", "three"):
            self.add(text)
        self.assertEqual([len(e["items"]) for e in self.config._load_state()["events"]], [2, 1])
        self.due()
        await self.queue.drain()
        self.assertEqual(self.sent[0][1]["digest_count"], 2)
        self.assertEqual(self.sent[1][1]["text"], "three")

    async def test_bulk_enqueue_starts_new_digests_after_resubscribe_or_seal(self):
        self.add("old")
        events = self.config._load_state()["events"]
        old_group_22 = next(e for e in events if e["targets"][0]["gid"] == "22")
        self.queue.seal(old_group_22["id"])
        rotate_target(self.sub, 11)

        state = self.config._load_state()
        self.queue.enqueue(state, self.sub, [{"text": "two"}, {"text": "three"}])
        self.config._save_state(state)
        self.due()
        await self.queue.drain()

        grouped = [(gid, payload["text"]) for gid, payload, _ in self.sent]
        digest = make_payload([{"text": "two"}, {"text": "three"}])["text"]
        self.assertEqual(grouped, [(22, "old"), (11, digest), (22, digest)])

    async def test_fresh_seal_reads_changes_made_while_previous_send_waited(self):
        self.add("one")
        # 第一群已经到窗口末尾，第二群仍可合并。
        state = self.config._load_state()
        state["events"][0]["not_before"] = 0
        self.config._save_state(state)
        real_sender = self.queue.sender
        clock = [time.time()]
        async def during_send(gid, *args):
            if gid == 11:
                self.add("two")
                clock[0] += 61
            await real_sender(gid, *args)
        self.queue.sender = during_send
        with patch("src.bot_core.subscription_queue.time.time", side_effect=lambda: clock[0]):
            await self.queue.drain()
        self.assertEqual(self.sent[1][0], 22)
        self.assertEqual(self.sent[1][1]["digest_count"], 2)
        self.assertEqual(len(self.config._load_state()["events"][-1]["items"]), 1)

    async def test_failed_seal_never_sends(self):
        self.add("one")
        self.due()
        self.config._save_state = lambda state: (_ for _ in ()).throw(OSError("full"))
        with self.assertRaises(PersistenceError):
            await self.queue.drain()
        self.assertEqual(self.sent, [])

    def test_single_item_retains_full_payload_and_invalid_policy_is_bounded(self):
        original = {"text": "x" * 3000, "images": ["a", "b"]}
        self.assertEqual(make_payload([original]), original)
        self.assertEqual(policy({"digest_window_seconds": 10000, "digest_max_items": "bad"}, 11), (True, 300, 8))
