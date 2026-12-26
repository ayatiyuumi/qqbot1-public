"""连接 NoneBot：在插件匹配之前保存群消息，并在原来的 HTTP 服务挂载网页。

主线：启动时准备数据库和挂载页面 → 收到群消息时保存摘要 → 后台维护群名和保留期。
消息预处理器只记录一份副本，不改变消息、不发送 QQ 回复，也不决定其它插件能否运行。
浏览器页面和机器人共用 FastAPI 服务；SQLite 操作放到线程执行，避免阻塞消息处理。
"""

import asyncio
import os
import tempfile
import time
import webbrowser
from pathlib import Path

import httpx
from fastapi import FastAPI
from nonebot import get_app, get_bots, get_driver, get_plugin_config, logger
from nonebot.adapters import Bot as BaseBot, Event
from nonebot.adapters.onebot.v11 import Bot, GroupMessageEvent
from nonebot.message import event_preprocessor

from src.bot_core.background import BackgroundTask

from .config import Config, DATABASE_PATH
from .normalize import normalize_event
from .store import MessageStore
from .web import create_dashboard_app
from .sending import GroupSender
from .media import MessageContent

_driver = get_driver()
_config = get_plugin_config(Config)
_store = MessageStore(
    DATABASE_PATH,
    retention_days=_config.message_dashboard_retention_days,
    max_messages=_config.message_dashboard_max_messages,
)
_ready = False
_recording_error = False
_maintenance = BackgroundTask("message-dashboard-cleanup", logger)
_browser_opener = BackgroundTask("message-dashboard-browser", logger)


# 只从已连接的 OneBot Bot 对象生成列表，提供页面选择目标；不能把启动配置当成在线连接。
def _online_bots():
    return [
        {"bot_id": str(bot.self_id), "online": True}
        for bot in get_bots().values() if isinstance(bot, Bot)
    ]


_app = get_app()
if not isinstance(_app, FastAPI):
    raise RuntimeError("message_dashboard 需要 FastAPI 驱动（DRIVER=~fastapi）。")
_app.mount(
    "/message-dashboard",
    create_dashboard_app(
        _store,
        token=_config.message_dashboard_token,
        retention_days=_config.message_dashboard_retention_days,
        max_messages=_config.message_dashboard_max_messages,
        bots_provider=_online_bots,
        recording_status=lambda: {"recording_error": _recording_error or not _ready},
        message_sender=GroupSender(_store, lambda: {
            str(bot.self_id): bot for bot in get_bots().values() if isinstance(bot, Bot)
        }),
        message_content=MessageContent(_store, lambda: {
            str(bot.self_id): bot for bot in get_bots().values() if isinstance(bot, Bot)
        }),
    ),
)


# 数据库初始化在线程中执行；采集/网页是否可用取决于成功初始化，不依赖每条消息反复建表。
async def _initialize_store():
    global _ready, _recording_error
    try:
        await asyncio.to_thread(_store.initialize)
        _ready = True
        _recording_error = False
    except Exception as exc:
        _ready = False
        _recording_error = True
        logger.warning(f"[message_dashboard] 无法初始化消息数据库（{type(exc).__name__}），稍后重试。")


async def _refresh_groups(bot: Bot):
    """每次连接/定期刷新群名，避免收到每条消息都调用一次 QQ API。"""
    try:
        groups = await asyncio.wait_for(bot.get_group_list(), timeout=15)
        await asyncio.to_thread(_store.update_groups, str(bot.self_id), groups)
    except Exception as exc:
        # 取不到群列表也能按群号记录。日志不包含消息正文或接口凭证。
        logger.warning(f"[message_dashboard] 群名暂未同步（{type(exc).__name__}），仍可按群号查看消息。")


async def _maintain():
    # 无新消息时仍每分钟清理；每十分钟刷新群列表，加入新群后也能显示群名。
    # 初始化失败也留在循环里重试，数据库恢复后不必重启机器人。
    """长期维护任务：轮询在线Bot的群资料，并定期清理过期数据库记录。"""
    cycle = 0
    while True:
        await asyncio.sleep(60)
        if not _ready:
            await _initialize_store()
        if _ready:
            try:
                await asyncio.to_thread(_store.prune)
            except Exception as exc:
                logger.warning(f"[message_dashboard] 历史清理失败（{type(exc).__name__}）。")
            cycle += 1
            if cycle % 10 == 0:
                await asyncio.gather(*(
                    _refresh_groups(bot) for bot in get_bots().values() if isinstance(bot, Bot)
                ))


async def _open_browser_when_ready(port: int):
    """等 HTTP 服务真正开始监听后，再打开页面；热重载期间只打开一次。"""
    # startup 钩子执行时 Uvicorn 还没有开始监听，直接打开会短暂显示连接失败。
    url = f"http://127.0.0.1:{port}/message-dashboard/"
    deadline = time.monotonic() + 10
    async with httpx.AsyncClient(timeout=0.5, trust_env=False) as client:
        while time.monotonic() < deadline:
            try:
                response = await client.get(url)
                if response.status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            await asyncio.sleep(0.25)
        else:
            logger.warning(f"[message_dashboard] 页面尚未就绪，请手动打开：{url}")
            return

    # nb run -r 每次改代码都会启动新的子进程；父进程在同一次运行中保持不变。
    # 用父进程编号作标记，避免热重载时反复弹出浏览器标签页。
    marker = Path(tempfile.gettempdir()) / f"qqbot1-dashboard-{os.getppid()}-{port}.opened"
    try:
        if marker.exists() and time.time() - marker.stat().st_mtime > 86400:
            marker.unlink()
        fd = os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
    except FileExistsError:
        return
    except OSError as exc:
        logger.warning(f"[message_dashboard] 无法记录浏览器打开状态（{type(exc).__name__}）。")
        return

    try:
        opened = await asyncio.to_thread(webbrowser.open, url, 0)
        if opened:
            logger.info(f"[message_dashboard] 已在默认浏览器打开：{url}")
            return
        logger.warning(f"[message_dashboard] 未找到可用浏览器，请手动打开：{url}")
    except Exception as exc:
        logger.warning(f"[message_dashboard] 自动打开浏览器失败（{type(exc).__name__}），请手动打开：{url}")
    marker.unlink(missing_ok=True)


# 启动维护和可选开网页任务后立即返回，不在 NoneBot 启动钩子里等待持续轮询。
@_driver.on_startup
async def _start():
    await _initialize_store()
    _maintenance.start(_maintain)
    port = _driver.config.port
    logger.info(f"[message_dashboard] 群消息监控台：http://127.0.0.1:{port}/message-dashboard/")
    if _config.message_dashboard_auto_open and os.name == "nt":
        _browser_opener.start(lambda: _open_browser_when_ready(port))


# 等待两个本插件后台任务清理结束；页面采集不拥有 QQ 或外部服务的生命周期。
@_driver.on_shutdown
async def _stop():
    await _browser_opener.stop()
    await _maintenance.stop()


@_driver.on_bot_connect
async def _connected(bot: BaseBot):
    if isinstance(bot, Bot) and _ready:
        await _refresh_groups(bot)


# 事件预处理阶段旁听并存副本，不注册 block=True 的响应器，也不修改消息给其它插件的内容。
# 失败仅记日志，不让监控台数据库问题阻断用户真正要执行的命令。
@event_preprocessor
async def _capture(bot: BaseBot, event: Event):
    """只旁听群消息。失败也不抛出异常，避免影响其他插件处理当前消息。"""
    global _recording_error
    if not isinstance(event, GroupMessageEvent) or not isinstance(bot, Bot) or not _ready:
        return
    try:
        record = normalize_event(event, str(bot.self_id), _driver.config.command_start)
        if record is not None:
            # SQLite 操作离开事件循环；预处理器仍会等待保存完成再放行当前消息。
            await asyncio.to_thread(_store.add, record)
            _recording_error = False
    except Exception as exc:
        # 不把原始异常消息打进日志，某些异常可能带有聊天内容或附件链接。
        if not _recording_error:
            logger.warning(f"[message_dashboard] 消息记录失败（{type(exc).__name__}），不影响机器人响应。")
        _recording_error = True
