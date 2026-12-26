"""/油价：按地区查汽油柴油，同一会话记住上次地区。"""

from __future__ import annotations

from nonebot import on_command
from nonebot.adapters.onebot.v11 import Message, MessageEvent
from nonebot.matcher import Matcher
from nonebot.params import CommandArg

from src.bot_core.command_args import is_usage_request
from src.bot_core.interaction_text import cute_reply
from src.bot_core.query_session import CardQuery, session_key as _session_key

from . import client, config

_last_used: dict[str, float] = {}

oil = on_command("油价", aliases={"oil", "今日油价", "汽油"}, priority=5, block=True)


def usage_text() -> str:
    return client.usage_text()


def reset_for_tests() -> None:
    _last_used.clear()
    client.reset_for_tests()


@oil.handle()
async def handle_oil(event: MessageEvent, matcher: Matcher, args: Message = CommandArg()) -> None:
    key = _session_key(event)
    raw = args.extract_plain_text().strip()
    region = client.resolve_region(raw or config.get_last_region(key))
    if is_usage_request(raw) or not region:
        await matcher.finish(cute_reply(usage_text(), "usage"))

    query = await CardQuery.start(matcher, key, _last_used, config.COOLDOWN_SECONDS, "油价")

    text = await client.fetch_card(region)
    await query.finish(text, "【油价", remember=lambda: config.set_last_region(key, region))
