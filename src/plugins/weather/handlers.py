"""/天气：按城市查 wttr.in，同一会话记住上次城市。"""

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

weather = on_command("天气", aliases={"weather", "今日天气", "查天气"}, priority=5, block=True)


def usage_text() -> str:
    return "发 /天气 上海 查实时天气。同一会话再发 /天气 会用上次的城市。"


@weather.handle()
async def handle_weather(event: MessageEvent, matcher: Matcher, args: Message = CommandArg()) -> None:
    key = _session_key(event)
    raw = args.extract_plain_text().strip()
    city = client.clip_city(raw or config.get_last_city(key))
    if is_usage_request(raw) or not city:
        await matcher.finish(cute_reply(usage_text(), "usage"))

    query = await CardQuery.start(matcher, key, _last_used, config.COOLDOWN_SECONDS, "天气")

    text = await client.fetch_weather(city)
    await query.finish(text, "【天气", remember=lambda: config.set_last_city(key, city))
