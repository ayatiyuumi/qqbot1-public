"""向 Windows 和 NapCat 控制台发出连接状态提示。

NapCat 反向 WebSocket 断线后会自动重连，但成功时既不打日志也不弹通知。
官方已停止更新，所以由本插件补上：系统托盘气泡，以及往 NapCat 日志窗口
写入醒目横幅。失败只记日志，不影响机器人主循环。

日志窗口若开在 Windows Terminal 里，窗口进程是 Terminal 本身，不能直接
AttachConsole；需要附加到 NapCatWinBootMain 或启动它的控制台进程。
"""

from __future__ import annotations

import ctypes
from pathlib import Path
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from datetime import datetime

from nonebot.log import logger

# 气泡显示几秒后收回托盘图标，避免残留。
_BALLOON_MS = 8000
_CONSOLE_WRITER = Path(__file__).with_name("console_notify.py")
_notify_lock = threading.Lock()
_TERMINAL_HOSTS = {"windowsterminal.exe", "openconsole.exe"}


def _now_stamp() -> str:
    """与 NapCat 控制台相同的「月-日 时:分:秒」格式。"""
    return datetime.now().strftime("%m-%d %H:%M:%S")


def _banner(title: str, detail: str) -> str:
    """生成在 NapCat 日志窗口里足够显眼的横幅。"""
    line = "=" * 72
    return f"\r\n{line}\r\n[{_now_stamp()}] {title}\r\n{detail}\r\n{line}\r\n"


def show_balloon(title: str, body: str) -> None:
    """弹出 Windows 托盘气泡；在后台线程调用，避免卡住事件循环。"""
    import win32con
    import win32gui

    class_name = f"NapCatConnNotify_{int(time.time() * 1000) % 10_000_000}"
    wc = win32gui.WNDCLASS()
    # DestroyWindow runs after the polling loop. A handled window message must return an LRESULT.
    wc.lpfnWndProc = {win32con.WM_DESTROY: lambda *_: 0}
    wc.lpszClassName = class_name
    wc.hInstance = win32gui.GetModuleHandle(None)
    class_atom = win32gui.RegisterClass(wc)
    hwnd = win32gui.CreateWindow(
        class_atom, "NapCat Notify", 0, 0, 0, 0, 0, 0, 0, wc.hInstance, None
    )
    hicon = win32gui.LoadIcon(0, win32con.IDI_INFORMATION)
    flags = win32gui.NIF_ICON | win32gui.NIF_MESSAGE | win32gui.NIF_TIP
    nid = (hwnd, 0, flags, win32con.WM_USER + 20, hicon, "NapCat")
    try:
        win32gui.Shell_NotifyIcon(win32gui.NIM_ADD, nid)
        info = (
            hwnd,
            0,
            win32gui.NIF_INFO,
            win32con.WM_USER + 20,
            hicon,
            "NapCat",
            body,
            _BALLOON_MS,
            title,
            win32gui.NIIF_INFO,
        )
        win32gui.Shell_NotifyIcon(win32gui.NIM_MODIFY, info)
        deadline = time.monotonic() + _BALLOON_MS / 1000 + 0.4
        while time.monotonic() < deadline:
            win32gui.PumpWaitingMessages()
            time.sleep(0.05)
    finally:
        try:
            win32gui.Shell_NotifyIcon(win32gui.NIM_DELETE, nid)
        except Exception:
            pass
        try:
            win32gui.DestroyWindow(hwnd)
        except Exception:
            pass
        try:
            win32gui.UnregisterClass(class_atom, wc.hInstance)
        except Exception:
            pass


def _process_name(pid: int) -> str:
    """返回进程映像名，查不到则空字符串。"""
    if not pid:
        return ""
    try:
        out = subprocess.check_output(
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=3,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except Exception:
        return ""
    line = out.strip().splitlines()[0] if out.strip() else ""
    if not line or "No tasks" in line or "没有" in line:
        return ""
    # CSV: "name","pid",...
    if line.startswith('"'):
        return line.split('"', 2)[1]
    return line.split()[0] if line.split() else ""


def _is_terminal_host(pid: int) -> bool:
    return _process_name(pid).lower() in _TERMINAL_HOSTS


def _window_pid_named_napcat() -> int | None:
    """标题正好是 NapCat 的窗口进程；Windows Terminal 宿主不算可用控制台进程。"""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.FindWindowW.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [
        wintypes.HWND,
        ctypes.POINTER(wintypes.DWORD),
    ]
    hwnd = user32.FindWindowW(None, "NapCat")
    if not hwnd:
        return None
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if not pid.value or _is_terminal_host(pid.value):
        return None
    return int(pid.value)


def discover_napcat_console_pids(preferred: int | None = None) -> list[int]:
    """收集可以 AttachConsole 的候选进程：优先已确认的 NapCat 进程，跳过 Terminal 宿主。"""
    pids: list[int] = []
    if preferred:
        pids.append(int(preferred))
    try:
        out = subprocess.check_output(
            ["tasklist", "/FI", "IMAGENAME eq NapCatWinBootMain.exe", "/FO", "CSV", "/NH"],
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=3,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        for line in out.splitlines():
            line = line.strip()
            if not line or "No tasks" in line or "没有" in line:
                continue
            parts = [item.strip().strip('"') for item in line.split(",")]
            if len(parts) >= 2 and parts[1].isdigit():
                pids.append(int(parts[1]))
    except Exception:
        pass
    window_pid = _window_pid_named_napcat()
    if window_pid:
        pids.append(window_pid)
    seen: set[int] = set()
    unique: list[int] = []
    for pid in pids:
        if pid and pid not in seen:
            seen.add(pid)
            unique.append(pid)
    return unique


def _write_to_console_pid(pid: int, text: str) -> bool:
    """由无控制台的独立进程写横幅，不能改变 bot 进程的控制台归属。"""
    if pid <= 0 or not text or len(text) > 8192:
        return False
    try:
        result = subprocess.run(
            [sys.executable, str(_CONSOLE_WRITER), str(pid)],
            input=text.encode("utf-8"),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
            check=False,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def write_napcat_console(text: str, preferred_pid: int | None = None) -> bool:
    """把提示写进 NapCat 日志控制台；找不到可附加的进程则返回 False。"""
    for pid in discover_napcat_console_pids(preferred_pid):
        try:
            if _write_to_console_pid(pid, text):
                return True
        except Exception:
            continue
    return False


def _emit(title: str, body: str) -> None:
    """先写 NapCat 窗口，再弹托盘气泡；任一失败只记警告。"""
    banner = _banner(title, body)
    try:
        if not write_napcat_console(banner):
            logger.warning(
                "[napcat] 无法写入 NapCat 控制台；若日志开在 Windows Terminal 里，"
                "会改为附加到 NapCat 进程写入，这次仍未成功。"
            )
    except Exception as exc:
        logger.warning(f"[napcat] 写入 NapCat 控制台失败：{exc}")
    try:
        show_balloon(title, body)
    except Exception as exc:
        logger.warning(f"[napcat] 弹出 Windows 通知失败：{exc}")


def notify_connection(title: str, body: str) -> None:
    """在后台线程发出提示，不阻塞 OneBot 连接回调。"""

    def _run() -> None:
        with _notify_lock:
            _emit(title, body)

    threading.Thread(target=_run, name="napcat-conn-notify", daemon=True).start()


def disconnect_notice(account: str) -> tuple[str, str]:
    """断线提示文案，供通知与测试复用。"""
    title = "NapCat 连接已断开"
    body = f"与机器人 {account} 的 OneBot 连接已断开，正在等待自动重连。"
    return title, body


def reconnect_notice(account: str) -> tuple[str, str]:
    """重连成功提示文案，供通知与测试复用。"""
    title = "NapCat 已重新连接"
    body = f"与机器人 {account} 的 OneBot 连接已恢复。"
    return title, body
