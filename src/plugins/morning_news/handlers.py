"""/早报 即时简报；/早报推送 由管理员按群开启定时发送。"""

from __future__ import annotations

import asyncio
from datetime import datetime

from nonebot import get_driver, on_command
from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message, MessageEvent
from nonebot.log import logger
from nonebot.matcher import Matcher
from nonebot.params import CommandArg

from src.admin_console import register_admin_route
from src.bot_core.background import BackgroundTask
from src.bot_core.command_args import is_usage_request
from src.bot_core.qq_outbound import connected_bot as _get_bot
from src.bot_core.interaction_text import cute_reply, literal_message
from src.bot_core.query_session import CardQuery, session_key as _session_key
from src.bot_core.left_group import drop_push_target, is_left_group_error

from . import config, push

try:
    from src.group_settings_access import should_skip_push as _gs_skip_push
except Exception:
    def _gs_skip_push(group_id, plugin_name):
        return False

_last_used: dict[str, float] = {}
_brief_cache: dict[tuple[str, str], str] = {}
_in_flight: set[str] = set()

morning = on_command("早报", aliases={"今日新闻", "morning"}, priority=5, block=True)


def _clip_topic(raw: str) -> str:
    return config.clip_topic(raw)


def format_brief(text: str, *, topic: str) -> str:
    body = (text or "").strip()
    if not body:
        return ""
    if len(body) > config.BRIEF_MAX_CHARS:
        body = body[: config.BRIEF_MAX_CHARS].rstrip() + "…"
    return f"【早报 · {topic}】\n{body}"


async def build_brief(topic: str) -> str:
    """每一级独立完成搜索和写作，成功才返回可缓存的早报。"""
    models = config.get_models()
    if not models:
        return cute_reply("找不到可用的 AI 模型，暂时出不了早报。请联系维护者检查配置。", "error")

    from src.plugins.ai_chat import llm

    for model in models:
        if not llm.supports_web_search(model):
            continue
        try:
            content = await _brief_with_model(model, topic)
        except Exception as exc:
            logger.warning(f"[morning_news] {model['command']} 写早报失败：{type(exc).__name__}")
            continue
        if formatted := format_brief(content or "", topic=topic):
            return formatted
    return cute_reply(f"暂时没能查到并整理「{topic}」的可靠新闻，稍后再试。", "error")


async def _brief_with_model(model: dict, topic: str) -> str | None:
    from src.plugins.ai_chat import llm

    if llm.supports_native_web(model):
        prompt = f"{config.BRIEF_SYSTEM_PROMPT}\n搜索最近一天有关以下主题的新闻并给出引用。\n主题：{topic}"
        return await llm.native_web_answer(model, prompt, timeout=45.0)

    search_text = await llm.search_web(model, f"{topic} 简报", ori_question=topic)
    if not llm.web_has_result(search_text):
        return None
    reply = await llm.call_model(
        model,
        [
            {"role": "system", "content": config.BRIEF_SYSTEM_PROMPT},
            {"role": "user", "content": f"主题：{topic}\n\n{search_text}"},
        ],
        thinking=False,
        effort="low",
    )
    return None if llm.is_unavailable(reply) else reply.content


def _cached_brief_ok(text: str) -> bool:
    return (text or "").startswith("【早报")


async def brief_for_push(topic: str, today: str) -> str:
    """同一天同一主题共用一份简报，失败不缓存以便窗口内重试。"""
    key = (today, topic)
    cached = _brief_cache.get(key)
    if cached:
        return cached
    text = await build_brief(topic)
    if _cached_brief_ok(text):
        _brief_cache[key] = text
        if len(_brief_cache) > 8:
            oldest = next(iter(_brief_cache))
            _brief_cache.pop(oldest, None)
    return text


@morning.handle()
async def handle_morning(event: MessageEvent, matcher: Matcher, args: Message = CommandArg()) -> None:
    raw = args.extract_plain_text()
    if is_usage_request(raw):
        await matcher.finish(cute_reply("发 /早报 查看今日简报，也可以用 /早报 科技 指定主题。", "usage"))
        return
    query = await CardQuery.start(matcher, _session_key(event), _last_used, config.COOLDOWN_SECONDS, "早报")
    text = await build_brief(_clip_topic(raw))
    if not _cached_brief_ok(text):
        await matcher.finish(text)
        return
    await query.send_success(text)


_ON = {"开", "开启", "on", "enable"}
_OFF = {"关", "关闭", "off", "disable"}
_STATUS = {"状态", "status"}


def _event_group_id(event: MessageEvent) -> int | None:
    if isinstance(event, GroupMessageEvent):
        return int(event.group_id)
    return None


async def _admin_push(event: MessageEvent, matcher: Matcher, raw_text: str) -> None:
    """/早报推送 开|关|状态 [HH:MM] [主题] [群号]；默认关。"""
    parts = (raw_text or "").split()
    action = parts[0].casefold() if parts else "状态"
    rest = parts[1:]
    gid, remaining, error = push.resolve_group_id(_event_group_id(event), rest)
    if error:
        await matcher.finish(cute_reply(error, "usage"))

    if action in _ON or action in _OFF:
        if action in _OFF and remaining:
            await matcher.finish(cute_reply("用法：/早报推送 关 [群号]", "usage"))
            return
        try:
            changes = push.parse_schedule(remaining)
        except ValueError as exc:
            await matcher.finish(cute_reply(str(exc), "usage"))
            return
        try:
            rec = push.set_group(gid, enabled=action in _ON, **changes)
        except (OSError, ValueError, RecursionError) as exc:
            logger.warning(f"[morning_news] 设置保存失败：{type(exc).__name__}")
            await matcher.finish(cute_reply("早报设置未能保存，请联系维护者检查配置后重试。", "error"))
            return
        if action in _OFF:
            await matcher.finish(cute_reply(f"已关闭群 {gid} 的定时早报。", "success"))
            return
        clock = f"{rec['hour']:02d}:{rec['minute']:02d}"
        await matcher.finish(cute_reply(
            f"已为群 {gid} 开启定时早报：每天 {clock}「{rec['topic']}」。\n"
            "仅在指定群生效。安静模式或关闭 morning_news 时跳过当日，不补发。",
            "success",
        ))
        return
    if action in _STATUS or not parts:
        if remaining:
            await matcher.finish(cute_reply("用法：/早报推送 状态 [群号]", "usage"))
        await matcher.finish(cute_reply(push.format_status(gid), "info"))
    await matcher.finish(cute_reply(
        "用法：/早报推送 开|关|状态 [HH:MM] [主题] [群号]\n"
        "例如：/早报推送 开 08:00 科技",
        "usage",
    ))


register_admin_route("早报推送", "group_settings", _admin_push)


def _skip_quiet_group(gid: str, today: str) -> bool:
    if not _gs_skip_push(gid, "morning_news"):
        return False
    push.mark_sent(gid, today)
    logger.info(f"[morning_news] 群 {gid} 安静/已禁用，今日定时早报跳过")
    return True


async def _deliver_brief(bot, job: dict, today: str) -> bool:
    gid = job["group_id"]
    text = await brief_for_push(job["topic"], today)
    if not push.job_is_current(job, today):
        return False
    if _skip_quiet_group(gid, today):
        return True
    if not _cached_brief_ok(text):
        logger.warning(f"[morning_news] 群 {gid} 简报失败，窗口内重试")
        return False
    try:
        await bot.send_group_msg(group_id=int(gid), message=literal_message(text))
    except Exception as exc:
        if is_left_group_error(exc):
            drop_push_target(gid)
            logger.warning(f"[morning_news] 群 {gid} 已不在群内，已摘掉定时早报")
        else:
            logger.warning(f"[morning_news] 群 {gid} 发送定时早报失败：{type(exc).__name__}")
        return False
    push.mark_sent(gid, today)
    return True


async def push_due(now: datetime | None = None) -> list[str]:
    """同一群一次只处理一份早报，安静时记为跳过，提交失败可在窗口内重试。"""
    current = now or datetime.now(push.BEIJING)
    jobs = push.due_jobs(current)
    if not jobs:
        return []
    handled: list[str] = []
    bot = _get_bot()
    if bot is None:
        logger.warning("[morning_news] 没有可用的机器人实例，稍后重试定时早报")
    for job in jobs:
        gid = job["group_id"]
        today = job["scheduled_date"]
        if gid in _in_flight or not push.job_is_current(job, today):
            continue
        if _skip_quiet_group(gid, today):
            handled.append(gid)
            continue
        if bot is None:
            continue
        _in_flight.add(gid)
        try:
            if await _deliver_brief(bot, job, today):
                handled.append(gid)
        finally:
            _in_flight.discard(gid)
    return handled


async def _poll_loop() -> None:
    while True:
        await asyncio.sleep(config.POLL_INTERVAL)
        try:
            await push_due()
        except Exception as exc:
            logger.warning(f"[morning_news] 定时推送轮询出错：{exc}")


driver = get_driver()
_poll_task = BackgroundTask("morning-news-push", logger)


@driver.on_startup
async def _start_poll() -> None:
    _poll_task.start(_poll_loop)
    logger.info("[morning_news] 定时早报轮询已启动（默认全关）")


@driver.on_shutdown
async def _stop_poll() -> None:
    await _poll_task.stop()
