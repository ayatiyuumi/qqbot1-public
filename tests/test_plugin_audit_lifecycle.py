"""启动/停机同时发生时的回归；仅运行假任务，不创建服务进程。"""
import asyncio
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import AsyncMock, Mock, patch

from src.bot_core import external_service as service


class LauncherLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_rejected_start_during_stop_keeps_the_stop_flag_and_prevents_spawn(self):
        entered, release = threading.Event(), threading.Event()
        def environment():
            entered.set()
            release.wait(3)
            return {}
        with tempfile.TemporaryDirectory() as folder:
            item = service.ExternalService("offline_audit", kind="rsshub", port=1234,
                command=[], cwd=folder, log_path=Path(folder) / "log", logger=Mock(), env_factory=environment)
            with patch.object(service, "RUNTIME_DIR", Path(folder)), \
                    patch.object(service, "probe_service", AsyncMock(return_value=service.ServiceProbe("absent"))), \
                    patch.object(service.subprocess, "Popen") as spawn:
                self.assertTrue(item.start())
                try:
                    self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                    stop = asyncio.create_task(item.stop())
                    await asyncio.sleep(.01)
                    self.assertTrue(item.stopping.is_set())
                    self.assertFalse(item.start())
                    # 重复启动被拒绝以后，工作线程仍必须看到已停止。
                    self.assertTrue(item.stopping.is_set())
                finally:
                    release.set()
                    await item.stop()
                    if 'stop' in locals():
                        await stop
                spawn.assert_not_called()

    async def test_start_after_completed_stop_clears_flag_and_runs_again(self):
        item = service.ExternalService("offline_restart", kind="rsshub", port=1234,
            command=[], cwd=".", log_path="unused.log", logger=Mock())
        entered = asyncio.Event()
        async def worker():
            entered.set()
            await asyncio.Event().wait()
        with patch.object(item, "_run", worker):
            self.assertTrue(item.start())
            await entered.wait()
            await item.stop()
            self.assertTrue(item.stopping.is_set())
            entered.clear()
            self.assertTrue(item.start())
            self.assertFalse(item.stopping.is_set())
            await entered.wait()
            await item.stop()
