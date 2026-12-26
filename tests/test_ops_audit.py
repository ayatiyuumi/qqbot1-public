"""离线验证正常启动入口的巡检记录及写入失败隔离。"""

import asyncio
from contextlib import ExitStack
import json
from pathlib import Path
import runpy
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import nonebot

from src.bot_core import debug_runtime, free_listen_port, lifespan_guard, ops_audit


class OperationsAuditTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.log_path = Path(folder.name) / "operations.jsonl"
        p = patch.object(ops_audit, "LOG_PATH", self.log_path)
        p.start()
        self.addCleanup(p.stop)

    def _run_entrypoint(self, *, busy=(), server_error=None):
        driver = Mock()
        driver.on_startup.side_effect = lambda hook: hook
        driver.on_shutdown.side_effect = lambda hook: hook

        async def lifecycle():
            await driver.on_startup.call_args.args[0]()
            await driver.on_shutdown.call_args.args[0]()

        def serve():
            asyncio.run(lifecycle())
            if server_error is not None:
                raise server_error

        with ExitStack() as stack:
            for target, name, substitute in (
                (free_listen_port, "free_project_listen_port", Mock()),
                (free_listen_port, "listen_port_pids", Mock(return_value=busy)),
                (free_listen_port, "write_listen_lock", Mock()),
                (nonebot, "init", Mock()),
                (nonebot, "get_driver", Mock(return_value=driver)),
                (nonebot, "load_builtin_plugins", Mock()),
                (nonebot, "load_from_toml", Mock()),
                (nonebot, "run", serve),
                (debug_runtime, "install", Mock()),
                (lifespan_guard, "install_isolated_hooks", Mock()),
            ):
                stack.enter_context(patch.object(target, name, substitute))
            runpy.run_path(str(Path(__file__).resolve().parents[1] / "bot.py"), run_name="__main__")

    def _rows(self):
        return [json.loads(line) for line in self.log_path.read_text(encoding="utf-8").splitlines()]

    def test_startup_and_shutdown_share_one_run(self):
        self._run_entrypoint()
        rows = self._rows()
        self.assertEqual([r["stage"] for r in rows], ["startup", "startup_hook", "shutdown_hook", "stopped"])
        self.assertEqual(len({r["run_id"] for r in rows}), 1)

    def test_port_collision_and_server_exit_are_distinguished(self):
        with self.assertRaises(SystemExit):
            self._run_entrypoint(busy=(987654,))
        self.assertEqual(self._rows()[-1]["outcome"], "port_busy")
        self.assertNotIn("987654", self.log_path.read_text(encoding="utf-8"))
        with self.assertRaises(SystemExit):
            self._run_entrypoint(server_error=SystemExit(1))
        last = self._rows()[-1]
        self.assertEqual((last["stage"], last["outcome"], last["error_type"]),
                         ("server_run", "failed", "SystemExit"))

    def test_write_failure_does_not_escape_to_business_logic(self):
        with (
            patch.object(ops_audit, "_write_failure_reported", False),
            patch.object(ops_audit.RotatingLog, "write", side_effect=PermissionError("private detail")),
            self.assertLogs(ops_audit.__name__, level="WARNING") as logs,
        ):
            ops_audit.record("nonebot", "startup", "started")
            ops_audit.record("nonebot", "startup_hook")
        self.assertEqual(len(logs.output), 1)
        self.assertIn("PermissionError", logs.output[0])
        self.assertNotIn("private detail", logs.output[0])
