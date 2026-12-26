"""group_settings 的命令注册、运行前拦截与主逻辑。

集中放：/本群设置、/group quiet、/group switch 命令，以及 run_preprocessor 拦截逻辑。

本插件主线：本群开关/安静命令 → 保存群设置 → 下一条消息的前置检查 → 后台清理到期安静状态。
先读 handle_ 开头的用户入口，再按它调用的配置/解析函数向下看；后台循环放在文件后部。
注册函数不等于立即执行：命令等待消息，启动回调才负责开启长期任务。
"""

from src.bot_core.interaction_text import cute_reply

import math
import re
import time

from nonebot import get_driver, logger, on_command
from nonebot.adapters import Event
from nonebot.adapters.onebot.v11 import (
    Bot,
    GroupMessageEvent,
    Message,
    MessageEvent,
)
from nonebot.matcher import Matcher
from nonebot.message import IgnoredException, run_preprocessor
from nonebot.params import CommandArg

from src.bot_core.background import BackgroundTask
from src.bot_core.group_policy import MAX_QUIET_TIME, quiet_at, valid_quiet_time
from src.bot_core.qq_ids import parse_qq_number
from src.command_catalog import plugin_label
from src.community_plugins import local_plugin_name
from src.admin_console import has_admin_role, register_admin_route

from . import config


# 工具函数

def _can_manage(event: MessageEvent) -> bool:
    """判断发送者是否拥有管理群设置的统一角色（群聊/私聊相同）。"""
    return has_admin_role(event.user_id, "group_settings")



# 运行前拦截器：按群禁用插件 + 安静模式

# 群消息和群撤回通知都检查插件开关。只有群消息需要再查安静名单。
# 管理保护入口与安静允许名单是不同条件；实际后台推送需另用共享只读设置函数核对。
@run_preprocessor
async def _group_settings_preprocessor(
    event: Event,
    matcher: Matcher,
):
    """在每个响应器运行前检查：本群是否禁用了该插件 / 是否处于安静模式。

    如果该插件在本群被禁用，抛出 IgnoredException 取消本次响应。
    如果处于安静模式且该插件不在白名单中，也取消响应。
    """
    from nonebot.adapters.onebot.v11 import GroupRecallNoticeEvent
    from src.command_access import is_opt_in_switch, is_system_command
    if is_system_command(matcher):
        return

    if not isinstance(event, (GroupMessageEvent, GroupRecallNoticeEvent)):
        return
    gid = str(event.group_id)

    # 获取当前响应器所属的插件名（拿不到就放行）
    try:
        plugin_name = local_plugin_name(matcher.plugin_name or "")
    except Exception:
        plugin_name = ""
    if not plugin_name:
        return

    # 猜群友处理撤回通知时只移除题材和停局，不发送消息。关闭游戏后也要尊重撤回。
    if isinstance(event, GroupRecallNoticeEvent) and plugin_name == "quote_quiz":
        return

    # 1) 检查插件是否被本群禁用
    if config.is_plugin_disabled(gid, plugin_name) and not is_opt_in_switch(plugin_name, matcher):
        if config._DEBUG:
            logger.info(f"[group_settings] 拦截 {plugin_name}（群 {gid} 已禁用）")
        raise IgnoredException(f"插件 {plugin_name} 在群 {gid} 已被禁用")

    # 2) 检查安静模式
    if isinstance(event, GroupMessageEvent) and config.is_quiet_blocking_plugin(gid, plugin_name):
        if config._DEBUG:
            logger.info(f"[group_settings] 安静模式拦截 {plugin_name}（群 {gid}）")
        raise IgnoredException(f"群 {gid} 处于安静模式，已暂停 {plugin_name}")


# 命令一：/本群设置 —— 查看本群设置状态

def _quiet_status(settings: dict) -> str:
    """以同一时刻核对定时与夜间两种规则，避免刚设完 30 秒就显示 0 分钟。"""
    now = time.time()
    until, hours = settings.get("quiet_until"), settings.get("quiet_hours")
    lines = []
    if until is not None:
        if not valid_quiet_time(until):
            lines.append("临时下播时间异常，请联系管理员核对。")
        elif until > now:
            remaining = math.ceil(until - now)
            h, rest = divmod(remaining, 3600)
            m, sec = divmod(rest, 60)
            parts = [(h, "小时"), (m, "分钟"), (sec, "秒")]
            label = "".join(f"{n}{unit}" for n, unit in parts if n)
            lines.append(f"当前已下播，临时下播还剩 {label}。")
    if hours is not None:
        if isinstance(hours, dict) and all(
            type(hours.get(k)) is int and 0 <= hours[k] <= 23 for k in ("start", "end")
        ):
            state = "生效中" if quiet_at(now, None, hours) else "当前未生效"
            lines.append(f"每日下播：{hours['start']:02d}:00 - {hours['end']:02d}:00（{state}）。")
        else:
            lines.append("每日下播时间异常，请联系管理员核对。")
    return "\n".join(lines) or "当前为开播模式。"


group_settings_cmd = on_command(
    "本群设置", aliases={"群设置", "groupsettings", "本群状态"}, priority=5, block=True,
)


@group_settings_cmd.handle()
async def handle_group_settings(
    event: MessageEvent,
    bot: Bot,
    matcher: Matcher,
    args: Message = CommandArg(),
):
    """查看本群的设置状态。"""
    if not isinstance(event, GroupMessageEvent):
        await matcher.finish(cute_reply("本群设置只能在群聊里查看哦～", "warning"))

    gid = str(event.group_id)
    settings = config.get_group_settings(gid)

    disabled = settings.get("disabled_plugins") or []
    enabled_opt_in = settings.get("enabled_opt_in_plugins") or []
    lines = ["本群设置：", ""]

    # 插件开关
    if disabled:
        lines.append("已关闭的插件：")
        for p in disabled:
            lines.append(f"- {plugin_label(p)}")
    else:
        lines.append("常规插件均已开启")

    if enabled_opt_in:
        lines.append("已显式开启（默认关）的插件：")
        for p in enabled_opt_in:
            lines.append(f"- {plugin_label(p)}")
    else:
        lines.append("无显式开启的敏感插件（如 antirecall 默认关）")

    lines.append("")

    lines.append(_quiet_status(settings))
    lines.append("")
    lines.append(
        f"管理命令：/{_SWITCH_COMMAND} 关|开 插件名 | /{_QUIET_COMMAND} 时长 | /{_QUIET_COMMAND} cancel"
    )

    await matcher.finish(cute_reply("\n".join(lines), "info"))


# 命令二：/group switch —— 在本群开关插件

_SWITCH_COMMAND = "group switch"
_SWITCH_USAGE = (
    "用法：\n"
    f"/{_SWITCH_COMMAND} 关 插件名 [群号]   关闭插件\n"
    f"/{_SWITCH_COMMAND} 开 插件名 [群号]   开启插件\n"
    f"/{_SWITCH_COMMAND} 列表 [群号]       查看已关闭插件与可选插件状态\n\n"
    "群聊可省略群号（默认本群）；私聊必须带群号。\n"
    "开关 antirecall 需 group_settings 管理角色（与 /adm 同源）。\n"
    "插件名请填英文 ID，如 ai_chat、antirecall、repeat_machine。\n"
    "群内可发 /本群设置 查看当前状态"
)

_SWITCH_ACTIONS = {
    "列表": "列表", "list": "列表", "ls": "列表",
    "关": "关", "关闭": "关", "off": "关", "disable": "关",
    "开": "开", "开启": "开", "on": "开", "enable": "开",
}


def _switch_list(gid: str) -> str:
    """只读取目标群的状态，不打开或关闭任何插件。"""
    settings = config.get_group_settings(gid)
    disabled = settings.get("disabled_plugins") or []
    enabled_opt_in = settings.get("enabled_opt_in_plugins") or []
    lines = [f"群 {gid}：", ""]
    if disabled:
        lines.append("已关闭的插件：")
        lines.extend(f"- {plugin_label(p)}" for p in disabled)
    else:
        lines.append("默认开启的插件均已开启。")
    if config.OPT_IN_PLUGINS:
        lines.append("")
        lines.append("可选插件（默认关，需显式开启）：")
        for name in sorted(config.OPT_IN_PLUGINS):
            state = "开" if name in enabled_opt_in else "关（默认）"
            lines.append(f"- {plugin_label(name)}：{state}")
    return "\n".join(lines)


def _switch_reply(event: MessageEvent, parts: list[str]) -> tuple[str, str]:
    """权限通过后解析命令。群号写错时直接提示，不能退回当前群。"""
    action = _SWITCH_ACTIONS.get(parts[0]) if parts else None
    if action is None:
        return _SWITCH_USAGE, "usage"

    listing = action == "列表"
    if not listing and len(parts) < 2:
        example = "开 antirecall 20002" if action == "开" else "关 repeat_machine"
        return f"用法：/{_SWITCH_COMMAND} {action} 插件名 [群号]\n例如：/{_SWITCH_COMMAND} {example}", "usage"

    index = 1 if listing else 2
    target = parts[index] if len(parts) > index else None
    sample = "列表" if listing else f"{action} antirecall"
    hint = f"示例：/{_SWITCH_COMMAND} {sample} 20002"
    if len(parts) > index + 1:
        return _SWITCH_USAGE, "usage"
    if target is not None:
        number = parse_qq_number(target)
        if number is None or number < 10000:
            return f"群号格式不对：{target[:25]}。{hint}", "usage"
        target = str(number)

    in_group = isinstance(event, GroupMessageEvent)
    if target is None:
        if not in_group:
            return f"私聊请带群号。{hint}", "usage"
        target = str(event.group_id)

    if listing:
        return _switch_list(target), "info"

    change = config.enable_plugin if action == "开" else config.disable_plugin
    result = change(target, parts[1])
    if not in_group:
        result = f"群 {target}：{result}"
    return result, "info"


async def handle_group_switch(
    event: MessageEvent,
    bot: Bot,
    matcher: Matcher,
    args: Message = CommandArg(),
):
    """开关指定群的插件；需 group_settings 管理员角色。

    用法：
        /group switch 关 插件名 [群号]   关闭插件
        /group switch 开 插件名 [群号]   开启插件
        /group switch 列表 [群号]       查看已关闭插件与可选插件状态

    群聊可省略群号（默认本群）；私聊必须带群号。
    开关 antirecall 需具备 group_settings 管理角色（与 /adm 同源）。
    """
    if not _can_manage(event):
        return await matcher.finish(cute_reply(
            "这条需要项目管理员角色 group_settings（和 /adm 同源，看 src/admin_roles.json），"
            f"不是 QQ 群主/管理员。你当前 QQ：{event.user_id}。\n"
            "自查：私聊发 /adm cmd group，若列表里没有 group switch，说明你的号不在 group_settings 里。",
            "permission",
        ))

    try:
        reply, kind = _switch_reply(event, args.extract_plain_text().split())
    except (OSError, ValueError) as exc:
        logger.warning(f"[group_settings] 保存开关失败：{type(exc).__name__}")
        reply, kind = "群开关保存失败，原设置未改动，请检查群设置文件。", "error"
    await matcher.finish(cute_reply(reply, kind))


# 命令三：/group quiet —— 设置安静模式

_QUIET_COMMAND = "group quiet"


async def handle_quiet(
    event: GroupMessageEvent,
    bot: Bot,
    matcher: Matcher,
    args: Message = CommandArg(),
):
    """设置安静模式（需 group_settings 管理员角色）。

    用法：
        /group quiet 2小时          安静 2 小时
        /group quiet 30分钟         安静 30 分钟
        /group quiet 夜间           设置夜间安静（23:00 - 07:00）
        /group quiet cancel  取消安静模式
        /group quiet                查看当前安静状态
    """
    if not isinstance(event, GroupMessageEvent):
        await matcher.finish(cute_reply("下播设置只能在群聊里使用。", "warning"))

    if not _can_manage(event):
        await matcher.finish(cute_reply(
            "安眠模式需要项目管理员角色 group_settings（/adm 同源，src/admin_roles.json），"
            f"不是 QQ 群管。你当前 QQ：{event.user_id}。",
            "permission",
        ))

    gid = str(event.group_id)
    text = args.extract_plain_text().strip()

    if not text:
        status = _quiet_status(config.get_group_settings(gid))
        await matcher.finish(cute_reply(
            f"{status}\n用法：/{_QUIET_COMMAND} 2小时 | /{_QUIET_COMMAND} 夜间 | /{_QUIET_COMMAND} cancel",
            "info",
        ))
        return

    try:
        if text.lower() in ("cancel", "取消", "关闭", "off", "stop"):
            result = config.set_quiet(gid, None)
        elif text.lower() in ("夜间", "夜晚", "night"):
            result = config.set_quiet(gid, None, quiet_hours={"start": 23, "end": 7})
        else:
            duration = _parse_duration(text)
            result = config.set_quiet(gid, duration) if duration is not None else None
    except (OSError, ValueError, OverflowError) as exc:
        logger.warning(f"[group_settings] 保存安静模式失败：{type(exc).__name__}")
        await matcher.finish(cute_reply("下播设置保存失败，原设置未改动，请检查群设置文件。", "error"))
        return

    if result is not None:
        await matcher.finish(cute_reply(result, "info"))
        return
    await matcher.finish(
        cute_reply("没有识别到时间，请用：\n"
        f"/{_QUIET_COMMAND} 2小时 | /{_QUIET_COMMAND} 30分钟 | /{_QUIET_COMMAND} 夜间 | /{_QUIET_COMMAND} cancel", "usage")
    )


async def _admin_group_switch(event: MessageEvent, matcher: Matcher, raw_text: str) -> None:
    """把 /group switch 的参数交给开关处理逻辑（群聊或私聊带群号）。"""
    await handle_group_switch(event, None, matcher, Message(raw_text))


async def _admin_group_quiet(event: MessageEvent, matcher: Matcher, raw_text: str) -> None:
    """把 /group quiet 的参数交给群安静模式逻辑。"""
    if not isinstance(event, GroupMessageEvent):
        await matcher.finish(cute_reply("下播设置只能在群聊里使用。", "warning"))
    await handle_quiet(event, None, matcher, Message(raw_text))


register_admin_route("group switch", "group_settings", _admin_group_switch)
register_admin_route("group quiet", "group_settings", _admin_group_quiet)


def _parse_duration(text: str) -> int | None:
    """解析正时长。纯数字按分钟；组合单位需完整匹配，且截止时间必须可表示。"""
    text = text.strip()
    if text.isdecimal():
        if len(text) > 12:
            return None
        seconds = int(text) * 60
    else:
        unit_seconds = {"天": 86400, "小时": 3600, "时": 3600,
                        "分钟": 60, "分": 60, "秒": 1}
        unit = re.compile(r"(\d{1,12})\s*(小时|分钟|天|时|分|秒)\s*")
        position = 0
        seconds = 0
        while position < len(text):
            match = unit.match(text, position)
            if not match:
                return None
            seconds += int(match[1]) * unit_seconds[match[2]]
            position = match.end()
    return seconds if 0 < seconds < MAX_QUIET_TIME - time.time() else None


# 注册启动钩子：清理过期的安静模式

async def _cleanup_quiet_loop():
    """后台循环：定期清理过期的安静模式。"""
    import asyncio

    while True:
        await asyncio.sleep(60)  # 每分钟检查一次
        try:
            await asyncio.to_thread(config.expire_quiet, time.time())
        except Exception as exc:
            logger.warning(f"[group_settings] 后台清理出错：{type(exc).__name__}")


driver = get_driver()
_cleanup_task = BackgroundTask("group-settings-cleanup", logger)


@driver.on_startup
async def _start_cleanup():
    """启动时创建后台清理任务。"""
    _cleanup_task.start(_cleanup_quiet_loop)
    logger.info("[group_settings] 后台安静模式清理已启动")


@driver.on_shutdown
async def _stop_cleanup():
    """停机时取消清理任务。"""
    await _cleanup_task.stop()
