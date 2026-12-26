"""/一言：抽一句 Hitokoto，不自动推送。"""

from __future__ import annotations

from nonebot import on_command
from nonebot.adapters.onebot.v11 import Message, MessageEvent
from nonebot.matcher import Matcher
from nonebot.params import CommandArg

from src.bot_core.interaction_text import cute_reply
from src.bot_core.query_session import CardQuery, session_key as _session_key

from . import client

COOLDOWN_SECONDS = 8.0
_last_used: dict[str, float] = {}

hitokoto = on_command(
    "一言",
    aliases={"hitokoto", "句子"},
    priority=5,
    block=True,
)


def usage_text() -> str:
    return client.usage_text()


@hitokoto.handle()
async def handle_hitokoto(event: MessageEvent, matcher: Matcher, args: Message = CommandArg()) -> None:
    parsed = client.parse_type(args.extract_plain_text())
    if parsed["mode"] == "usage":
        await matcher.finish(cute_reply(usage_text(), "usage"))
        return

    query = await CardQuery.start(matcher, _session_key(event), _last_used, COOLDOWN_SECONDS, "一言")
    code = parsed.get("code") if parsed["mode"] == "type" else None
    text = await client.fetch_sentence(code)
    await query.finish(text, "【一言】")
