"""/语录：本群文字语录的收录、抽取和删除。"""

from __future__ import annotations

from nonebot import on_command
from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message, MessageEvent
from nonebot.log import logger
from nonebot.matcher import Matcher
from nonebot.params import CommandArg

from src.bot_core.qq_ids import parse_qq_number
from src.bot_core.qq_segments import display_name
from src.bot_core.command_args import is_usage_request
from src.bot_core.interaction_text import cute_reply, literal_message
from src.bot_core.query_session import CardQuery, session_key

from . import store

COOLDOWN_SECONDS = 8.0
_last_used: dict[str, float] = {}

quotes = on_command("语录", aliases={"quote", "群语录"}, priority=5, block=True)
quotes_add = on_command("语录加", aliases={"加语录", "收录语录"}, priority=5, block=True)
quotes_del = on_command("语录删", aliases={"删语录"}, priority=5, block=True)


async def _storage_error(matcher: Matcher, exc: Exception) -> None:
    logger.warning(f"[group_quotes] 读写失败：{type(exc).__name__}")
    await matcher.finish(cute_reply("语录读写失败，请稍后重试或联系管理员检查语录文件。", "error"))


def usage_add() -> str:
    return "引用一条群消息发 /语录加，或 /语录加 文本 把自己这句话收进去。"


def usage_del() -> str:
    return "发 /语录删 12 删除编号 12。收录者、原作者或群管理可删。"


def _group_id(event: MessageEvent) -> int | None:
    if isinstance(event, GroupMessageEvent):
        return int(event.group_id)
    return None


def _role(event: MessageEvent) -> str:
    sender = getattr(event, "sender", None)
    return str(getattr(sender, "role", "") or "") if sender is not None else ""


def extract_at_user_id(args: Message) -> int | None:
    """命令参数里第一个 @，忽略 @全体。"""
    for seg in args:
        if getattr(seg, "type", "") != "at":
            continue
        qq = str((getattr(seg, "data", None) or {}).get("qq") or "")
        if not qq or qq == "all":
            continue
        return parse_qq_number(qq)
    return None


def _nickname(event: MessageEvent) -> str:
    return display_name(getattr(event, "sender", None), str(event.user_id))


@quotes.handle()
async def handle_quotes(event: MessageEvent, matcher: Matcher, args: Message = CommandArg()) -> None:
    group_id = _group_id(event)
    if group_id is None:
        await matcher.finish(cute_reply("语录只在群里用。引用一条消息发 /语录加。", "usage"))
    query = args.extract_plain_text().strip()
    speaker = extract_at_user_id(args)
    if speaker is None and is_usage_request(query):
        await matcher.finish(cute_reply(
            "发 /语录 随机抽一条，也可以用 /语录 #12、/语录 关键词 或 /语录 @某人。\n" + usage_add(),
            "usage",
        ))
        return
    if speaker is None and any(seg.type == "at" for seg in args):
        await matcher.finish(cute_reply("请 @ 一位具体的群友查语录。", "usage"))
        return
    card = await CardQuery.start(matcher, session_key(event), _last_used, COOLDOWN_SECONDS, "语录")
    try:
        item = store.pick_quote(group_id, query, user_id=speaker)
    except (OSError, ValueError, TypeError, OverflowError) as exc:
        await _storage_error(matcher, exc)
        return
    if item is None:
        if speaker is not None:
            await matcher.finish(cute_reply("没有这个人的语录。引用他的消息发 /语录加。", "empty"))
        if query:
            await matcher.finish(literal_message(cute_reply(
                f"没有含「{query[:32]}」的语录。换个词，或 /语录加 收一条。", "empty",
            )))
        await matcher.finish(cute_reply("这群还没有语录。引用一条消息发 /语录加。", "empty"))
    await card.send_success(literal_message(cute_reply(store.format_quote(item), "info")))


@quotes_add.handle()
async def handle_quotes_add(event: MessageEvent, matcher: Matcher, args: Message = CommandArg()) -> None:
    group_id = _group_id(event)
    if group_id is None:
        await matcher.finish(cute_reply("语录只在群里用。" + usage_add(), "usage"))
    payload = store.extract_reply(event)
    if payload is None:
        text = store.clip_text(args.extract_plain_text())
        if not text:
            await matcher.finish(cute_reply(usage_add(), "usage"))
        payload = {
            "user_id": int(event.user_id),
            "nickname": _nickname(event),
            "text": text,
            "message_id": int(getattr(event, "message_id", 0) or 0) or None,
        }
    try:
        result = store.add_quote(
            group_id,
            user_id=int(payload["user_id"]),
            nickname=str(payload["nickname"]),
            text=str(payload["text"]),
            added_by=int(event.user_id),
            message_id=payload.get("message_id"),
        )
    except (OSError, ValueError, TypeError, OverflowError) as exc:
        await _storage_error(matcher, exc)
        return
    if result["status"] == "empty":
        await matcher.finish(cute_reply("这条没有可收录的文字。", "empty"))
    item = result["item"]
    if result["status"] == "duplicate":
        await matcher.finish(cute_reply(f"这条已经是语录 #{item['id']}。", "info"))
    await matcher.finish(cute_reply(f"已收录为语录 #{item['id']}。", "success"))


@quotes_del.handle()
async def handle_quotes_del(event: MessageEvent, matcher: Matcher, args: Message = CommandArg()) -> None:
    group_id = _group_id(event)
    if group_id is None:
        await matcher.finish(cute_reply("语录只在群里用。" + usage_del(), "usage"))
    quote_id = store.parse_quote_id(args.extract_plain_text())
    if quote_id is None:
        await matcher.finish(cute_reply(usage_del(), "usage"))
    try:
        item = store.get_quote(group_id, quote_id)
    except (OSError, ValueError, TypeError, OverflowError) as exc:
        await _storage_error(matcher, exc)
        return
    if item is None:
        await matcher.finish(cute_reply(f"没有编号 {quote_id} 的语录。发 /语录 看看。", "empty"))
    if not store.can_delete(item, user_id=int(event.user_id), role=_role(event)):
        await matcher.finish(cute_reply("只能删自己收录或自己说的；群管理可删任意一条。", "error"))
    try:
        store.delete_quote(group_id, quote_id)
    except (OSError, ValueError, TypeError, OverflowError) as exc:
        await _storage_error(matcher, exc)
        return
    await matcher.finish(cute_reply(f"已删语录 #{quote_id}。", "success"))
