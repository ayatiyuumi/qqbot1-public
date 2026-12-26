# 后台任务生命周期回归：不请求网络，用真正的 asyncio 任务验证启动与取消。
# worker 的 finally 设置 cleaned_up，只有清理确实执行才算停止成功；任务取消不能只改一个标记。
import asyncio
import threading
import unittest

from src.bot_core.background import BackgroundTask, run_startup_worker


class BackgroundTaskTests(unittest.IsolatedAsyncioTestCase):
    async def test_start_is_idempotent_and_stop_cancels_task(self) -> None:
        started = 0
        cleaned_up = asyncio.Event()

        async def worker() -> None:
            nonlocal started
            started += 1
            try:
                await asyncio.Event().wait()
            finally:
                cleaned_up.set()

        managed = BackgroundTask("test-worker")

        self.assertTrue(managed.start(worker))
        self.assertFalse(managed.start(worker))
        await asyncio.sleep(0)
        self.assertEqual(started, 1)
        self.assertTrue(managed.running)

        await managed.stop()
        self.assertTrue(cleaned_up.is_set())
        self.assertFalse(managed.running)


class StartupWorkerTests(unittest.IsolatedAsyncioTestCase):
    async def test_repeated_cancel_still_waits_for_worker_and_preserves_cancellation(self):
        stopping = threading.Event()
        ready = threading.Event()
        release = threading.Event()
        done = threading.Event()

        def startup():
            ready.set()
            release.wait(2)
            done.set()

        task = asyncio.create_task(run_startup_worker(startup, stopping))
        try:
            self.assertTrue(await asyncio.to_thread(ready.wait, 2))
            task.cancel()
            await asyncio.sleep(0)
            task.cancel()
            await asyncio.sleep(0)
            self.assertTrue(stopping.is_set())
            self.assertFalse(task.done())
        finally:
            release.set()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(done.is_set())

    async def test_no_late_worker_after_shutdown(self):
        stopping = threading.Event()
        stopping.set()
        await run_startup_worker(lambda: self.fail("已关闭时不应创建启动线程"), stopping)


if __name__ == "__main__":
    unittest.main()
