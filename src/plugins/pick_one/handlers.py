"""/抽人：群里抽群友；带选项或数字时在参数里抽。"""

from __future__ import annotations

import asyncio

from nonebot import on_command
from nonebot.adapters.onebot.v11 import Bot, GroupMessageEvent, Message, MessageEvent, MessageSegment
from nonebot.matcher import Matcher
from nonebot.params import CommandArg

from src.bot_core.interaction_text import cute_reply, literal_message
from src.bot_core.query_session import CardQuery, session_key as _session_key

from . import pick

COOLDOWN_SECONDS = 8.0
_last_used: dict[str, float] = {}

draw = on_command("抽人", aliases={"抽群友", "随个人"}, priority=5, block=True)


@draw.handle()
async def handle_draw(event: MessageEvent, bot: Bot, matcher: Matcher, args: Message = CommandArg()) -> None:
    request = pick.parse_request(args.extract_plain_text())
    if request["mode"] == "usage":
        await matcher.finish(cute_reply(pick.usage_text(), "usage"))
        return

    query = await CardQuery.start(matcher, _session_key(event), _last_used, COOLDOWN_SECONDS, "抽人")

    if request["mode"] == "choice":
        chosen = pick.pick_choice(request["choices"])
        await query.send_success(literal_message(cute_reply(pick.format_choice(chosen), "info")))
        return

    if request["mode"] == "number":
        value = pick.roll_number(request["high"])
        await query.send_success(cute_reply(pick.format_number(value, request["high"]), "info"))
        return

    if not isinstance(event, GroupMessageEvent):
        await matcher.finish(cute_reply("抽群友只在群里用。也可以 /抽人 吃饭 睡觉，或 /抽人 100。", "usage"))

    try:
        members = await asyncio.wait_for(bot.get_group_member_list(group_id=event.group_id), timeout=5)
    except Exception:
        await matcher.finish(cute_reply("暂时拉不到群成员名单，稍后再试。", "error"))
    if not isinstance(members, list):
        members = []
    info = pick.pick_member(members, self_id=int(event.self_id))
    if info is None:
        await matcher.finish(cute_reply("群里暂时抽不到人。", "empty"))
    uid = int(info.get("user_id") or 0)
    text = cute_reply(pick.format_member(info), "info")
    if uid:
        await query.send_success(MessageSegment.at(uid) + MessageSegment.text("\n" + text))
        return
    await query.send_success(text)
