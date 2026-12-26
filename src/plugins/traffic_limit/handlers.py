"""/限行：北京今日尾号，也可查明天、本周或某个尾号。"""

from __future__ import annotations

from nonebot import on_command
from nonebot.adapters.onebot.v11 import Message, MessageEvent
from nonebot.matcher import Matcher
from nonebot.params import CommandArg

from src.bot_core.interaction_text import cute_reply
from src.bot_core.query_session import CardQuery, session_key as _session_key

from . import rules

COOLDOWN_SECONDS = 8.0
_last_used: dict[str, float] = {}

limit = on_command("限行", aliases={"尾号", "限号", "xianxing"}, priority=5, block=True)


def usage_text() -> str:
    return rules.usage_text()


def reset_for_tests() -> None:
    _last_used.clear()


@limit.handle()
async def handle_limit(event: MessageEvent, matcher: Matcher, args: Message = CommandArg()) -> None:
    parsed = rules.parse_request(args.extract_plain_text())
    if parsed["mode"] == "usage":
        await matcher.finish(cute_reply(usage_text(), "usage"))
        return

    query = await CardQuery.start(matcher, _session_key(event), _last_used, COOLDOWN_SECONDS, "限行")
    await query.send_success(cute_reply(rules.format_card(parsed), "info"))
