"""在 Windows 中识别本项目的 NapCat，防止重复登录和重复注入。

find_instance 用短时 PowerShell 查询程序路径及账号，返回 found/absent/unknown；
unknown 表示无法可靠判断，启动器不能把它当成 absent。project_boot_pids 用 Win32
快照只按程序路径查 PID，适合编码监视等频繁检查，不会每次启动命令行工具。
两种查询都只查看进程；不终止、注入或启动 NapCat。
"""
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import subprocess


@dataclass(frozen=True)
class InstanceResult:
    """found 带 PID，absent 是明确未找到，unknown 只带安全的错误类型。"""
    state: str  # found / absent / unknown
    pid: int | None = None
    error_type: str = ""


def find_instance(boot_path, account):
    """匹配解析后的程序绝对路径；指定账号时还需完整匹配命令行参数。"""
    query = (
        "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false); "
        "$ErrorActionPreference='Stop'; "
        "ConvertTo-Json -InputObject @(Get-CimInstance Win32_Process "
        "-Filter \"Name='NapCatWinBootMain.exe'\" "
        "| Select-Object ProcessId,ExecutablePath,CommandLine) -Compress"
    )
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", query],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=4, check=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if result.returncode or not result.stdout.strip():
            return InstanceResult("unknown", error_type="ProcessQueryFailed")
        records = json.loads(result.stdout.lstrip("\ufeff"))
        if isinstance(records, dict):
            records = [records]
        if not isinstance(records, list):
            return InstanceResult("unknown", error_type="InvalidProcessResult")
        # 同名程序可能属于其它项目，因此必须先核对路径再核对账号。
        expected = os.path.normcase(str(Path(boot_path).resolve()))
        for record in records:
            path = record.get("ExecutablePath")
            if not path:
                return InstanceResult("unknown", error_type="ProcessAccessDenied")
            if os.path.normcase(path) != expected:
                continue
            command = record.get("CommandLine")
            if account and command is None:
                return InstanceResult("unknown", error_type="ProcessAccessDenied")
            if not account or re.search(rf'(?:^|\s)"?{re.escape(account)}"?(?=\s|$)', command or ""):
                return InstanceResult("found", int(record["ProcessId"]))
        return InstanceResult("absent")
    except Exception as exc:
        return InstanceResult("unknown", error_type=type(exc).__name__)


def project_boot_pids(boot_path):
    """用 Win32 快照找本项目程序，每次检查无需新建 tasklist 进程。"""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    class Entry(ctypes.Structure):
        # 对应 Windows PROCESSENTRY32W 的字段布局，size 需在查询前填写。
        _fields_ = [("size", wintypes.DWORD), ("usage", wintypes.DWORD),
            ("pid", wintypes.DWORD), ("heap", ctypes.c_size_t),
            ("module", wintypes.DWORD), ("threads", wintypes.DWORD),
            ("parent", wintypes.DWORD), ("priority", wintypes.LONG),
            ("flags", wintypes.DWORD), ("exe", wintypes.WCHAR * 260)]
    # 64 位 Windows 的 HANDLE 比默认 ctypes 整数宽，明确类型避免句柄被截断。
    kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
    kernel.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
    kernel.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD,
        wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    snapshot = kernel.CreateToolhelp32Snapshot(2, 0)
    if snapshot == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    pids = set()
    expected = os.path.normcase(str(Path(boot_path).resolve()))
    entry = Entry()
    entry.size = ctypes.sizeof(entry)
    try:
        available = kernel.Process32FirstW(snapshot, ctypes.byref(entry))
        while available:
            if entry.exe.casefold() == "napcatwinbootmain.exe":
                # 仅申请查询程序路径的权限；权限不足时跳过该 PID。
                handle = kernel.OpenProcess(0x1000, False, entry.pid)
                if handle:
                    try:
                        buffer = ctypes.create_unicode_buffer(32768)
                        length = wintypes.DWORD(len(buffer))
                        if kernel.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(length)):
                            if os.path.normcase(buffer.value) == expected:
                                pids.add(entry.pid)
                    finally:
                        kernel.CloseHandle(handle)
            available = kernel.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel.CloseHandle(snapshot)
    return pids
