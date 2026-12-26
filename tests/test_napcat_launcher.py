"""验证 NapCat 的启动编码和实例识别；不用真实账号，也不启动 QQ。"""
import asyncio
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from src.bot_core.napcat_process import InstanceResult

import nonebot

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "src/plugins/napcat_launcher"


def load_module(name, filename):
    spec = importlib.util.spec_from_file_location(name, PLUGIN / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


with patch.object(nonebot, "get_driver", return_value=SimpleNamespace(on_startup=lambda f: f,
    on_shutdown=lambda f:f, on_bot_connect=lambda f:f, on_bot_disconnect=lambda f:f)):
    launcher = load_module("_napcat_launcher_test", "__init__.py")
console = load_module("_napcat_console_test", "console_utf8.py")


class NapCatLauncherTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.temp = Path(folder.name)
        for module in (launcher, console):
            p = patch.object(module, "RUNTIME_DIR", self.temp)
            p.start()
            self.addCleanup(p.stop)
        for p in (
            patch.object(launcher.ops_audit, "LOG_PATH", self.temp / "operations.jsonl"),
            patch.object(launcher, "_reconnect_timers", {}),
            patch.object(launcher, "_shutdown", type(launcher._shutdown)()),
            patch.object(launcher, "_qr_stop", type(launcher._qr_stop)()),
            patch.object(launcher, "_launcher_process", None),
            patch.object(launcher, "_status_path", None),
        ):
            p.start()
            self.addCleanup(p.stop)

    def test_existing_instance_requires_project_path_and_exact_account(self):
        expected = str(launcher.NAPCAT_DIR / "NapCatWinBootMain.exe")
        records = [
            {"ProcessId": 1, "ExecutablePath": r"C:\other\NapCatWinBootMain.exe", "CommandLine": "boot 12345"},
            {"ProcessId": 2, "ExecutablePath": expected, "CommandLine": "boot 123456"},
            {"ProcessId": 3, "ExecutablePath": expected, "CommandLine": 'boot "12345"'},
        ]
        result = SimpleNamespace(returncode=0, stdout=json.dumps(records))
        with patch.object(launcher.subprocess, "run", return_value=result):
            self.assertEqual(launcher._existing_napcat_pid("12345").pid, 3)
            self.assertEqual(launcher._existing_napcat_pid("99999").state, "absent")

    def test_existing_instance_is_kept_without_launching_or_qr_watcher(self):
        with patch.object(launcher.Path, "is_file", return_value=True), \
             patch.object(launcher, "_find_quick_login_account", return_value="12345"), \
             patch.object(launcher, "_existing_napcat_pid", return_value=InstanceResult("found", 123)), \
             patch.object(launcher, "_fix_napcat_console_encoding") as fix, \
             patch.object(launcher.subprocess, "Popen") as popen, \
             patch.object(launcher.threading, "Thread") as thread:
            launcher._napcat_was_already_running = False
            launcher._launch_napcat()
            fix.assert_called_once()
            popen.assert_not_called()
            thread.assert_not_called()
            self.assertTrue(launcher._napcat_was_already_running)

    def test_fresh_instance_uses_utf8_helper_before_batch(self):
        with patch.object(launcher.Path, "is_file", return_value=True), \
             patch.object(launcher, "_find_quick_login_account", return_value="12345"), \
             patch.object(launcher, "_existing_napcat_pid", return_value=InstanceResult("absent")), \
             patch.object(launcher, "_qr_code_signature", return_value=None), \
             patch.object(launcher.subprocess, "Popen") as popen, \
             patch.object(launcher.threading, "Thread"):
            launcher._launch_napcat()
            args = popen.call_args.args[0]
            self.assertEqual(args[:2], [sys.executable, str(launcher._CONSOLE_UTF8_HELPER)])
            self.assertEqual(args[2:4], ["--launch", str(launcher._LAUNCHER)])
            self.assertIn("--status", args)
            self.assertEqual(args[-2:], ["--account", "12345"])

    def test_watch_rechecks_same_pid_instead_of_remembering_first_success(self):
        with patch.object(console, "_WATCH_SECONDS", 2), \
             patch.object(console.time, "monotonic", side_effect=[0, 0, 1, 2]), \
             patch.object(console.time, "sleep"), \
             patch.object(console, "_napcat_launcher_pids", return_value={123}), \
             patch.object(console, "_set_console_output_utf8", return_value=True) as fix:
            console.main()
            self.assertEqual(fix.call_count, 2)

    @unittest.skipUnless(os.name == "nt", "Windows 控制台集成检查")
    def test_real_hidden_console_is_utf8_before_child_first_output_with_spaced_path(self):
        # 创建一个隐藏的测试控制台，替身批处理只运行 Python，不启动 NapCat。
        # 中文和空格目录同时检查 CMD /s /c 引号是否正确。
        with tempfile.TemporaryDirectory(prefix="napcat-test-") as folder:
            base = Path(folder) / "中文 空格目录"
            base.mkdir()
            result_path = base / "result.json"
            child_path = base / "child.py"
            child_path.write_text(
                "import ctypes,json,sys,os\n"
                "from pathlib import Path\n"
                "k=ctypes.WinDLL('kernel32')\n"
                "Path(sys.argv[1]).write_text(json.dumps({'cp':k.GetConsoleOutputCP(),"
                "'account':sys.argv[2]}),encoding='utf-8')\n"
                "os.write(1, '\\u4e2d\\u6587\\u542f\\u52a8\\u68c0\\u67e5\\n'.encode('utf-8'))\n",
                encoding="utf-8",
            )
            bat = base / "launcher.bat"
            bat.write_text(f'@echo off\n"{sys.executable}" "{child_path}" "{result_path}" %1\n', encoding="utf-8")
            code = (
                "import importlib.util,sys\nfrom pathlib import Path\nfrom unittest.mock import patch\n"
                "s=importlib.util.spec_from_file_location('helper',sys.argv[1])\n"
                "m=importlib.util.module_from_spec(s);s.loader.exec_module(m)\n"
                "m.RUNTIME_DIR=Path(sys.argv[3]).parent\n"
                "from src.bot_core.napcat_process import InstanceResult\n"
                "m.find_instance=lambda *a:InstanceResult('absent')\n"
                "popen=m.subprocess.Popen\ncount=0\n"
                "def spawn(*a,**kw):\n global count\n count+=1\n"
                " if count==1: return popen(*a,**kw)\n return None\n"
                "with patch.object(m.subprocess,'Popen',side_effect=spawn):\n"
                " m.launch(Path(sys.argv[2]),'12345')\n"
                "import ctypes,json\nfrom ctypes import wintypes\n"
                "class Coord(ctypes.Structure):\n _fields_=[('x',ctypes.c_short),('y',ctypes.c_short)]\n"
                "k=ctypes.WinDLL('kernel32',use_last_error=True)\n"
                "k.CreateFileW.restype=wintypes.HANDLE\n"
                "h=k.CreateFileW('CONOUT$',0x80000000,3,None,3,0,None)\n"
                "b=ctypes.create_unicode_buffer(4096);n=ctypes.c_ulong()\n"
                "ok=k.ReadConsoleOutputCharacterW(ctypes.c_void_p(h),b,4096,Coord(0,0),ctypes.byref(n))\n"
                "k.CloseHandle(ctypes.c_void_p(h))\n"
                "p=Path(sys.argv[3]);r=json.loads(p.read_text(encoding='utf-8'))\n"
                "r['chinese_ok']=bool(ok and '\\u4e2d\\u6587\\u542f\\u52a8\\u68c0\\u67e5' in b.value)\n"
                "p.write_text(json.dumps(r),encoding='utf-8')\n"
            )
            startup = subprocess.STARTUPINFO()
            startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startup.wShowWindow = 0
            result = subprocess.run(
                [sys.executable, "-c", code, str(PLUGIN / "console_utf8.py"), str(bat), str(result_path)],
                creationflags=subprocess.CREATE_NEW_CONSOLE, startupinfo=startup,
                capture_output=True, timeout=15,
            )
            self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
            self.assertEqual(json.loads(result_path.read_text(encoding="utf-8")),
                {"cp": 65001, "account": "12345", "chinese_ok": True})

    def test_startup_connect_does_not_notify(self):
        launcher._target_account = "10002"
        launcher._saw_disconnect = False
        launcher._napcat_was_already_running = False
        bot = SimpleNamespace(self_id="10002")
        with patch.object(launcher, "notify_connection") as notify,              patch.object(launcher.health, "service_state"),              patch.object(launcher.health, "record"):
            asyncio.run(launcher._on_bot_connect(bot))
            notify.assert_not_called()
            self.assertFalse(launcher._saw_disconnect)

    def test_disconnect_then_reconnect_notifies_both(self):
        launcher._target_account = "10002"
        launcher._saw_disconnect = False
        launcher._napcat_was_already_running = False
        bot = SimpleNamespace(self_id="10002")
        with patch.object(launcher, "notify_connection") as notify,              patch.object(launcher.health, "service_state"),              patch.object(launcher.health, "record"):
            asyncio.run(launcher._on_bot_disconnect(bot))
            self.assertTrue(launcher._saw_disconnect)
            asyncio.run(launcher._on_bot_connect(bot))
            self.assertFalse(launcher._saw_disconnect)
            self.assertEqual(
                [call.args[0] for call in notify.call_args_list],
                ["NapCat 连接已断开", "NapCat 已重新连接"],
            )

    def test_reconnect_timeout_and_recovery_share_one_incident(self):
        async def observe():
            bot = SimpleNamespace(self_id="audit-account-marker")
            await launcher._on_bot_disconnect(bot)
            await launcher._on_bot_disconnect(bot)
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            await launcher._on_bot_connect(bot)

        with (
            patch.object(launcher, "_target_account", None),
            patch.object(launcher, "_RECONNECT_OBSERVE_SECONDS", 0),
            patch.object(launcher, "notify_connection"),
            patch.object(launcher.health, "record"),
            patch.object(launcher.health, "service_state"),
        ):
            asyncio.run(observe())
        raw = launcher.ops_audit.LOG_PATH.read_text(encoding="utf-8")
        rows = [json.loads(line) for line in raw.splitlines()]
        self.assertEqual([(r["stage"], r["outcome"]) for r in rows], [
            ("disconnect", "observed"), ("reconnect", "timeout"), ("reconnect", "ok"),
        ])
        self.assertEqual(len({r["task_id"] for r in rows}), 1)
        self.assertNotIn("audit-account-marker", raw)

    def test_helper_failure_stops_qr_watcher_without_a_second_launch(self):
        with (
            patch.object(launcher, "_find_quick_login_account", return_value=None),
            patch.object(launcher, "_existing_napcat_pid", return_value=InstanceResult("absent")),
            patch.object(launcher, "_bot_is_connected", return_value=False),
            patch.object(launcher, "_qq_is_running", return_value=False),
            patch.object(launcher, "_launcher_process", SimpleNamespace(poll=lambda: 9)),
            patch.object(launcher, "_launch_napcat") as launch,
            patch.object(launcher.health, "service_state") as state,
            patch.object(launcher.health, "record"),
        ):
            asyncio.run(launcher._observe_napcat())
        launch.assert_called_once()
        self.assertTrue(launcher._qr_stop.is_set())
        state.assert_called_with("napcat_launcher", "failed", error_type="LauncherExited", exit_code=9)

    def test_initial_connection_timeout_has_its_own_stage(self):
        with (
            patch.object(launcher, "_find_quick_login_account", return_value=None),
            patch.object(launcher, "_existing_napcat_pid", return_value=InstanceResult("absent")),
            patch.object(launcher, "_bot_is_connected", return_value=False),
            patch.object(launcher, "_qq_is_running", return_value=False),
            patch.object(launcher, "_launch_napcat"),
            patch.object(launcher, "_QR_WATCH_SECONDS", 0),
            patch.object(launcher.health, "service_state"),
        ):
            asyncio.run(launcher._observe_napcat())
        row = json.loads(launcher.ops_audit.LOG_PATH.read_text(encoding="utf-8"))
        self.assertEqual((row["stage"], row["outcome"]), ("initial_connect", "timeout"))

    def test_shutdown_cancels_pending_reconnect_observation(self):
        async def observe():
            await launcher._on_bot_disconnect(SimpleNamespace(self_id="12345"))
            _, timer = launcher._reconnect_timers["12345"]
            await launcher._stop_napcat_observation()
            self.assertTrue(timer.cancelled())
            self.assertFalse(launcher._reconnect_timers)

        with (
            patch.object(launcher, "_target_account", None),
            patch.object(launcher, "notify_connection"),
            patch.object(launcher.health, "record"),
            patch.object(launcher.health, "service_state"),
        ):
            asyncio.run(observe())


    def test_preexisting_napcat_first_connect_notifies(self):
        launcher._target_account = "10002"
        launcher._saw_disconnect = False
        launcher._napcat_was_already_running = True
        bot = SimpleNamespace(self_id="10002")
        with patch.object(launcher, "notify_connection") as notify,              patch.object(launcher.health, "service_state"),              patch.object(launcher.health, "record"):
            asyncio.run(launcher._on_bot_connect(bot))
            notify.assert_called_once_with("NapCat 已重新连接", notify.call_args.args[1])
            self.assertFalse(launcher._saw_disconnect)
            self.assertFalse(launcher._napcat_was_already_running)

    def test_other_account_does_not_notify(self):
        launcher._target_account = "10002"
        launcher._saw_disconnect = False
        launcher._napcat_was_already_running = False
        other = SimpleNamespace(self_id="12345")
        with patch.object(launcher, "notify_connection") as notify,              patch.object(launcher.health, "service_state"),              patch.object(launcher.health, "record"):
            asyncio.run(launcher._on_bot_disconnect(other))
            asyncio.run(launcher._on_bot_connect(other))
            notify.assert_not_called()
            self.assertFalse(launcher._saw_disconnect)


    def test_discover_prefers_boot_pid(self):
        from src.plugins.napcat_launcher import notify as napcat_notify
        with patch.object(napcat_notify, "_window_pid_named_napcat", return_value=None), \
             patch.object(napcat_notify.subprocess, "check_output", return_value='"NapCatWinBootMain.exe","29760","Console","1","1000 K"\n'):
            self.assertEqual(napcat_notify.discover_napcat_console_pids(), [29760])
            self.assertEqual(napcat_notify.discover_napcat_console_pids(preferred=29760), [29760])

    def test_notice_copy_mentions_account(self):
        from src.plugins.napcat_launcher.notify import disconnect_notice, reconnect_notice
        title, body = disconnect_notice("10002")
        self.assertEqual(title, "NapCat 连接已断开")
        self.assertIn("10002", body)
        title, body = reconnect_notice("10002")
        self.assertEqual(title, "NapCat 已重新连接")
        self.assertIn("10002", body)


class NapCatConsoleNotificationTests(unittest.TestCase):
    def test_writer_uses_hidden_child_without_touching_bot_console(self):
        from src.plugins.napcat_launcher import notify

        with patch.object(notify.ctypes, "WinDLL", side_effect=AssertionError("bot console must stay attached")), \
             patch.object(notify.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run:
            self.assertTrue(notify._write_to_console_pid(123, "重连提示🙂"))
        self.assertEqual(run.call_args.args[0], [sys.executable, str(notify._CONSOLE_WRITER), "123"])
        self.assertEqual(run.call_args.kwargs["input"], "重连提示🙂".encode("utf-8"))
        self.assertEqual(run.call_args.kwargs["creationflags"], subprocess.CREATE_NO_WINDOW)
        self.assertEqual(run.call_args.kwargs["timeout"], 5)
        self.assertIs(run.call_args.kwargs["stdout"], subprocess.DEVNULL)
        self.assertIs(run.call_args.kwargs["stderr"], subprocess.DEVNULL)

    def test_writer_failures_are_bounded_and_report_failure(self):
        from src.plugins.napcat_launcher import notify

        for result in (SimpleNamespace(returncode=1), subprocess.TimeoutExpired("console-helper", 5), OSError()):
            with self.subTest(result=result), patch.object(notify.subprocess, "run") as run:
                if isinstance(result, Exception):
                    run.side_effect = result
                else:
                    run.return_value = result
                self.assertFalse(notify._write_to_console_pid(123, "重连提示"))
        with patch.object(notify.subprocess, "run") as run:
            self.assertFalse(notify._write_to_console_pid(0, "重连提示"))
            self.assertFalse(notify._write_to_console_pid(123, "x" * 8193))
            run.assert_not_called()

    @unittest.skipUnless(os.name == "nt", "Windows 控制台与 Ctrl+C 集成检查")
    def test_real_notifications_keep_parent_console_output_and_ctrl_c(self):
        # 两个隐藏的测试控制台模拟 bot / NapCat，不连接 QQ、不触碰运行中的 bot。
        code = r'''
import ctypes, importlib.util, json, os, signal, site, subprocess, sys, threading, time
from ctypes import wintypes as w
from pathlib import Path
site.addsitedir(sys.argv[1])
spec=importlib.util.spec_from_file_location('notify_under_test', sys.argv[2])
notify=importlib.util.module_from_spec(spec); spec.loader.exec_module(notify)
helper_results=[]; real_run=subprocess.run
def record_helper(*args,**kwargs):
    kwargs['stderr']=subprocess.PIPE
    result=real_run(*args,**kwargs)
    helper_results.append({'code':result.returncode,'error':result.stderr.decode(errors='replace')[:500]})
    return result
notify.subprocess.run=record_helper
base=Path(sys.argv[3]); ready=base/'ready'; stop=base/'stop'; target_result=base/'target.json'
startup=subprocess.STARTUPINFO(); startup.dwFlags|=subprocess.STARTF_USESHOWWINDOW; startup.wShowWindow=0
target_code=r"""
import ctypes,json,os,sys,time
from ctypes import wintypes as w
from pathlib import Path
base=Path(sys.argv[1]); (base/'ready').write_text(str(os.getpid()))
deadline=time.monotonic()+12
while not (base/'stop').exists() and time.monotonic()<deadline: time.sleep(.02)
class Coord(ctypes.Structure): _fields_=[('x',w.SHORT),('y',w.SHORT)]
k=ctypes.WinDLL('kernel32'); k.CreateFileW.restype=w.HANDLE
h=k.CreateFileW('CONOUT$',0x80000000,3,None,3,0,None)
text=ctypes.create_unicode_buffer(4096); count=w.DWORD()
ok=k.ReadConsoleOutputCharacterW(ctypes.c_void_p(h),text,4096,Coord(0,0),ctypes.byref(count))
k.CloseHandle(ctypes.c_void_p(h))
(base/'target.json').write_text(json.dumps({'read':bool(ok),'text':text.value}),encoding='utf-8')
"""
target=subprocess.Popen([sys.executable,'-c',target_code,str(base)],creationflags=subprocess.CREATE_NEW_CONSOLE,
                        startupinfo=startup,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
try:
    deadline=time.monotonic()+5
    while not ready.exists() and time.monotonic()<deadline: time.sleep(.02)
    target_pid=int(ready.read_text())
    k=ctypes.WinDLL('kernel32'); k.GetConsoleWindow.restype=w.HWND
    before=k.GetConsoleWindow()
    got_ctrl_c=threading.Event()
    signal.signal(signal.SIGINT,lambda *args:got_ctrl_c.set())
    k.SetConsoleCtrlHandler(None,False)
    first=notify._write_to_console_pid(target_pid,'重连测试\r\n')
    second=notify._write_to_console_pid(target_pid,'断线测试\r\n')
    after=k.GetConsoleWindow()
    pids=(w.DWORD*32)(); count=k.GetConsoleProcessList(pids,32)
    k.CreateFileW.restype=w.HANDLE
    h=k.CreateFileW('CONOUT$',0x40000000,3,None,3,0,None); written=w.DWORD()
    output_ok=bool(k.WriteConsoleW(ctypes.c_void_p(h),'BOT STILL ATTACHED',18,ctypes.byref(written),None))
    k.CloseHandle(ctypes.c_void_p(h))
    sent=bool(k.GenerateConsoleCtrlEvent(0,0))
    deadline=time.monotonic()+3
    while not got_ctrl_c.is_set() and time.monotonic()<deadline: time.sleep(.02)
    stop.touch(); _,err=target.communicate(timeout=5)
    result={'notifications':first and second,'same_console':bool(before and before==after),
            'console_member':os.getpid() in list(pids)[:count],'output_ok':output_ok,
            'ctrl_c_received':sent and got_ctrl_c.is_set(),
            'helper_results':helper_results,'target':json.loads(target_result.read_text(encoding='utf-8'))}
    (base/'result.json').write_text(json.dumps(result),encoding='utf-8')
finally:
    if target.poll() is None: target.kill(); target.communicate(timeout=5)
'''
        with tempfile.TemporaryDirectory() as folder:
            startup = subprocess.STARTUPINFO()
            startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startup.wShowWindow = 0
            result = subprocess.run(
                [sys._base_executable, "-c", code, str(Path(sys.prefix) / "Lib/site-packages"),
                 str(PLUGIN / "notify.py"), folder],
                creationflags=subprocess.CREATE_NEW_CONSOLE, startupinfo=startup,
                capture_output=True, timeout=25,
            )
            self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
            report = json.loads((Path(folder) / "result.json").read_text(encoding="utf-8"))
            for field in ("notifications", "same_console", "console_member", "output_ok", "ctrl_c_received"):
                self.assertTrue(report[field], report)
            self.assertTrue(report["target"]["read"])
            self.assertIn("重连测试", report["target"]["text"])
            self.assertIn("断线测试", report["target"]["text"])


if __name__ == "__main__":
    unittest.main()
