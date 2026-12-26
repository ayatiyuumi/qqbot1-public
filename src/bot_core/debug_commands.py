"""全插件调试命令，独立于 ai_chat 的加载和群开关。"""

from nonebot import get_driver, on_command
from nonebot.adapters.onebot.v11 import Bot, Message, MessageEvent
from nonebot.matcher import Matcher
from nonebot.params import CommandArg
from src.command_access import register_system_command
from .interaction_text import cute_reply
from . import debug_trace


def _can_use_debug(user_id: object) -> bool:
    from src.admin_console import has_admin_role
    if has_admin_role(user_id, "ai_memory"):
        return True
    return str(user_id) in {str(value) for value in (get_driver().config.superusers or set())}


debug_cmd = on_command("debug", aliases={"调试"}, priority=5, block=True)
register_system_command(debug_cmd)


@debug_cmd.handle()
async def handle_debug(bot: Bot, event: MessageEvent, matcher: Matcher, args: Message = CommandArg()):
    """管理员查询本人的调用记录；群聊内的报告仍发回当前群。"""
    if not _can_use_debug(event.user_id):
        await matcher.finish(cute_reply("调试模式只有管理员能用。", "permission"))
    from src.bot_core import debug_trace
    raw = (args.extract_plain_text() if hasattr(args, "extract_plain_text") else str(args or "")).strip()
    action = debug_trace.parse_arg(raw)
    if action is None:
        await matcher.finish(
            cute_reply("用法：/debug 查看；/debug 开|关；/debug 最近；/debug 记录编号；私聊 /debug 后台 [插件或任务名]。", "usage")
        )
    if action == "status":
        state = "开" if debug_trace.is_enabled(event.user_id) else "关"
        await matcher.finish(
            cute_reply(
                f"你的全插件调试模式：{state}。开启后，你触发的成功或失败都会附执行记录，报告发在当前会话。"
                "关闭后仍可 /debug 最近 或按编号回查。开关重启后关闭，日志最多保留七天。",
                "info",
            )
        )
    if action in {"recent", "record", "background"}:
        group_id = str(getattr(event, "group_id", ""))
        background = raw.split(maxsplit=1)[1] if action == "background" and len(raw.split(maxsplit=1)) == 2 else ""
        if action == "background" and group_id:
            await matcher.finish(cute_reply("后台任务日志请在私聊里查询：/debug 后台 [插件或任务名]。", "usage"))
        record = debug_trace.lookup(bot_id=event.self_id, user_id=event.user_id, group_id=group_id,
                                    trace_id=raw.lower() if action == "record" else "",
                                    background_plugin=background if action == "background" else None)
        if record is None and action == "record" and not group_id:
            record = debug_trace.lookup(bot_id=event.self_id, user_id=event.user_id,
                                        trace_id=raw.lower(), background_plugin="")
        if record is None:
            await matcher.finish(cute_reply("没有找到可查看的记录。只能查询自己的调用；后台日志在私聊查询，过期或超出容量的记录会清理。", "empty"))
        await debug_trace.deliver(bot, event, record)
        await matcher.finish()
    debug_trace.set_enabled(event.user_id, action == "on")
    if action == "on":
        await matcher.finish(
            cute_reply("已打开全插件调试。之后你触发的成功或失败都会另附执行记录，发在当前会话。开关重启后关闭，日志可回查。", "success")
        )
    await matcher.finish(cute_reply("已关闭自动调试报告。正常回复直接给结果，仍可用 /debug 最近 或记录编号回查。", "success"))
