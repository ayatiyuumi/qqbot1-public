"""启动前释放端口：没有窗口的旧实例不再当成前台保护。不杀进程、不连端口。"""

from __future__ import annotations

import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from src.bot_core import free_listen_port as port


class ListenerIdentityTests(unittest.TestCase):
    def test_exact_local_address_and_port_only(self):
        output = """
          TCP 127.0.0.1:8081 0.0.0.0:0 LISTENING 123
          TCP 127.0.0.1:80810 0.0.0.0:0 LISTENING 456
          TCP 127.0.0.10:8081 0.0.0.0:0 LISTENING 789
          TCP 127.0.0.1:8081 0.0.0.0:0 LISTENING 123
          TCP [::1]:8081 [::]:0 LISTENING 234
          TCP 127.0.0.1:9090 127.0.0.1:8081 ESTABLISHED 444
        """
        self.assertEqual(port._parse_listeners(output, "127.0.0.1", 8081), [123])
        self.assertEqual(port._parse_listeners(output, "::1", 8081), [234])

    def test_exact_project_and_entrypoint_are_both_required(self):
        project = r"C:\Work Space\Nonebot\qqbot1"
        scripts = project + r"\.venv\Scripts"
        with (
            patch.object(port, "_PROJECT_MARKER", project),
            patch.object(port, "_VENV_MARKER", project + r"\.venv"),
        ):
            for command in (
                rf'"{scripts}\python.exe" -B .\bot.py',
                rf'python.exe "{project}\bot.py"',
                rf'"{scripts}\nb.exe" run -r',
                rf'"{scripts}\python.exe" -m nb_cli run',
            ):
                self.assertTrue(port._belongs_to_project(command), command)
            for command in (
                rf'"{scripts}\python.exe" maintenance.py',
                rf'"{scripts}\python.exe" sample.py bot.py',
                rf'python.exe "{project}-backup\bot.py"',
                rf'"{scripts}\nb.exe" plugin list', "python.exe bot.py",
                rf'"{scripts}\python.exe" -c "print(42)" bot.py', '"unclosed',
            ):
                self.assertFalse(port._belongs_to_project(command), command)

    def test_changed_listener_is_preserved_even_when_force_is_enabled(self):
        with (
            patch.object(port, "_listening_pids", side_effect=[[99001], [99001], [99001]]),
            patch.object(port, "_process_command_line", side_effect=["old", "new"]),
            patch.object(port, "_belongs_to_project", return_value=True),
            patch.object(port, "_lock_protects_pid", return_value=False),
            patch.object(port, "_force_enabled", return_value=True),
            patch.object(port, "_kill_pid_tree") as stop,
            patch("builtins.print"),
        ):
            self.assertEqual(port.free_project_listen_port(port=8081), [])
            stop.assert_not_called()

    def test_unknown_listener_never_exposes_command_line(self):
        with (
            patch.object(port, "_listening_pids", return_value=[99002]),
            patch.object(port, "_process_command_line", return_value="helper.exe hidden-example"),
            patch.object(port, "_kill_pid_tree") as stop,
            patch("builtins.print") as log,
        ):
            self.assertEqual(port.free_project_listen_port(port=8081), [])
            self.assertNotIn("hidden-example", str(log.call_args_list))
            stop.assert_not_called()

    def test_listener_lock_uses_temporary_location(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(port, "LOCK_PATH", Path(folder) / "lock.json"):
            port.write_listen_lock(pid=22, port=8081, interactive=True)
            self.assertTrue(port.read_listen_lock()["interactive"])
            self.assertEqual(port.read_listen_lock()["pid"], 22)


class LockProtectTests(unittest.TestCase):
    def _linked(self, pid: int) -> set[int]:
        if pid in (20, 10):
            return {20, 10, 9}
        return {pid}

    def test_open_window_stays_protected(self) -> None:
        lock = {"interactive": True, "pid": 10}
        with patch.object(port, "read_listen_lock", return_value=lock), patch.object(
            port, "_ancestor_pids", side_effect=self._linked
        ), patch.object(port, "_visible_window_pids", return_value={9}):
            self.assertTrue(port._lock_protects_pid(20))

    def test_orphan_without_window_is_not_protected(self) -> None:
        lock = {"interactive": True, "pid": 10}
        with patch.object(port, "read_listen_lock", return_value=lock), patch.object(
            port, "_ancestor_pids", side_effect=self._linked
        ), patch.object(port, "_visible_window_pids", return_value=set()):
            self.assertFalse(port._lock_protects_pid(20))

    def test_unknown_windows_stay_protected(self) -> None:
        lock = {"interactive": True, "pid": 10}
        with patch.object(port, "read_listen_lock", return_value=lock), patch.object(
            port, "_ancestor_pids", side_effect=self._linked
        ), patch.object(port, "_visible_window_pids", return_value=None):
            self.assertTrue(port._lock_protects_pid(20))

    def test_unrelated_pid_is_not_protected(self) -> None:
        lock = {"interactive": True, "pid": 10}
        with patch.object(port, "read_listen_lock", return_value=lock), patch.object(
            port, "_ancestor_pids", side_effect=self._linked
        ), patch.object(port, "_visible_window_pids", return_value={99}):
            self.assertFalse(port._lock_protects_pid(30))
