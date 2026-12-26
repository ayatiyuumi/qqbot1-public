"""/答案之书：本地抽一句短答，不自动推送。"""

from __future__ import annotations

from nonebot import on_command
from nonebot.adapters.onebot.v11 import Message, MessageEvent
from nonebot.matcher import Matcher
from nonebot.params import CommandArg

from src.bot_core.command_args import is_usage_request
from src.bot_core.interaction_text import cute_reply
from src.bot_core.query_session import CardQuery, session_key as _session_key

from . import book

COOLDOWN_SECONDS = 8.0
_last_used: dict[str, float] = {}

answer = on_command(
    "答案之书",
    aliases={"翻一页", "answerbook"},
    priority=5,
    block=True,
)


def usage_text() -> str:
    return book.usage_text()


@answer.handle()
async def handle_answer(event: MessageEvent, matcher: Matcher, args: Message = CommandArg()) -> None:
    raw = args.extract_plain_text()
    if is_usage_request(raw):
        await matcher.finish(cute_reply(usage_text(), "usage"))
        return

    query = await CardQuery.start(matcher, _session_key(event), _last_used, COOLDOWN_SECONDS, "答案之书")
    question = book.clip_question(raw)
    text = book.format_card(book.pick_answer(), question)
    await query.send_success(cute_reply(text, "info"))
