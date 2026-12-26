"""仅维护者本人在私聊中可用的收藏箱。"""

import asyncio
from pathlib import Path
import sqlite3

from nonebot import on_command
from nonebot.adapters.onebot.v11 import Bot, Message, MessageEvent, MessageSegment, PrivateMessageEvent
from nonebot.matcher import Matcher
from nonebot.params import CommandArg
from nonebot.rule import Rule

from src.bot_core.chatgpt_plus import configured_owner
from src.bot_core.command_args import record_number
from src.bot_core.interaction_text import literal_message

from .capture import CaptureError, capture
from .store import Bookmark, BookmarkStore


_STORE = BookmarkStore(Path(__file__).resolve().parents[3] / "data" / "private_bookmarks.sqlite3")
_RESULT_LIMIT = 6


def _private_owner(event: MessageEvent) -> bool:
    return isinstance(event, PrivateMessageEvent) and str(event.user_id) == configured_owner()


save_cmd = on_command("收", aliases={"收藏"}, rule=Rule(_private_owner), priority=5, block=True,
                      force_whitespace=True)
find_cmd = on_command("找", aliases={"找收藏"}, rule=Rule(_private_owner), priority=5, block=True,
                      force_whitespace=True)


def _summary(item: Bookmark) -> str:
    excerpt = " ".join((item.note or item.text).split())
    label = excerpt[:86].rstrip() + ("…" if len(excerpt) > 86 else "")
    picture = f"［{item.image_count} 张图］" if item.image_count else ""
    return f"#{item.id}  {label}{picture}"


async def _deliver(matcher: Matcher, item: Bookmark) -> None:
    heading = f"收藏 #{item.id}"
    if item.note:
        heading += f" · {item.note}"
    text = "\n".join(line for line in (heading, item.text) if line)
    for start in range(0, len(text), 3400):
        await matcher.send(literal_message(text[start:start + 3400]))
    for image in item.images:
        try:
            await matcher.send(MessageSegment.image(image))
        except Exception:
            await matcher.finish(literal_message(f"有图片暂时没发出来，可以用 /找 #{item.id} 重试。"))
    await matcher.finish()


@save_cmd.handle()
async def save_bookmark(bot: Bot, event: PrivateMessageEvent, matcher: Matcher,
                        args: Message = CommandArg()) -> None:
    reply = event.reply
    if reply is None:
        message = args
        note = ""
    else:
        # 引用消息是收藏正文。命令文字作备注，本条附图也可以一起保存。
        message = reply.message + Message(segment for segment in args if segment.type == "image")
        note = args.extract_plain_text().strip()
    if len(note) > 120:
        await matcher.finish(literal_message("备注最多 120 字。"))
    try:
        async with asyncio.timeout(35):
            text, images = await capture(bot, message)
        entry_id = await asyncio.to_thread(
            _STORE.save, str(event.self_id), str(event.user_id), str(event.message_id), note, text, images
        )
    except CaptureError as error:
        await matcher.finish(literal_message(str(error)))
    except TimeoutError:
        await matcher.finish(literal_message("读取收藏内容超时，请重新发图或分几条收藏。"))
    except (OSError, sqlite3.Error):
        await matcher.finish(literal_message("收藏箱暂时打不开，请稍后再试。"))
    await matcher.finish(literal_message(f"已收藏 #{entry_id}。用 /找 #{entry_id} 可以取回。"))


@find_cmd.handle()
async def find_bookmark(event: PrivateMessageEvent, matcher: Matcher,
                        args: Message = CommandArg()) -> None:
    query = args.extract_plain_text().strip()
    if len(query) > 120:
        await matcher.finish(literal_message("搜索词最多 120 字。"))
    scope = (str(event.self_id), str(event.user_id))
    entry = None
    try:
        if query.startswith(("#", "＃")):
            number = record_number(query)
            if number is None or number > 2**63 - 1:
                await matcher.finish(literal_message("按编号查找的写法是 /找 #12。"))
                return
            entry = await asyncio.to_thread(_STORE.get, *scope, number)
            if entry is None:
                await matcher.finish(literal_message("找不到这个收藏编号。"))
        else:
            results = await asyncio.to_thread(_STORE.search, *scope, query, limit=_RESULT_LIMIT + 1)
            if not results:
                await matcher.finish(literal_message("没有找到收藏。" if query else "收藏箱还没有内容。"))
            if query and len(results) == 1:
                entry = await asyncio.to_thread(_STORE.get, *scope, results[0].id)
            else:
                heading = "匹配的收藏" if query else "最近的收藏"
                if len(results) > _RESULT_LIMIT:
                    heading += f"（列出最新 {_RESULT_LIMIT} 条）"
                lines = [heading, *(_summary(item) for item in results[:_RESULT_LIMIT]),
                         "回复 /找 #编号 可取回原内容。"]
                await matcher.finish(literal_message("\n".join(lines)))
    except (OSError, sqlite3.Error):
        await matcher.finish(literal_message("收藏箱暂时打不开，请稍后再试。"))
    if entry is None:
        await matcher.finish(literal_message("这条收藏暂时无法读取。"))
    await _deliver(matcher, entry)
