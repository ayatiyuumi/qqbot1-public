"""独立进程写 NapCat 控制台；不能在 bot 进程或后台线程中直接调用。

父进程以 CREATE_NO_WINDOW 启动本文件，通过标准输入传入 UTF-8 横幅。
FreeConsole / AttachConsole 会改变整个进程的控制台归属并重置信号处理器，
因此这些调用只能留在这个短期辅助进程里。
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import sys


def write_console(pid: int, text: str) -> bool:
    """辅助进程附加到目标控制台，写完即脱离。"""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.AttachConsole.argtypes = [wintypes.DWORD]
    kernel32.AttachConsole.restype = wintypes.BOOL
    kernel32.FreeConsole.restype = wintypes.BOOL
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.WriteConsoleW.argtypes = [
        wintypes.HANDLE, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID,
    ]
    kernel32.WriteConsoleW.restype = wintypes.BOOL

    # 隐藏子进程仍可能持有控制台，先释放它；只能在这个辅助进程里做。
    kernel32.FreeConsole()
    if not kernel32.AttachConsole(pid):
        return False
    handle = None
    invalid = {0, -1, 0xFFFFFFFF, 0xFFFFFFFFFFFFFFFF}
    try:
        handle = kernel32.CreateFileW("CONOUT$", 0x40000000, 3, None, 3, 0, None)
        if handle is None or int(handle) in invalid:
            return False
        written = wintypes.DWORD()
        length = len(text.encode("utf-16-le")) // 2
        return bool(kernel32.WriteConsoleW(handle, text, length, ctypes.byref(written), None)
                    and written.value == length)
    finally:
        if handle is not None and int(handle) not in invalid:
            kernel32.CloseHandle(handle)
        kernel32.FreeConsole()


def main() -> int:
    if len(sys.argv) != 2 or not sys.argv[1].isdigit() or int(sys.argv[1]) <= 0:
        return 2
    text = sys.stdin.buffer.read(32769)
    if not text or len(text) > 32768:
        return 2
    try:
        text = text.decode("utf-8")
    except UnicodeDecodeError:
        return 2
    if len(text) > 8192:
        return 2
    return 0 if write_console(int(sys.argv[1]), text) else 1


if __name__ == "__main__":
    raise SystemExit(main())
