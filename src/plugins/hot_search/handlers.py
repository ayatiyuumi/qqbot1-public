"""/热搜：查微博或百度实时热搜，不自动推送。"""

from __future__ import annotations

from nonebot import on_command
from nonebot.adapters.onebot.v11 import Message, MessageEvent
from nonebot.matcher import Matcher
from nonebot.params import CommandArg

from src.bot_core.interaction_text import cute_reply
from src.bot_core.query_session import CardQuery, session_key as _session_key

from . import client

COOLDOWN_SECONDS = 20.0
_last_used: dict[str, float] = {}

hot = on_command(
    "热搜",
    aliases={"hot", "微博热搜", "热点"},
    priority=5,
    block=True,
)


def usage_text() -> str:
    return client.usage_text()


def reset_for_tests() -> None:
    _last_used.clear()
    client.reset_for_tests()


@hot.handle()
async def handle_hot(event: MessageEvent, matcher: Matcher, args: Message = CommandArg()) -> None:
    parsed = client.parse_source(args.extract_plain_text())
    if parsed["mode"] == "usage":
        await matcher.finish(cute_reply(usage_text(), "usage"))
        return

    query = await CardQuery.start(matcher, _session_key(event), _last_used, COOLDOWN_SECONDS, "热搜")
    text = await client.fetch_card(parsed["source"])
    await query.finish(text, "【热搜")
