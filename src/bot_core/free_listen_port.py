"""启动前释放本项目占用的监听端口，避免 WinError 10048。

只处理命令行能同时确认本项目路径和机器人启动入口的旧实例
且正在 LISTEN 指定地址的进程；拿不到命令行或对不上标记时不杀，只告警。
供 bot.py（nb run 入口）与 start_all.bat 共用。
"""
from __future__ import annotations

import json
import ntpath
import os
import shlex
from pathlib import Path
import socket
import sys
import subprocess
import time

if __package__:
    from .json_store import atomic_write_json
else:
    from json_store import atomic_write_json

# 本文件在 src/bot_core/，parents[2] 是项目根 qqbot1
PROJECT_ROOT = Path(__file__).resolve().parents[2]
_VENV_MARKER = str((PROJECT_ROOT / ".venv").resolve())
_PROJECT_MARKER = str(PROJECT_ROOT.resolve())
LOCK_PATH = PROJECT_ROOT / ".runtime" / "nb_listen.lock"
FORCE_ENV = "QQBOT_FORCE_FREE_PORT"


def _read_port_from_env_files(default: int = 8081) -> int:
    """从 .env.prod / .env 读 PORT；读不到或非法时用 default。"""
    for name in (".env.prod", ".env"):
        path = PROJECT_ROOT / name
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for line in text.splitlines():
            raw = line.strip()
            if not raw or raw.startswith("#") or "=" not in raw:
                continue
            key, _, value = raw.partition("=")
            if key.strip() != "PORT":
                continue
            value = value.strip().strip('"').strip("'")
            if value.isdigit():
                return int(value)
    return default


def _listening_pids(host: str, port: int) -> list[int]:
    """用 netstat 找 host:port 的 LISTENING PID（Windows）。"""
    try:
        result = subprocess.run(
            ["netstat", "-ano"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired):
        return []

    return _parse_listeners(result.stdout, host, port)


def _parse_listeners(output: str, host: str, port: int) -> list[int]:
    """只比较本地地址列，避免端口前缀或别的回环地址误命中。"""
    endpoint = f"[{host}]:{port}" if ":" in host and not host.startswith("[") else f"{host}:{port}"
    pids = {}
    for line in output.splitlines():
        parts = line.split()
        if len(parts) != 5 or parts[0].upper() != "TCP" or parts[1] != endpoint:
            continue
        if parts[3].upper() != "LISTENING" or not parts[4].isdecimal():
            continue
        pid = int(parts[4])
        if pid > 0:
            pids[pid] = None
    return list(pids)


def _process_command_line(pid: int) -> str | None:
    """读进程命令行；权限不足或进程已退出时返回 None。"""
    # PowerShell CIM：比 wmic 稳，也不依赖 psutil
    query = (
        "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false); "
        f'(Get-CimInstance Win32_Process -Filter "ProcessId={pid}" '
        "-ErrorAction SilentlyContinue).CommandLine"
    )
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", query],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    text = (result.stdout or "").strip().lstrip("\ufeff")
    return text or None


def _windows_path(token: str) -> str:
    return ntpath.normcase(ntpath.normpath(token.strip('"')))


def _belongs_to_project(command_line: str) -> bool:
    """仅识别项目内的 bot.py、nb run 或已知模块入口，不用工作区名字猜进程用途。"""
    try:
        words = shlex.split(command_line, posix=False)
    except ValueError:
        return False
    if len(words) < 2:
        return False
    exe = _windows_path(words[0])
    scripts = _windows_path(ntpath.join(_VENV_MARKER, "Scripts"))
    local = ntpath.dirname(exe) == scripts
    name = ntpath.basename(exe)
    args = [word.strip('"') for word in words[1:]]
    if name in {"nb", "nb.exe"}:
        return local and args[0] == "run"
    if name not in {"python", "python.exe", "pythonw.exe"}:
        return False
    # 只跳过无需参数的 Python 开关，避免把其它脚本后面的参数当成启动入口。
    while args and args[0] in {"-B", "-u", "-O", "-OO", "-E", "-s"}:
        args.pop(0)
    if not args:
        return False
    script = _windows_path(args[0])
    if script == _windows_path(ntpath.join(_PROJECT_MARKER, "bot.py")):
        return True
    if not local:
        return False
    if script == "bot.py" or args[:2] == ["-m", "bot"]:
        return True
    if script == ntpath.join(scripts, "nb.exe"):
        return args[1:2] == ["run"]
    return args[:3] == ["-m", "nb_cli", "run"]




def _force_enabled() -> bool:
    return os.environ.get(FORCE_ENV, "").strip().lower() in {"1", "true", "yes", "on"}


def _process_parent_pid(pid: int):
    query = (
        f'(Get-CimInstance Win32_Process -Filter "ProcessId={pid}" '
        "-ErrorAction SilentlyContinue).ParentProcessId"
    )
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", query],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    out = (result.stdout or "").strip()
    if out.isdigit():
        return int(out)
    return None


def _ancestor_pids(pid: int, *, limit: int = 12):
    found = {pid}
    cur = pid
    for _ in range(limit):
        parent = _process_parent_pid(cur)
        if parent is None or parent <= 0 or parent in found:
            break
        found.add(parent)
        cur = parent
    return found


def read_listen_lock():
    try:
        data = json.loads(LOCK_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    return data if isinstance(data, dict) else None


def write_listen_lock(*, pid=None, interactive=None, port=None):
    """写入/刷新监听锁：interactive=True 表示用户前台 nb run，默认受 free_port 保护。"""
    if pid is None:
        pid = os.getpid()
    explicit_interactive = interactive is not None
    if interactive is None:
        try:
            interactive = bool(sys.stdin and sys.stdin.isatty())
        except Exception:
            interactive = False
    if port is None:
        port = _read_port_from_env_files(8081)

    prev = read_listen_lock() or {}
    prev_pid = prev.get("pid")
    same_tree = False
    if isinstance(prev_pid, int) and prev_pid > 0:
        try:
            same_tree = prev_pid in _ancestor_pids(pid) or pid in _ancestor_pids(prev_pid)
        except Exception:
            same_tree = prev_pid == pid
    # Only preserve interactive=True across auto refreshes (interactive=None),
    # not when caller explicitly sets False.
    if (not explicit_interactive) and same_tree and prev.get("interactive") and not interactive:
        interactive = True

    payload = {
        "pid": int(pid),
        "interactive": bool(interactive),
        "port": int(port),
        "argv0": sys.argv[0] if sys.argv else "",
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    try:
        atomic_write_json(LOCK_PATH, payload)
    except OSError as exc:
        print(f"[free_port] write lock failed: {exc}", flush=True)


def _visible_window_pids() -> set[int] | None:
    """当前会话里还看得见窗口的进程。查不到时返回 None，调用方保持保护。"""
    try:
        import ctypes
        from ctypes import wintypes
    except Exception:
        return None
    user32 = ctypes.windll.user32
    found: set[int] = set()
    enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _collect(hwnd, _lparam):
        if user32.IsWindowVisible(hwnd):
            owner = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
            if owner.value:
                found.add(int(owner.value))
        return True

    callback = enum_proc(_collect)
    user32.EnumWindows.argtypes = [enum_proc, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    try:
        if not user32.EnumWindows(callback, 0):
            return None
    except Exception:
        return None
    return found


def _tree_has_visible_window(pid: int, lock_pid: int) -> bool:
    """进程树上还有没有能 Ctrl+C 的窗口。没有就不再当成前台实例。"""
    visible = _visible_window_pids()
    if visible is None:
        return True
    related = set(_ancestor_pids(pid))
    related.update(_ancestor_pids(lock_pid))
    return bool(related & visible)


def _lock_protects_pid(pid: int) -> bool:
    lock = read_listen_lock()
    if not lock or not lock.get("interactive"):
        return False
    try:
        lock_pid = int(lock.get("pid"))
    except (TypeError, ValueError):
        return False
    if lock_pid <= 0:
        return False
    linked = lock_pid in _ancestor_pids(pid) or pid in _ancestor_pids(lock_pid)
    if not linked:
        return False
    return _tree_has_visible_window(pid, lock_pid)


def listen_port_pids(host: str = "127.0.0.1", port: int | None = None) -> list[int]:
    """仍在监听 host:port 的 PID。"""
    if port is None:
        port = _read_port_from_env_files(8081)
    return _listening_pids(host, port)


def _kill_pid_tree(pid: int) -> bool:
    """taskkill /F /T；成功或进程已不存在都算 True。"""
    try:
        result = subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(pid)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    # 128 = 找不到进程，视为已清掉
    return result.returncode in (0, 128)


def _port_free(host: str, port: int) -> bool:
    """尝试 bind 探测端口是否已空闲。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((host, port))
        return True
    except OSError:
        return False
    finally:
        sock.close()


def free_project_listen_port(
    host: str = "127.0.0.1",
    port: int | None = None,
    *,
    wait_seconds: float = 2.0,
) -> list[int]:
    """释放本项目占用的 host:port。

    返回被终止的 PID 列表。若端口被无关进程占用，打印警告且不杀。
    """
    if port is None:
        port = _read_port_from_env_files(8081)

    self_pid = os.getpid()
    killed: list[int] = []

    for pid in _listening_pids(host, port):
        if pid == self_pid:
            continue
        cmdline = _process_command_line(pid)
        if cmdline is None:
            print(
                f"[free_port] {host}:{port} 被 PID {pid} 占用，但读不到命令行，跳过（避免误杀）",
                flush=True,
            )
            continue
        if not _belongs_to_project(cmdline):
            print(
                f"[free_port] {host}:{port} 被 PID {pid} 占用，未确认是本项目机器人，保留该进程。",
                flush=True,
            )
            continue
        if _lock_protects_pid(pid) and not _force_enabled():
            print(
                f"[free_port] {host}:{port} 的 PID {pid} 是前台 nb run，窗口还在，不结束它。"
                f"先在那个窗口 Ctrl+C，或设置 {FORCE_ENV}=1。",
                flush=True,
            )
            continue
        # 查询窗口状态期间，旧进程可能已经退出。复核监听者及启动参数后才继续。
        if pid not in _listening_pids(host, port) or _process_command_line(pid) != cmdline:
            print(f"[free_port] PID {pid} 的监听状态或启动参数已变化，跳过。", flush=True)
            continue
        print(
            f"[free_port] {host}:{port} 被本项目旧实例占用，结束 PID {pid} 及其子进程树 …",
            flush=True,
        )
        if _kill_pid_tree(pid):
            killed.append(pid)
        else:
            print(f"[free_port] 结束 PID {pid} 失败", flush=True)

    if killed:
        deadline = time.monotonic() + max(0.5, wait_seconds)
        while time.monotonic() < deadline:
            if _port_free(host, port) and not _listening_pids(host, port):
                break
            time.sleep(0.2)

    still = _listening_pids(host, port)
    if still:
        print(
            f"[free_port] 警告：{host}:{port} 仍在 LISTENING，PID={still}。"
            "如出现 10048，请先核对端口占用者。",
            flush=True,
        )
    elif killed:
        print(f"[free_port] 已释放 {host}:{port}（结束 PID {killed}）", flush=True)

    return killed


if __name__ == "__main__":
    # 供 start_all.bat 或手动调试：python -m src.bot_core.free_listen_port
    free_project_listen_port()
