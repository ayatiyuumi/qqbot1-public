"""/假期：法定假与节日倒计时，不自动推送。"""

from __future__ import annotations

from nonebot import on_command
from nonebot.adapters.onebot.v11 import Message, MessageEvent
from nonebot.matcher import Matcher
from nonebot.params import CommandArg

from src.bot_core.command_args import is_usage_request
from src.bot_core.interaction_text import cute_reply
from src.bot_core.query_session import CardQuery, session_key as _session_key

from . import calendar

COOLDOWN_SECONDS = 8.0
_last_used: dict[str, float] = {}

holiday = on_command("假期", aliases={"holiday", "放假", "摸鱼"}, priority=5, block=True)


@holiday.handle()
async def handle_holiday(event: MessageEvent, matcher: Matcher, args: Message = CommandArg()) -> None:
    # 框架分发会注入 Message。旧代码直接传两个参数调用时，仍按无参数查询处理。
    if isinstance(args, Message) and is_usage_request(args.extract_plain_text()):
        await matcher.finish(cute_reply("发 /假期 查看今天、周末和日历中接下来的节日。", "usage"))
        return
    query = await CardQuery.start(matcher, _session_key(event), _last_used, COOLDOWN_SECONDS, "假期")
    await query.send_success(cute_reply(calendar.format_card(), "info"))
