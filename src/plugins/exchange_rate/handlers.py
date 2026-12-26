"""/汇率：查 Frankfurter 参考汇率，不自动推送。"""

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

fx = on_command(
    "汇率",
    aliases={"exchange", "换汇"},
    priority=5,
    block=True,
)


def usage_text() -> str:
    return client.usage_text()


@fx.handle()
async def handle_exchange(event: MessageEvent, matcher: Matcher, args: Message = CommandArg()) -> None:
    parsed = client.parse_request(args.extract_plain_text())
    if parsed["mode"] == "usage":
        await matcher.finish(cute_reply(usage_text(), "usage"))
        return

    query = await CardQuery.start(matcher, _session_key(event), _last_used, COOLDOWN_SECONDS, "汇率")
    text = await client.fetch_card(parsed)
    await query.finish(text, "【汇率")
