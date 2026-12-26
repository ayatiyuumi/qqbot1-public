"""NoneBot 启动入口，检查端口与进程锁，安装运行钩子并按项目配置加载插件。

交互式启动写入监听锁。保留 free_listen_port 对前台实例的保护及显式强制开关。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from src.bot_core import ops_audit
from src.bot_core.free_listen_port import (
    free_project_listen_port,
    listen_port_pids,
    write_listen_lock,
)


def _prepare_entrypoint() -> bool:
    """先检查端口，再登记当前启动方式。这个顺序要早于 NoneBot 和插件初始化。"""
    ops_audit.record("nonebot", "startup", "started")
    free_project_listen_port(host="127.0.0.1")
    busy = listen_port_pids("127.0.0.1")
    if busy:
        ops_audit.record("nonebot", "startup", "port_busy")
        print(
            "[free_port] 端口仍被占用，本次 nb run 退出，不覆盖正在运行的实例。"
            f" PID={busy}。",
            flush=True,
        )
        raise SystemExit(1)

    # htmlrender 以命令行方式调用 playwright，需要当前虚拟环境的 Scripts 目录。
    scripts = str(Path(sys.executable).resolve().parent)
    current_path = os.environ.get("PATH", "")
    if scripts.lower() not in current_path.lower().split(os.pathsep):
        os.environ["PATH"] = scripts + os.pathsep + current_path

    try:
        interactive = bool(sys.stdin and sys.stdin.isatty())
    except Exception:
        interactive = False
    write_listen_lock(interactive=interactive)
    return interactive


_interactive = _prepare_entrypoint()

import nonebot
from nonebot.adapters.onebot.v11 import Adapter as ONEBOT_V11Adapter
from nonebot.log import logger

from src.bot_core.left_group import drop_groups_not_in, live_group_ids
from src.bot_core.lifespan_guard import install_isolated_hooks
from src.bot_core.debug_runtime import install as install_debug_runtime

nonebot.init()

driver = nonebot.get_driver()
driver.register_adapter(ONEBOT_V11Adapter)
install_isolated_hooks(driver)
install_debug_runtime()


@driver.on_bot_connect
async def _drop_groups_the_bot_left(bot) -> None:
    """连上之后用在群列表核对推送目标。列表为空或拉取失败时不动配置。"""
    try:
        raw = await bot.get_group_list()
    except Exception as exc:
        logger.warning(f"[groups] 取在群列表失败，不摘推送目标：{type(exc).__name__}")
        return
    live = live_group_ids(raw)
    if not live:
        logger.info("[groups] 在群列表为空或格式异常，不摘推送目标")
        return
    notes = drop_groups_not_in(live)
    if notes:
        logger.info("[groups] 已不在这些群，推送目标已摘掉：{}", "；".join(notes))


@driver.on_startup
async def _refresh_listen_lock() -> None:
    write_listen_lock(interactive=_interactive)
    ops_audit.record("nonebot", "startup_hook")


@driver.on_shutdown
async def _record_shutdown() -> None:
    ops_audit.record("nonebot", "shutdown_hook")


nonebot.load_builtin_plugins("echo")
nonebot.load_from_toml("pyproject.toml")

if __name__ == "__main__":
    try:
        nonebot.run()
    except (Exception, SystemExit) as exc:
        if not isinstance(exc, SystemExit) or exc.code not in (0, None):
            ops_audit.record("nonebot", "server_run", "failed", error=exc)
        raise
    else:
        ops_audit.record("nonebot", "stopped")
