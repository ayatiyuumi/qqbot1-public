"""/历史上的今天：查 Wikimedia 当天大事，不自动推送。"""

from __future__ import annotations

from nonebot import on_command
from nonebot.adapters.onebot.v11 import Message, MessageEvent
from nonebot.matcher import Matcher
from nonebot.params import CommandArg

from src.bot_core.interaction_text import cute_reply
from src.bot_core.query_session import CardQuery, session_key as _session_key

from . import client

COOLDOWN_SECONDS = 30.0
_last_used: dict[str, float] = {}

history = on_command(
    "历史上的今天",
    aliases={"今日历史", "todayinhistory"},
    priority=5,
    block=True,
)


def usage_text() -> str:
    return "发 /历史上的今天 看当天大事。也可以 /历史上的今天 10-31。"


@history.handle()
async def handle_history(event: MessageEvent, matcher: Matcher, args: Message = CommandArg()) -> None:
    parsed = client.parse_month_day(args.extract_plain_text())
    if parsed is None:
        await matcher.finish(cute_reply(usage_text(), "usage"))
        return

    query = await CardQuery.start(matcher, _session_key(event), _last_used, COOLDOWN_SECONDS, "历史上的今天")
    month, day = parsed
    text = await client.fetch_history(month, day)
    await query.finish(text, "【历史上的今天")
