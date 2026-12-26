"""先准备 NapCat 的 UTF-8 控制台，并提供后续编码修正。

NapCat 启动脚本里的 ``chcp 65001`` 只影响脚本所在控制台；启动器随后可能
给 QQ / NapCat 新建一个默认代码页 936 的控制台。这个独立进程负责连接到
NapCat 的控制台进行修正，避免让 NoneBot 的日志窗口也跟着切换代码页。
--launch 模式先创建正确编码的控制台，再启动 NapCat，防止最早的中文日志
先被 GBK 解码，等修复进程赶到时已经无法恢复。

此文件由独立 Python 进程执行。带 --launch 时先拿启动锁、复查实例、
准备控制台，再启动批处理；无参数时短期巡查本项目注入器的代码页。
两种锁分别防重复启动与重复巡查，状态文件只写阶段、PID 和安全异常名。
"""

import argparse
import ctypes
from pathlib import Path
import subprocess
import sys
import time

PROJECT_DIR = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(PROJECT_DIR))
from src.bot_core.launcher_utils import RUNTIME_DIR, ProcessLock, RotatingLog, write_status
from src.bot_core.napcat_process import find_instance, project_boot_pids
_BOOT_PATH = PROJECT_DIR.parent / "NapCat.Shell" / "NapCatWinBootMain.exe"


def _diagnostic(stage, error_type="", *, monitor=False):
    # 不记录子进程命令行、账号或 NapCat 输出中的 WebUI Token。
    filename = "napcat-encoding.log" if monitor else "napcat-helper.log"
    RotatingLog(RUNTIME_DIR / filename).write(f"{time.time():.0f} {stage} {error_type}\n")


# NapCat 通常几秒内启动；多等一会儿可覆盖慢启动和重试。
_WATCH_SECONDS = 180
_POLL_SECONDS = 0.5


def _napcat_launcher_pids() -> set[int]:
    """只找 NapCat 启动器进程，不碰普通桌面 QQ。"""
    return project_boot_pids(_BOOT_PATH)


def _set_console_output_utf8(pid: int) -> bool:
    """连接到指定启动器的控制台，并把输出代码页从 936 切到 65001。"""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    # 这个脚本由 DETACHED_PROCESS 启动，正常情况下没有自己的控制台。
    kernel32.FreeConsole()
    if not kernel32.AttachConsole(pid):
        return False
    try:
        return kernel32.GetConsoleOutputCP() == 65001 or bool(kernel32.SetConsoleOutputCP(65001))
    finally:
        kernel32.FreeConsole()


def main() -> None:
    """检查重建 / 重置的控制台，不能把某个 PID 永远标为已修复。"""
    lock = ProcessLock(RUNTIME_DIR / "napcat-encoding.lock")
    if not lock.acquire():
        return  # 热重启期间已有监视器，复用它，不叠加辅助进程。
    try:
        deadline = time.monotonic() + _WATCH_SECONDS
        while time.monotonic() < deadline:
            try:
                for pid in _napcat_launcher_pids():
                    _set_console_output_utf8(pid)
            except Exception as exc:
                _diagnostic("encoding_query_failed", type(exc).__name__, monitor=True)
            time.sleep(_POLL_SECONDS)
    finally:
        lock.close()


def _prepare_launch_console() -> None:
    """在 NapCat 输出第一行中文之前，为它准备好独立的 UTF-8 控制台。"""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    # 插件用 DETACHED_PROCESS 启动本脚本，因此这里不会改 NoneBot 的窗口。
    # 即使启动器已经有控制台，也可以沿用它（方便在隔离测试中验证）。
    if not kernel32.GetConsoleOutputCP() and not kernel32.AllocConsole():
        raise ctypes.WinError(ctypes.get_last_error())
    if not kernel32.SetConsoleOutputCP(65001):
        raise ctypes.WinError(ctypes.get_last_error())
    kernel32.SetConsoleTitleW("NapCat")


# 跨进程锁内再次核对已有实例，避免两个机器人在各自第一次检查后同时启动 NapCat。
# 先创建 UTF-8 控制台，再启动真实程序；修改代码页只能影响后续输出，不能修复已经显示的乱码。
def launch(launcher: Path, account: str | None = None, status_path=None) -> int:
    """锁覆盖二次实例检查和整个启动过程，两个 nb run 不能同时拉起 QQ。"""
    status_path = status_path or RUNTIME_DIR / "napcat-manual.json"
    lock = ProcessLock(RUNTIME_DIR / "napcat-launch.lock")
    if not lock.acquire():
        write_status(status_path, "already_starting")
        return 0
    try:
        if not launcher.is_file():
            raise FileNotFoundError(launcher)
        if account is not None and not account.isdigit():
            raise ValueError("NapCat 快速登录账号必须是数字")
        # 启动进程内部再检查一次，覆盖父进程检查后到启动前的竞争窗口。
        existing = find_instance(launcher.parent / "NapCatWinBootMain.exe", account)
        if existing.state == "found":
            write_status(status_path, "reused", pid=existing.pid)
            return 0
        if existing.state == "unknown":
            write_status(status_path, "failed", error_type=existing.error_type)
            _diagnostic("instance_query_unknown", existing.error_type)
            return 2
        _prepare_launch_console()
        suffix = f" {account}" if account else ""
        command = f'cmd.exe /d /s /c ""{launcher}"{suffix}"'
        with open("CONIN$", "rb", buffering=0) as console_in, \
             open("CONOUT$", "wb", buffering=0) as console_out:
            child = subprocess.Popen(command, cwd=str(launcher.parent),
                stdin=console_in, stdout=console_out, stderr=console_out,
                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
        write_status(status_path, "started", pid=child.pid)
        _diagnostic("launcher_started")
        # 备用监视器也是独立进程，它只检查本项目注入器，并且有单实例锁。
        subprocess.Popen([sys.executable, str(Path(__file__).resolve())],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=subprocess.DETACHED_PROCESS)
        code = child.wait()
        write_status(status_path, "exited", exit_code=code)
        _diagnostic("launcher_exited")
        return code
    except Exception as exc:
        write_status(status_path, "failed", error_type=type(exc).__name__)
        _diagnostic("launcher_failed", type(exc).__name__)
        return 1
    finally:
        lock.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="NapCat 独立 UTF-8 控制台")
    parser.add_argument("--launch", type=Path)
    parser.add_argument("--account")
    parser.add_argument("--status", type=Path)
    args = parser.parse_args()
    if args.launch:
        raise SystemExit(launch(args.launch, args.account, args.status))
    else:
        main()
