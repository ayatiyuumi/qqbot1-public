"""/botinfo：测一次接口往返，再报已加载插件数和当前人设。

/botstatus：管理员看更完整的健康检查（NapCat、DeepSeek、语音、SQLite）。
"""

from __future__ import annotations

import time
from pathlib import Path

from nonebot import get_driver, get_loaded_plugins, on_command
from nonebot.adapters.onebot.v11 import Bot, GroupMessageEvent, MessageEvent
from nonebot.matcher import Matcher

from src.admin_console import has_admin_role
from src.bot_core import persona as persona_store
from src.bot_core import service_health
from src.bot_core.interaction_text import cute_reply

# 人设文件在 ai_chat 目录；读取走 bot_core.persona，不加载聊天插件。
_AI_CHAT_DIR = Path(__file__).resolve().parent.parent / "ai_chat"

botinfo = on_command("botinfo", aliases={"机器人信息"}, priority=5, block=True)
botstatus = on_command(
    "botstatus", aliases={"机器人状态", "健康检查"}, priority=5, block=True
)


def persona_label(group_id: int | None) -> str:
    """当前生效人设的显示名；没有可选人设时写未设置。"""
    item = persona_store.active_persona(_AI_CHAT_DIR, group_id)
    if item is None:
        return "未设置"
    if item.name.casefold() == item.id.casefold():
        return item.name
    return f"{item.name}（{item.id}）"


def loaded_plugin_count() -> int:
    return len(get_loaded_plugins())


def format_info(*, latency_ms: float | None, plugin_count: int, persona: str) -> str:
    if latency_ms is None:
        latency = "测不到"
    else:
        latency = f"{max(latency_ms, 0.0):.0f} ms"
    return (
        "【机器人信息】\n"
        f"延迟：{latency}\n"
        f"已加载插件：{plugin_count}\n"
        f"当前人设：{persona}"
    )


async def measure_latency(bot: Bot) -> float | None:
    """用 get_status / get_login_info 估一次往返；都失败则没有延迟。"""
    start = time.perf_counter()
    try:
        await bot.get_status()
    except Exception:
        try:
            await bot.get_login_info()
        except Exception:
            return None
    return (time.perf_counter() - start) * 1000


def can_view_status(user_id: object) -> bool:
    """ai_memory 角色或 NoneBot SUPERUSERS。"""
    if has_admin_role(user_id, "ai_memory"):
        return True
    try:
        supers = {str(x) for x in (get_driver().config.superusers or set())}
    except Exception:
        supers = set()
    return str(user_id) in supers


@botinfo.handle()
async def handle_botinfo(event: MessageEvent, bot: Bot, matcher: Matcher) -> None:
    group_id = event.group_id if isinstance(event, GroupMessageEvent) else None
    latency = await measure_latency(bot)
    text = format_info(
        latency_ms=latency,
        plugin_count=loaded_plugin_count(),
        persona=persona_label(group_id),
    )
    await matcher.finish(cute_reply(text, "info"))


@botstatus.handle()
async def handle_botstatus(event: MessageEvent, bot: Bot, matcher: Matcher) -> None:
    if not can_view_status(event.user_id):
        await matcher.finish(cute_reply("这个状态页只有管理员能看。", "permission"))
    group_id = event.group_id if isinstance(event, GroupMessageEvent) else None
    latency = await measure_latency(bot)
    items = await service_health.run_checks(bot)
    base = format_info(
        latency_ms=latency,
        plugin_count=loaded_plugin_count(),
        persona=persona_label(group_id),
    )
    health = service_health.format_chinese_summary(items, title="【依赖检查】")
    await matcher.finish(cute_reply(base + "\n\n" + health, "info"))


async def _startup_soft_health() -> None:
    await service_health.soft_startup_check()


get_driver().on_startup(_startup_soft_health)
