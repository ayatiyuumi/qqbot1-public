"""后台清理与旧限流配置不再生效的回归；只使用本地任务和临时文件，不启动机器人。"""
import asyncio
from contextlib import suppress
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from src.bot_core.background import BackgroundTask
from src.bot_core.workload import Gate


class BackgroundCleanupTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.started = asyncio.Event()
        self.cleaning = asyncio.Event()
        self.finish_cleanup = asyncio.Event()
        self.cleaned = asyncio.Event()
        self.managed = BackgroundTask("cleanup-regression")

        async def worker():
            self.started.set()
            try:
                await asyncio.Event().wait()
            finally:
                # 用事件暂停真正的清理，稳定重现 shutdown 与再次启动同时发生。
                self.cleaning.set()
                await self.finish_cleanup.wait()
                self.cleaned.set()

        self.worker = worker
        self.managed.start(worker)
        await asyncio.wait_for(self.started.wait(), 1)

    async def asyncTearDown(self):
        self.finish_cleanup.set()
        await self.managed.stop()

    async def test_start_waits_until_previous_cleanup_finishes(self):
        stopping = asyncio.create_task(self.managed.stop())
        try:
            await asyncio.wait_for(self.cleaning.wait(), 1)
            self.assertFalse(self.managed.start(self.worker))
            self.assertTrue(self.managed.running)
        finally:
            self.finish_cleanup.set()
            await stopping
        self.assertTrue(self.cleaned.is_set())
        self.assertFalse(self.managed.running)
        self.assertTrue(self.managed.start(self.worker))

    async def test_concurrent_stops_both_wait_for_one_cleanup(self):
        first = asyncio.create_task(self.managed.stop())
        second = None
        try:
            await asyncio.wait_for(self.cleaning.wait(), 1)
            second = asyncio.create_task(self.managed.stop())
            await asyncio.sleep(0)
            self.assertFalse(second.done())
            self.assertFalse(self.cleaned.is_set())
        finally:
            self.finish_cleanup.set()
            await first
            if second is not None:
                await second
        self.assertTrue(self.cleaned.is_set())

    async def test_cancelling_stop_repeatedly_does_not_interrupt_cleanup(self):
        stopping = asyncio.create_task(self.managed.stop())
        try:
            await asyncio.wait_for(self.cleaning.wait(), 1)
            for _ in range(2):
                stopping.cancel()
                await asyncio.sleep(0)
                self.assertFalse(stopping.done())
                self.assertTrue(self.managed.running)
            self.finish_cleanup.set()
            with self.assertRaises(asyncio.CancelledError):
                await stopping
            self.assertTrue(self.cleaned.is_set())
            self.assertFalse(self.managed.running)
        finally:
            self.finish_cleanup.set()
            with suppress(asyncio.CancelledError):
                await stopping

    async def test_cleanup_failure_is_logged_once_and_propagated(self):
        # 保留旧 stop 的异常语义：业务清理报错仍向调用方抛出，done 回调只记录一次。
        self.finish_cleanup.set()
        await self.managed.stop()
        logger = Mock()
        self.managed = BackgroundTask("failed-cleanup", logger)
        started = asyncio.Event()

        async def worker():
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                raise ValueError("cleanup failed")

        self.managed.start(worker)
        await asyncio.wait_for(started.wait(), 1)
        with self.assertRaisesRegex(ValueError, "cleanup failed"):
            await self.managed.stop()
        logger.error.assert_called_once()
        self.assertIn("failed-cleanup", logger.error.call_args.args[0])
        self.assertFalse(self.managed.running)


class RetiredWorkloadConfigTests(unittest.TestCase):
    def test_bad_encoding_in_retired_config_has_no_effect(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "limits.json"
            path.write_bytes(b"\xff\xfeinvalid-utf8")
            gate = Gate(config_path=path)
            records = [gate.acquire("video", "same-user", "same-group") for _ in range(3)]
            snapshot = gate.snapshot()
            self.assertEqual(snapshot["active"]["video"], 3)
            self.assertFalse(snapshot["limits_enabled"])
            self.assertNotIn("config_error", snapshot)
            for record in records:
                record.release()
            self.assertEqual(gate.active, {})

    def test_old_one_task_policy_cannot_reenable_business_limits(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "limits.json"
            path.write_text('{"video":[1,1,1,1]}', encoding="utf-8")
            gate = Gate(config_path=path)
            first = gate.acquire("video", "u", "g")
            second = gate.acquire("video", "u", "g")
            first.release()
            second.release()
            for _ in range(10):
                gate.acquire("video", "u", "g").release()
            self.assertEqual(gate.active, {})


if __name__ == "__main__":
    unittest.main()
