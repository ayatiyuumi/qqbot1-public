"""/翻译：把一段文字或引用消息译成中文或指定语言。"""

from __future__ import annotations

from nonebot import on_command
from nonebot.adapters.onebot.v11 import Message, MessageEvent
from nonebot.matcher import Matcher
from nonebot.params import CommandArg

from src.bot_core.interaction_text import cute_reply
from src.bot_core.query_session import CardQuery, session_key as _session_key

from . import client

COOLDOWN_SECONDS = 10.0
_last_used: dict[str, float] = {}

translate = on_command(
    "翻译",
    aliases={"translate", "译一下"},
    priority=5,
    block=True,
)


def reply_text(event: MessageEvent) -> str:
    reply = getattr(event, "reply", None)
    if reply is None:
        return ""
    message = getattr(reply, "message", None)
    if message is None:
        return ""
    extract = getattr(message, "extract_plain_text", None)
    raw = extract() if callable(extract) else str(message)
    return " ".join((raw or "").split())


def usage_text() -> str:
    return client.usage_text()


@translate.handle()
async def handle_translate(event: MessageEvent, matcher: Matcher, args: Message = CommandArg()) -> None:
    parsed = client.parse_request(args.extract_plain_text(), quoted=reply_text(event))
    if parsed["mode"] == "usage":
        await matcher.finish(cute_reply(usage_text(), "usage"))
        return

    query = await CardQuery.start(matcher, _session_key(event), _last_used, COOLDOWN_SECONDS, "翻译")
    text = await client.fetch_card(parsed)
    await query.finish(text, "【翻译")
