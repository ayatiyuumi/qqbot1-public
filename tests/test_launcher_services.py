"""外部服务回归：测试进程、模拟 HTTP 和临时文件，不访问真实账号。"""
import asyncio
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import tempfile
from types import SimpleNamespace, ModuleType
import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx
import nonebot
from src.bot_core import external_service as service, health
from src.bot_core.launcher_utils import ProcessLock, RotatingLog, new_status_path, read_status
from src.bot_core.napcat_process import find_instance
from tests.test_napcat_launcher import launcher, console


class LockAndLogTests(unittest.TestCase):
    def test_status_retention_keeps_active_entries_and_unrelated_files(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            unrelated = root / "test-notes.json"
            unrelated.write_text('{"state":"failed"}', encoding="utf-8")
            for i in range(12):
                path = root / f"test-{i:032x}.json"
                state = "started" if i == 0 else "failed"
                path.write_text(json.dumps({"state": state}), encoding="utf-8")
                os.utime(path, (10000 + i, 10000 + i))
            current = new_status_path(root, "test")
            self.assertEqual(current.parent, root)
            self.assertFalse(current.exists())
            self.assertTrue(unrelated.exists())
            self.assertTrue((root / f"test-{0:032x}.json").exists())
            self.assertFalse((root / f"test-{1:032x}.json").exists())
            self.assertEqual(len(list(root.iterdir())), 10)

    def test_lock_excludes_second_process_and_recovers_after_owner_exit(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "lock"
            first = ProcessLock(path)
            self.assertTrue(first.acquire())
            code = "from src.bot_core.launcher_utils import ProcessLock;import sys;l=ProcessLock(sys.argv[1]);print(l.acquire());l.close()"
            try:
                result = subprocess.run([sys.executable, "-c", code, str(path)], capture_output=True,
                    timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                self.assertEqual(result.stdout.strip(), b"False")
            finally:
                first.close()
            second = ProcessLock(path)
            self.assertTrue(second.acquire())
            second.close()

    def test_log_rotation_limits_size_and_preserves_utf8(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "service.log"
            writer = RotatingLog(path, max_bytes=128, backups=2)
            path.write_text("旧日志" * 100, encoding="utf-8")
            writer.write("中文检查\n" * 100)
            files = list(Path(folder).glob("service.log*"))
            self.assertLessEqual(len(files), 3)
            for file in files:
                self.assertLessEqual(file.stat().st_size, 128)
                file.read_text(encoding="utf-8")

    def test_two_service_runners_start_only_one_child(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            runner = Path(service.__file__).with_name("service_runner.py")
            command = [sys.executable, str(runner), "--cwd", str(root), "--log", str(root / "service.log"),
                "--lock", str(root / "service.lock")]
            fake = [sys.executable, "-c", "import time;print('test child',flush=True);time.sleep(1)"]
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            first = subprocess.Popen([*command, "--status", str(root / "one.json"), "--", *fake], creationflags=flags)
            try:
                # 等第一进程真的取得锁，再让第二个启动器竞争。
                import time
                deadline = time.monotonic() + 5
                while not (root / "one.json").exists() and time.monotonic() < deadline:
                    time.sleep(.01)
                second = subprocess.run([*command, "--status", str(root / "two.json"), "--", *fake],
                    creationflags=flags, timeout=5)
                self.assertEqual(second.returncode, 0)
                self.assertEqual(read_status(root / "two.json")["state"], "already_starting")
                self.assertEqual(first.wait(timeout=5), 0)
                self.assertEqual((root / "service.log").read_text().count("test child"), 1)
            finally:
                if first.poll() is None:
                    first.kill()
                    first.wait()

    def test_runner_reports_missing_executable_without_command_line(self):
        from src.bot_core.service_runner import run
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            self.assertEqual(run([str(root / "does-not-exist")], root, root / "log", root / "lock", root / "status"), 1)
            status = read_status(root / "status")
            self.assertEqual(status["state"], "failed")
            self.assertEqual(status["error_type"], "FileNotFoundError")
            self.assertNotIn("command", status)


class ProbeTests(unittest.IsolatedAsyncioTestCase):
    async def test_delayed_connection_refusal_still_allows_missing_service_startup(self):
        # Windows 的关闭端口可能超过一秒才返回连接拒绝；不能先超时并跳过启动。
        async def refuse(*args):
            await asyncio.sleep(1.1)
            raise ConnectionRefusedError()

        with patch.object(service.asyncio, "open_connection", side_effect=refuse), \
                patch.object(service.httpx, "AsyncClient") as client:
            result = await service.probe_service(1234, "rsshub")
        self.assertEqual(result.state, "absent")
        client.assert_not_called()

    async def probe(self, kind, handler):
        original = httpx.AsyncClient
        writer = SimpleNamespace(close=Mock(), wait_closed=AsyncMock())
        with patch.object(service.asyncio, "open_connection", AsyncMock(return_value=(None, writer))), \
             patch.object(service.httpx, "AsyncClient", side_effect=lambda **kw: original(transport=httpx.MockTransport(handler), **kw)):
            return await service.probe_service(1234, kind)

    async def test_identity_detects_new_and_legacy_rsshub(self):
        def new(request):
            return httpx.Response(200, json={"service": "qqbot1-rsshub", "status": "ready"})
        self.assertEqual((await self.probe("rsshub", new)).state, "ready")
        def legacy(request):
            return httpx.Response(404) if request.url.path != "/" else httpx.Response(200, text="<title>RSSHub</title>")
        result = await self.probe("rsshub", legacy)
        self.assertEqual(result.state, "ready")
        self.assertTrue(result.legacy)

    async def test_explicit_rss_loading_is_not_hidden_by_legacy_homepage(self):
        seen = []

        def pending(request):
            seen.append(request.url.path)
            if request.url.path == "/":
                return httpx.Response(200, text="<title>RSSHub</title>")
            return httpx.Response(200, json={"service": "qqbot1-rsshub", "status": "starting"})

        self.assertEqual((await self.probe("rsshub", pending)).state, "loading")
        self.assertEqual(seen, ["/_qqbot1/health"])

    async def test_error_after_connect_cannot_be_taken_as_an_empty_port(self):
        writer = SimpleNamespace(close=Mock(), wait_closed=AsyncMock(side_effect=ConnectionRefusedError))
        with patch.object(service.asyncio, "open_connection", AsyncMock(return_value=(None, writer))):
            self.assertEqual((await service.probe_service(1234, "gptsovits")).state, "unknown")

    async def test_service_disappearing_during_observation_is_not_restarted(self):
        item = service.ExternalService("fixture", kind="rsshub", port=1234, command=[], cwd=".",
                                       log_path="unused.log", logger=Mock())
        states = [service.ServiceProbe("ready"), service.ServiceProbe("absent")]
        with (
            patch.object(item, "_spawn") as spawn,
            patch.object(item, "_observe") as observe,
            patch.object(service, "probe_service", side_effect=states),
            patch.object(service.asyncio, "sleep", side_effect=[None, asyncio.CancelledError()]),
        ):
            with self.assertRaises(asyncio.CancelledError):
                await item._run()
        spawn.assert_not_called()
        self.assertEqual([call.args[0].state for call in observe.call_args_list], ["ready", "disconnected"])

    async def test_arbitrary_occupied_port_is_not_treated_as_ready(self):
        for kind in ("rsshub", "gptsovits"):
            result = await self.probe(kind, lambda req: httpx.Response(200, text="<title>Other service</title>"))
            self.assertEqual(result.state, "conflict")

    async def test_gpt_probe_only_reads_schema_and_matches_three_routes(self):
        requests = []
        def handler(request):
            requests.append((request.method, request.url.path))
            return httpx.Response(200, json={"paths": {key: {} for key in ("/tts", "/set_gpt_weights", "/set_sovits_weights")}})
        result = await self.probe("gptsovits", handler)
        self.assertEqual(result.state, "ready")
        self.assertEqual(requests, [("GET", "/openapi.json")])

    async def test_probe_failure_does_not_spawn_a_second_service(self):
        item = service.ExternalService("test_launcher", kind="rsshub", port=1234,
            command=[], cwd=".", log_path="unused.log", logger=Mock())
        with patch.object(service, "probe_service", AsyncMock(return_value=service.ServiceProbe("unknown", "TimeoutError"))), \
             patch.object(item, "_spawn") as spawn:
            item.start()
            await asyncio.sleep(.01)
            await item.stop()
            spawn.assert_not_called()
        self.assertEqual(health.snapshot()["plugins"]["test_launcher"]["gauges"]["service_state"], "unknown")

    async def test_shutdown_during_environment_setup_prevents_late_spawn(self):
        entered, release = threading.Event(), threading.Event()
        def environment():
            entered.set()
            release.wait(2)
            return {}
        with tempfile.TemporaryDirectory() as folder:
            item = service.ExternalService("cancel_test", kind="rsshub", port=1234,
                command=[], cwd=folder, log_path=Path(folder) / "log", logger=Mock(), env_factory=environment)
            with patch.object(service, "RUNTIME_DIR", Path(folder)), \
                 patch.object(service, "probe_service", AsyncMock(return_value=service.ServiceProbe("absent"))), \
                 patch.object(service.subprocess, "Popen") as spawn:
                item.start()
                self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                stop = asyncio.create_task(item.stop())
                await asyncio.sleep(.01)
                release.set()
                await stop
                spawn.assert_not_called()


class NapCatSafetyTests(unittest.TestCase):
    def test_timeout_is_unknown_not_absent(self):
        with patch("src.bot_core.napcat_process.subprocess.run", side_effect=subprocess.TimeoutExpired("query", 4)):
            result = find_instance(Path("NapCatWinBootMain.exe"), "12345")
        self.assertEqual(result.state, "unknown")
        self.assertEqual(result.error_type, "TimeoutExpired")

    def test_unknown_instance_aborts_auto_launch_after_retry(self):
        from src.bot_core.napcat_process import InstanceResult
        with patch.object(launcher.Path, "is_file", return_value=True), \
             patch.object(launcher, "_find_quick_login_account", return_value="12345"), \
             patch.object(launcher, "_existing_napcat_pid", return_value=InstanceResult("unknown")) as query, \
             patch.object(launcher.time, "sleep"), patch.object(launcher.subprocess, "Popen") as popen:
            launcher._launch_napcat()
            self.assertEqual(query.call_count, 2)
            popen.assert_not_called()

    def test_encoding_scanner_uses_native_api_without_tasklist(self):
        with patch.object(console, "project_boot_pids", return_value={123}) as native, \
             patch.object(console.subprocess, "run") as run:
            self.assertEqual(console._napcat_launcher_pids(), {123})
            native.assert_called_once_with(console._BOOT_PATH)
            run.assert_not_called()


class OopzStartupTests(unittest.IsolatedAsyncioTestCase):
    async def test_startup_returns_before_slow_login_and_shutdown_cancels_login(self):
        package = ModuleType("_oopz_lifecycle_test")
        package.__path__ = [str(Path(__file__).resolve().parents[1] / "src/plugins/oopz_monitor")]
        driver = SimpleNamespace(on_startup=lambda f:f, on_shutdown=lambda f:f)
        with patch.dict(sys.modules, {package.__name__: package}), patch.object(nonebot, "get_driver", return_value=driver):
            import importlib
            client = importlib.import_module(package.__name__ + ".client")
        entered = asyncio.Event()
        cancelled = asyncio.Event()
        async def login(**kwargs):
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        sdk = ModuleType("oopz_sdk")
        sdk.OopzBot = Mock()
        sdk.OopzConfig = Mock(return_value=SimpleNamespace(login_async=login))
        network = ModuleType("src.bot_core.oopz_network")
        network.use_system_dns = Mock()
        with patch.dict(sys.modules, {"oopz_sdk": sdk, "src.bot_core.oopz_network": network}), \
             patch.object(client.config, "_cfg", return_value="test-only"), \
             patch.object(client.config, "_load_config", return_value={"areas": []}):
            try:
                await asyncio.wait_for(client._start_oopz(), .1)
                await asyncio.wait_for(entered.wait(), 1)
                task = client._oopz_task
                await client._start_oopz()
                self.assertIs(client._oopz_task, task)
                sdk.OopzBot.assert_not_called()
            finally:
                await client._stop_oopz()
            self.assertTrue(cancelled.is_set())
            self.assertTrue(task.cancelled())


if __name__ == "__main__":
    unittest.main()
