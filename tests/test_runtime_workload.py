"""取消业务限流后的并行任务观测与线程收尾；不访问账号或运行数据。"""
import asyncio
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock
from src.bot_core.workload import Gate, run_blocking
from src.bot_core import health


class GateTests(unittest.TestCase):
    def setUp(self):
        self.gate = Gate()

    def test_same_user_can_start_work_in_multiple_categories(self):
        first = self.gate.acquire("ai", "u", "g")
        second = self.gate.acquire("search", "u", "g")
        self.assertEqual(self.gate.snapshot()["queries"], 2)
        first.release()
        first.release()
        self.assertEqual(self.gate.snapshot()["queries"], 1)
        self.assertEqual(self.gate.snapshot()["active"]["search"], 1)
        second.release()
        self.assertEqual(self.gate.active, {})

    def test_same_user_can_start_many_previews_in_one_or_multiple_groups(self):
        records = [self.gate.acquire("parser", "u", f"g{i % 2}", _user_scope="share_preview")
                   for i in range(20)]
        self.assertEqual(self.gate.snapshot()["active"]["parser"], 20)
        self.assertEqual(self.gate.snapshot()["queries"], 20)
        for record in records:
            record.release()
        self.assertEqual(self.gate.active, {})

    def test_many_friends_can_start_video_work_in_the_same_group(self):
        records = [self.gate.acquire("video", f"u{i}", "g") for i in range(8)]
        self.assertEqual(self.gate.snapshot()["active"]["video"], 8)
        for record in reversed(records):
            record.release()
        self.assertEqual(self.gate.active, {})

    def test_same_user_has_no_minute_request_quota_or_retained_history(self):
        for index in range(1100):
            self.gate.acquire("video", "u", "g", continuation=bool(index % 2)).release()
        self.assertEqual(self.gate.active, {})
        self.assertFalse(self.gate.snapshot()["limits_enabled"])
        self.assertFalse(hasattr(self.gate, "history"))

    def test_legacy_config_is_never_read(self):
        path = Mock()
        path.open.side_effect = AssertionError("旧限流配置不应被读取")
        gate = Gate(config_path=path)
        records = [gate.acquire("video", "u", "g") for _ in range(5)]
        self.assertEqual(gate.snapshot()["active"]["video"], 5)
        path.open.assert_not_called()
        for record in records:
            record.release()
        self.assertEqual(gate.active, {})

    def test_workflow_owner_still_requires_its_own_gate_and_user(self):
        owner = self.gate.acquire("parser", "u", _capacity=False)
        with self.assertRaises(ValueError):
            self.gate.acquire("ai", "other", _owner=owner)
        with self.assertRaises(ValueError):
            Gate().acquire("ai", "u", _owner=owner)
        phase = self.gate.acquire("ai", "u", _owner=owner)
        self.assertEqual(self.gate.snapshot()["queries"], 1)
        phase.release()
        owner.release()
        self.assertEqual(self.gate.active, {})

    def test_health_snapshot_does_not_reveal_identifiers(self):
        record = self.gate.acquire("video", "private-user", "private-group")
        snapshot = self.gate.snapshot()
        self.assertNotIn("private-user", repr(snapshot))
        self.assertNotIn("private-group", repr(snapshot))
        self.assertNotIn("policies", snapshot)
        record.release()

    def test_health_never_stores_exception_message(self):
        health.record("unit_health", "fetch", ok=False, error=RuntimeError("secret-url-token"))
        item = health.snapshot()["plugins"]["unit_health"]
        self.assertNotIn("secret-url-token", str(item))
        self.assertEqual(item["stages"]["fetch"]["consecutive_failures"], 1)
        health.record("unit_health", "fetch")
        self.assertEqual(health.snapshot()["plugins"]["unit_health"]["stages"]["fetch"]["consecutive_failures"], 0)


class CancellationTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancelled_worker_still_finishes_while_another_job_can_start(self):
        started, finish = threading.Event(), threading.Event()
        gate = Gate()
        first = gate.acquire("video", "u", "g")

        def worker():
            started.set()
            finish.wait(timeout=5)

        async def job():
            try:
                await run_blocking(worker)
            finally:
                first.release()

        task = asyncio.create_task(job())
        second = None
        try:
            self.assertTrue(await asyncio.to_thread(started.wait, 2))
            task.cancel()
            await asyncio.sleep(.01)
            self.assertFalse(task.done())
            second = gate.acquire("video", "u", "g")
            self.assertEqual(gate.snapshot()["active"]["video"], 2)
            finish.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertEqual(gate.snapshot()["active"]["video"], 1)
        finally:
            finish.set()
            await asyncio.gather(task, return_exceptions=True)
            if second:
                second.release()
        self.assertEqual(gate.active, {})
