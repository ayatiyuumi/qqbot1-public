"""/金价：查黄金行情、金店、银行金条或回收价。"""

from __future__ import annotations

from nonebot import on_command
from nonebot.adapters.onebot.v11 import Message, MessageEvent
from nonebot.matcher import Matcher
from nonebot.params import CommandArg

from src.bot_core.interaction_text import cute_reply
from src.bot_core.query_session import CardQuery, session_key as _session_key

from . import client

COOLDOWN_SECONDS = 15.0
_last_used: dict[str, float] = {}

gold = on_command("金价", aliases={"gold", "今日金价", "查金价"}, priority=5, block=True)


def usage_text() -> str:
    return client.usage_text()


def reset_for_tests() -> None:
    _last_used.clear()
    client.reset_for_tests()


@gold.handle()
async def handle_gold(event: MessageEvent, matcher: Matcher, args: Message = CommandArg()) -> None:
    parsed = client.parse_request(args.extract_plain_text())
    if parsed["mode"] == "usage":
        await matcher.finish(cute_reply(usage_text(), "usage"))
        return

    query = await CardQuery.start(matcher, _session_key(event), _last_used, COOLDOWN_SECONDS, "金价")
    text = await client.fetch_card(parsed["mode"])
    await query.finish(text, "【金价")
