"""启动机器人时自动拉起 NapCat。

NapCat 负责把 QQ 消息转换成 OneBot V11 WebSocket 事件，再交给 NoneBot。
首次使用仍需要手动在 QQ 窗口完成登录；登录状态保留后，以后执行 ``nb run``
就会自动启动 NapCat，不需要再单独双击启动脚本。

从 _start_napcat 进入后台观测：先看 OneBot 是否连上，必要时等待
已有 QQ 重连，再检查本项目 NapCat 实例，确定不存在后才启动独立助手。
助手负责 UTF-8 控制台与进程锁，本模块负责二维码提醒、连接观测和
健康状态；关闭机器人只停止观测，不终止独立 QQ/NapCat。
"""

# os：在需要扫码时，用系统默认图片查看器打开二维码。
import os
import asyncio
import uuid

# subprocess：启动 NapCat 的 .bat 脚本，以及查询 QQ 是否正在运行。
import subprocess
import sys

# threading / time：在后台短暂监视二维码文件，不阻塞 NoneBot 启动。
import threading
import time

# Path：根据当前插件文件的位置定位项目根目录，不写死电脑路径。
from pathlib import Path

# NoneBot 的启动事件和日志工具。
from nonebot import get_bots, get_driver
from nonebot.adapters import Bot
from nonebot.log import logger
from src.bot_core import health, ops_audit
from src.bot_core.background import BackgroundTask, run_startup_worker
from src.bot_core.launcher_utils import RUNTIME_DIR, new_status_path, read_status
from src.bot_core.napcat_process import find_instance
from src.plugins.napcat_launcher.notify import (
    disconnect_notice,
    notify_connection,
    reconnect_notice,
)


# 本文件位于 qqbot1/src/plugins/napcat_launcher/，parents[3] 正好是 qqbot1。
PROJECT_DIR = Path(__file__).resolve().parents[3]

# NapCat 与 qqbot1 同级；迁移整个 Nonebot 文件夹后这里会自动适配。
NAPCAT_DIR = PROJECT_DIR.parent / "NapCat.Shell"

# 使用用户版启动脚本：它会从 Windows 注册表找到 QQ，并把 NapCat 注入 QQ。
_LAUNCHER = NAPCAT_DIR / "launcher-win10-user.bat"

# 独立启动进程先准备 UTF-8 控制台；备用监视器修复后续的编码重置。
_CONSOLE_UTF8_HELPER = Path(__file__).with_name("console_utf8.py")

# NapCat 在快速登录失效时会把二维码写到这里。
_QR_CODE = NAPCAT_DIR / "cache" / "qrcode.png"

# 登录二维码一般会在数秒内生成；保留三分钟也能覆盖网络较慢的情况。
_QR_WATCH_SECONDS = 180

# 已打开的 bot QQ 需要留一点时间重连到刚启动的 NoneBot。
_CONNECTION_GRACE_SECONDS = 15

# 只观察断开后是否在三分钟内恢复，不改变 NapCat 的重连策略。
_RECONNECT_OBSERVE_SECONDS = 180
_reconnect_timers: dict[str, tuple[str, asyncio.TimerHandle]] = {}

# 等待连接时短暂轮询，不阻塞机器人。
_CONNECTION_POLL_SECONDS = 2
_controller = BackgroundTask("napcat-start-and-observe", logger)
_qr_stop = threading.Event()
_launcher_process = None
_status_path = None
_target_account = None
_shutdown = threading.Event()

# 只在「先断线、再连上」或「启动时发现 NapCat 已在跑」时提示。
# 后者覆盖机器人被另一个 nb run 顶掉后的重连：新进程看不到旧进程的断线标记。
# 若本次是本进程新拉起的 NapCat，首次连接仍不提示。
_saw_disconnect = False
_napcat_was_already_running = False


def _qr_code_signature() -> tuple[int, int] | None:
    """返回二维码文件的更新时间和大小；文件不存在时返回 ``None``。"""
    try:
        stat = _QR_CODE.stat()
        return stat.st_mtime_ns, stat.st_size
    except OSError:
        return None


def _show_qr_code_alert() -> None:
    """醒目提醒用户扫码，并尽量自动打开二维码图片。"""
    health.service_state("napcat_launcher", "waiting_login")
    separator = "=" * 72
    logger.warning(separator)
    logger.warning("[napcat] 自动登录没有成功，需要扫描二维码！")
    logger.warning(f"[napcat] 二维码位置：{_QR_CODE}")
    logger.warning("[napcat] 已尝试自动打开图片；扫码完成后机器人会继续连接。")
    logger.warning(separator)

    try:
        # startfile 不会阻塞当前线程，会交给 Windows 默认图片查看器处理。
        os.startfile(_QR_CODE)  # type: ignore[attr-defined]
    except Exception as exc:
        logger.warning(f"[napcat] 自动打开二维码失败，请按上面的路径手动打开：{exc}")

    try:
        # 弹窗在独立监视线程里等待用户点击，不会阻塞 NoneBot 主线程。
        import ctypes

        message = (
            "NapCat 自动登录已失效，需要重新扫码。\n\n"
            "二维码图片已经尝试自动打开。若没有看到，请手动打开：\n"
            f"{_QR_CODE}\n\n"
            "请使用手机 QQ 扫码并确认登录。"
        )
        flags = 0x00000030 | 0x00040000 | 0x00010000
        ctypes.windll.user32.MessageBoxW(None, message, "NapCat 需要扫码登录", flags)
    except Exception as exc:
        logger.warning(f"[napcat] 无法显示 Windows 扫码提示框：{exc}")


def _watch_for_new_qr_code(previous_signature: tuple[int, int] | None) -> None:
    """监视新二维码，避免静默启动时用户不知道需要扫码。"""
    deadline = time.monotonic() + _QR_WATCH_SECONDS
    while time.monotonic() < deadline and not _qr_stop.is_set():
        current_signature = _qr_code_signature()
        if (
            current_signature is not None
            and current_signature != previous_signature
            and current_signature[1] > 0
        ):
            # 给 NapCat 一点时间完成图片写入，避免查看器读到半张图片。
            if _qr_stop.wait(0.5):
                return
            _show_qr_code_alert()
            return
        _qr_stop.wait(1)


def _find_quick_login_account() -> str | None:
    """从单账号 OneBot 配置名中推断 NapCat 的快速登录账号。

    NapCat 的 Windows 启动脚本把第一个位置参数作为快速登录账号。只有恰好
    找到一个合法账号配置时才自动传入；多账号或配置异常时返回 ``None``，
    继续使用 NapCat 自带的二维码登录流程，避免登录到错误账号。
    """
    config_dir = NAPCAT_DIR / "config"
    if not config_dir.is_dir():
        return None

    accounts: list[str] = []
    for config_path in config_dir.glob("onebot11_*.json"):
        account = config_path.stem.removeprefix("onebot11_")
        if account.isdigit():
            accounts.append(account)

    if len(accounts) == 1:
        return accounts[0]
    return None


def _qq_is_running() -> bool:
    """检查是否有 QQ 进程，用来决定是否需要等待已有 bot 重连。"""
    try:
        result = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq QQ.exe", "/NH"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=3,
            # NoneBot 若从无控制台入口启动，查询进程时也不要闪出命令行。
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        return "QQ.exe" in result.stdout
    except Exception as exc:
        # 无法判断时给现有 bot 留出重连时间，再检查 OneBot 连接。
        logger.warning(f"[napcat] 检查 QQ 进程失败，将先等待 bot 连接：{exc}")
        return True


def _bot_is_connected(account: str | None) -> bool:
    """只把目标 bot 账号的 OneBot 连接视为 NapCat 已启动。"""
    bots = get_bots()
    if account is None:
        return bool(bots)
    return account in bots


def _fix_napcat_console_encoding() -> None:
    """在独立进程中修正 NapCat 控制台，不改变 NoneBot 自己的终端。"""
    if not _CONSOLE_UTF8_HELPER.is_file():
        logger.warning(f"[napcat] 找不到终端编码修复脚本：{_CONSOLE_UTF8_HELPER}")
        return

    try:
        subprocess.Popen(
            [sys.executable, str(_CONSOLE_UTF8_HELPER)],
            cwd=str(NAPCAT_DIR),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.DETACHED_PROCESS,
        )
    except Exception as exc:
        logger.warning(f"[napcat] 设置终端 UTF-8 失败：{exc}")


def _launch_napcat() -> None:
    """启动 bot 的 NapCat QQ 实例，不影响已登录的桌面 QQ。"""
    global _launcher_process, _status_path
    if not _LAUNCHER.is_file():
        health.service_state("napcat_launcher", "failed", error_type="MissingLauncher")
        logger.warning(f"[napcat] 找不到 NapCat 启动脚本，跳过启动：{_LAUNCHER}")
        return

    try:
        quick_login_account = _find_quick_login_account()
        existing = _existing_napcat_pid(quick_login_account)
        if existing.state == "unknown":
            time.sleep(0.5)
            existing = _existing_napcat_pid(quick_login_account)
        if existing.state == "unknown":
            health.service_state("napcat_launcher", "unknown", error_type=existing.error_type)
            logger.warning("[napcat] 无法确认已有实例，已停止本次自动启动；请检查进程查询权限。")
            return
        if existing.state == "found":
            _mark_existing_napcat(existing)
            health.service_state("napcat_launcher", "waiting_connection", pid=existing.pid)
            logger.info("[napcat] 目标 NapCat 已在运行，保留该实例等待 OneBot 重连。")
            _fix_napcat_console_encoding()
            return
        if not _CONSOLE_UTF8_HELPER.is_file():
            health.service_state("napcat_launcher", "failed", error_type="MissingHelper")
            logger.warning(f"[napcat] 找不到 UTF-8 启动脚本：{_CONSOLE_UTF8_HELPER}")
            return
        logger.info("[napcat] 正在独立 UTF-8 控制台中启动 NapCat。")
        _status_path = new_status_path(RUNTIME_DIR, "napcat", include_reused=True)
        command = [sys.executable, str(_CONSOLE_UTF8_HELPER), "--launch", str(_LAUNCHER), "--status", str(_status_path)]
        if quick_login_account is not None:
            # NapCat 4.18.x 使用不带 ``-q`` 的位置参数作为快速登录账号。
            command.extend(["--account", quick_login_account])
            logger.info("[napcat] 检测到唯一 OneBot 账号配置，将尝试快速登录。")

        # CREATE_NEW_PROCESS_GROUP：NoneBot 重启时不连带终止 QQ/NapCat。
        # DETACHED_PROCESS：辅助进程不继承 NoneBot 终端；它会先创建 NapCat
        # 自己的 UTF-8 日志窗口，再把这个窗口交给批处理 / 注入器使用。
        previous_qr_signature = _qr_code_signature()
        if _shutdown.is_set():
            return
        _launcher_process = subprocess.Popen(
            command,
            cwd=str(NAPCAT_DIR),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS,
        )

        if _shutdown.is_set() or _qr_stop.is_set():
            return
        health.service_state("napcat_launcher", "starting")
        health.record("napcat_launcher", "launch")
        # 二维码监视放在守护线程中，不拖慢 NoneBot 的启动和关闭。
        threading.Thread(
            target=_watch_for_new_qr_code,
            args=(previous_qr_signature,),
            name="napcat-qr-watch",
            daemon=True,
        ).start()
    except Exception as exc:
        health.service_state("napcat_launcher", "failed", error_type=type(exc).__name__)
        health.record("napcat_launcher", "launch", ok=False, error=exc)
        logger.warning(f"[napcat] 启动 NapCat 失败：{type(exc).__name__}")


# 进程查询明确区分找到、未找到、无法确认；权限不足/超时不能按没有实例继续启动。
def _existing_napcat_pid(account):
    """找到 / 未找到 / 查询失败：失败不能当作没有实例继续启动。"""
    return find_instance(NAPCAT_DIR / "NapCatWinBootMain.exe", account)


def _mark_existing_napcat(existing) -> None:
    """启动时若目标 NapCat 已在运行，把随后的首次连接当作重连来提示。"""
    global _napcat_was_already_running
    if getattr(existing, "state", None) == "found":
        _napcat_was_already_running = True


def _mark_connected() -> None:
    _qr_stop.set()
    health.service_state("napcat_launcher", "connected", error_type="")
    health.record("napcat_launcher", "connection")


async def _reuse_connection(account: str | None) -> bool:
    """先复用已连接账号。电脑上已开 QQ 时，给目标机器人一段独立的重连时间。"""
    if _bot_is_connected(account):
        return True
    health.service_state("napcat_launcher", "waiting_connection")
    if not await asyncio.to_thread(_qq_is_running):
        return False
    deadline = time.monotonic() + _CONNECTION_GRACE_SECONDS
    while time.monotonic() < deadline:
        if _bot_is_connected(account):
            return True
        await asyncio.sleep(_CONNECTION_POLL_SECONDS)
    return _bot_is_connected(account)


def _helper_failed() -> bool:
    """检查启动助手是否已明确失败，正常退出不代表 OneBot 已经连上。"""
    status = read_status(_status_path) if _status_path else {}
    if not status and _launcher_process is not None:
        code = _launcher_process.poll()
        if code not in (None, 0):
            status = {"state": "failed", "exit_code": code}
    state = status.get("state")
    if state == "failed" or (state == "exited" and status.get("exit_code", 0) != 0):
        error_type = status.get("error_type") or "LauncherExited"
        health.service_state("napcat_launcher", "failed", error_type=error_type, exit_code=status.get("exit_code"))
        health.record("napcat_launcher", "launch", ok=False, error=RuntimeError())
        logger.warning(f"[napcat] 启动助手失败：{error_type}，请检查 .runtime/launchers/napcat-helper.log。")
        return True
    if state in ("started", "already_starting", "reused"):
        gauges = health.snapshot()["plugins"].get("napcat_launcher", {}).get("gauges", {})
        if gauges.get("service_state") != "waiting_login":
            health.service_state("napcat_launcher", "waiting_connection", pid=status.get("pid"))
    return False


async def _observe_napcat():
    """已有连接优先。只尝试一次启动，扫码、超时或关停后都停止本轮提醒。"""
    global _target_account
    account = _target_account = _find_quick_login_account()
    _mark_existing_napcat(await asyncio.to_thread(_existing_napcat_pid, account))
    if await _reuse_connection(account):
        _mark_connected()
        await asyncio.to_thread(_fix_napcat_console_encoding)
        return
    try:
        await run_startup_worker(_launch_napcat, _shutdown)
        deadline = time.monotonic() + _QR_WATCH_SECONDS
        while time.monotonic() < deadline:
            if _bot_is_connected(account):
                _mark_connected()
                return
            if _helper_failed():
                return
            await asyncio.sleep(_CONNECTION_POLL_SECONDS)
    finally:
        _qr_stop.set()
    health.service_state("napcat_launcher", "unknown", error_type="OneBotConnectionTimeout")
    ops_audit.record("onebot", "initial_connect", "timeout")
    logger.warning("[napcat] 等待 OneBot 连接超时，未重复拉起实例，请检查 NapCat 的连接日志。")


async def _start_napcat():
    """只创建一个后台控制任务，重置本轮观测状态，不等待 QQ 登录完成。
    """
    global _launcher_process, _status_path
    if _controller.running:
        return
    _launcher_process, _status_path = None, None
    _shutdown.clear()
    _qr_stop.clear()
    _controller.start(_observe_napcat)


async def _stop_napcat_observation():
    """发出停止标记并等待控制任务收尾，不终止独立 QQ/NapCat。
    """
    _shutdown.set()
    _qr_stop.set()
    for _, timer in _reconnect_timers.values():
        timer.cancel()
    _reconnect_timers.clear()
    await _controller.stop()


def _is_target_bot(bot: Bot) -> bool:
    """尚未确定目标账号时，把当前连接都当作目标 bot。"""
    return _target_account is None or str(bot.self_id) == _target_account


def _record_reconnect_timeout(incident_id: str) -> None:
    ops_audit.record("onebot", "reconnect", "timeout", task_id=incident_id)


async def _on_bot_connect(bot: Bot):
    """目标账号连上后停止扫码提醒；若此前断过线，再发出重连提示。
    """
    global _saw_disconnect, _napcat_was_already_running
    if not _is_target_bot(bot):
        return
    account = str(bot.self_id)
    pending = _reconnect_timers.pop(account, None)
    if pending is not None:
        incident_id, timer = pending
        timer.cancel()
        ops_audit.record("onebot", "reconnect", task_id=incident_id)
    else:
        ops_audit.record("onebot", "connect")
    _mark_connected()
    should_notify = _saw_disconnect or _napcat_was_already_running
    _saw_disconnect = False
    _napcat_was_already_running = False
    if should_notify:
        title, body = reconnect_notice(account)
        logger.success(f"[napcat] {body}")
        notify_connection(title, body)


async def _on_bot_disconnect(bot: Bot):
    """目标账号断线时更新健康信息，并提示正在等待 NapCat 自动重连。
    """
    global _saw_disconnect
    if not _is_target_bot(bot):
        return
    account = str(bot.self_id)
    if account not in _reconnect_timers:
        incident_id = uuid.uuid4().hex[:12]
        ops_audit.record("onebot", "disconnect", "observed", task_id=incident_id)
        if not _shutdown.is_set():
            timer = asyncio.get_running_loop().call_later(
                _RECONNECT_OBSERVE_SECONDS, _record_reconnect_timeout, incident_id,
            )
            _reconnect_timers[account] = (incident_id, timer)
    _saw_disconnect = True
    health.service_state("napcat_launcher", "disconnected")
    health.record("napcat_launcher", "connection", ok=False, error=ConnectionError())
    title, body = disconnect_notice(account)
    logger.warning(f"[napcat] {body}")
    notify_connection(title, body)


driver = get_driver()
driver.on_startup(_start_napcat)
driver.on_shutdown(_stop_napcat_observation)
driver.on_bot_connect(_on_bot_connect)
driver.on_bot_disconnect(_on_bot_disconnect)
