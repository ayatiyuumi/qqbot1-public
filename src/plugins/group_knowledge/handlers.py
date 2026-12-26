"""group_knowledge 的命令注册与主逻辑。

集中放：/记住、/忘记、/群记忆、/查 四个命令，以及自然语言"记住…"监听。

本插件主线：记住/查询/忘记命令 → 按群或私聊确定范围 → 读写知识记录 → 整理搜索结果。
先读 handle_ 开头的四个命令入口，再看文件后部“记住，内容”的自然语言规则和处理函数。
导入时登记响应器，收到匹配消息时才读写知识；本模块没有后台循环或长期任务。
"""

from src.bot_core.interaction_text import Tone, cute_reply, literal_message

import re
from datetime import datetime

from nonebot import on_command, on_message
from nonebot.adapters.onebot.v11 import (
    Bot,
    Message,
    MessageEvent,
    MessageSegment,
)
from nonebot.log import logger
from nonebot.matcher import Matcher
from nonebot.params import CommandArg

from src.bot_core.command_args import record_number
from src.community_plugins import local_command_boundary
from src.bot_core.beijing_time import BEIJING as _TZ
from src.bot_core.qq_mentions import addressed_to_bot

from . import config
from .notice import build_knowledge_page, pack_messages


# 工具函数

def _shown(body: str, tone: Tone):
    """带小回应，但整段是文字，不解析正文里的 CQ 码。"""
    return literal_message(cute_reply(body, tone))


async def _finish_pages(matcher: Matcher, pages: list[Message]) -> None:
    """长列表逐条发出。最后一条用 finish，结束这条命令。"""
    if not pages:
        await matcher.finish()
    for page in pages[:-1]:
        await matcher.send(page)
    await matcher.finish(pages[-1])


def _knowledge_content(text: str) -> tuple[str, list[str]]:
    """标签以独立的 # 开头，保留多行正文，不吞掉后续行。"""
    lines, tags = [], []
    for line in text.splitlines():
        words = []
        for word in line.split():
            if word.startswith(("#", "＃")):
                if len(word) > 1:
                    tags.append(word[1:])
            else:
                words.append(word)
        if words:
            lines.append(" ".join(words))
    return "\n".join(lines), tags


def _search_filters(text: str, *, allow_page: bool) -> tuple[int, str | None, list[str]]:
    """列表里只有第一个独立数字表示页码。/查 中的数字都作为关键词。"""
    page = 1
    words, tags = [], []
    for word in text.split():
        if allow_page and word.isdecimal() and len(word) <= 18:
            page = int(word)
            allow_page = False
        elif word.startswith(("#", "＃")) and len(word) > 1:
            tags.append(word[1:])
        else:
            words.append(word)
    return page, " ".join(words) or None, tags


async def _show_matches(
    matcher: Matcher, scope: str, query: str | None, tags: list[str], *, quick: bool, page: int = 1,
) -> None:
    entries = config.search_entries(scope, query=query, tags=tags)
    filters = " ".join(([query] if query else []) + [f"#{tag}" for tag in tags])
    if not entries:
        await matcher.finish(_shown(f"没有找到匹配「{filters[:200]}」的知识。", "empty"))
        return

    limit = 5 if quick else config.PAGE_SIZE
    rows, total = config.page_of(entries, page, limit)
    if not rows:
        await matcher.finish(_shown(f"匹配的知识共有 {total} 页，请填写 1～{total} 的页码。", "usage"))
        return
    header = f"找到 {len(entries)} 条知识"
    lines = [header + ("：" if quick else f"（第 {page}/{total} 页）：")]
    for entry in rows:
        lines.append(f"  #{entry['id']} {entry['content']}")
        labels = " ".join(f"#{tag}" for tag in (entry.get("tags") or []))
        if labels:
            lines.append(f"     标签：{labels}")
    if quick and total > 1:
        lines.append(f"…还有 {len(entries) - limit} 条，发送 /群记忆 1 {filters} 分页查看")
    elif not quick and total > 1:
        target = page + 1 if page < total else 1
        lines.append(f"发送 /群记忆 {target} {filters} 翻页")
    text = MessageSegment.text(cute_reply("\n".join(lines), "info"))
    await _finish_pages(matcher, pack_messages([text]))


def _fmt_ts(ts: float) -> str:
    """旧条目可能没有有效的创建时间。"""
    try:
        return datetime.fromtimestamp(ts, tz=_TZ).strftime("%Y-%m-%d %H:%M")
    except (ValueError, TypeError, OverflowError, OSError):
        return "时间未知"


# 命令一：/记住 —— 添加一条知识

remember = on_command("记住", aliases={"remember", "记下"}, priority=5, block=True)


@remember.handle()
async def handle_remember(
    event: MessageEvent,
    bot: Bot,
    matcher: Matcher,
    args: Message = CommandArg(),
):
    """手动添加一条知识：/记住 内容 [#标签1 #标签2]

    用法：
        /记住 服务器地址是 mc.example.com #服务器
        /记住 每周六晚上九点固定开黑 #开黑 #时间
    """
    text = args.extract_plain_text().strip()
    if not text:
        await matcher.finish(
            cute_reply("用法：/记住 内容 [#标签1 #标签2]\n"
            "例如：/记住 服务器地址是 mc.example.com #服务器\n"
            "      /记住 每周六晚上九点固定开黑 #开黑 #时间", "usage")
        )

    await _save_knowledge(event, matcher, text)


async def _save_knowledge(event: MessageEvent, matcher: Matcher, text: str) -> None:
    """命令和自然语言共用正文检查、保存和分页回复。"""
    content, tags = _knowledge_content(text)
    if not content:
        await matcher.finish(cute_reply("请填写要记住的内容，例如：/记住 服务器地址是 mc.example.com", "usage"))
        return

    scope = config._scope_from_event(event)
    try:
        entry = config.add_entry(scope, content, tags, str(event.user_id))
    except (OSError, ValueError) as exc:
        logger.warning(f"[group_knowledge] 添加失败：{type(exc).__name__}")
        await matcher.finish(cute_reply("知识没能保存，请稍后重试或联系管理员检查知识文件。", "error"))
        return

    lines = [f"已记住 #{entry['id']}", f"内容：{content}"]
    if tags:
        lines.append("标签：" + " ".join(f"#{tag}" for tag in tags))
    lines.append(f"发送 /群记忆 查看所有知识，/忘记 #{entry['id']} 删除")
    await _finish_pages(matcher, pack_messages([MessageSegment.text(cute_reply("\n".join(lines), "success"))]))


# 命令二：/忘记 —— 删除一条知识

forget = on_command("忘记", aliases={"forget", "删除知识"}, priority=5, block=True)


@forget.handle()
async def handle_forget(
    event: MessageEvent,
    bot: Bot,
    matcher: Matcher,
    args: Message = CommandArg(),
):
    """删除一条知识：/忘记 编号"""
    text = args.extract_plain_text().strip()
    if not text:
        await matcher.finish(cute_reply("用法：/忘记 编号\n编号见 /群记忆 列表。", "usage"))

    eid = record_number(text)
    if eid is None:
        await matcher.finish(cute_reply("请一次填写一个编号，例如 /忘记 #1。发送 /群记忆 查看编号。", "usage"))
        return

    try:
        removed = config.remove_entry(eid, config._scope_from_event(event))
    except (OSError, ValueError) as exc:
        logger.warning(f"[group_knowledge] 删除失败：{type(exc).__name__}")
        await matcher.finish(cute_reply("删除失败，原知识仍在。请稍后重试或联系管理员。", "error"))
        return
    if removed:
        await matcher.finish(cute_reply(f"已删除知识 #{eid}。", "success"))
    else:
        await matcher.finish(cute_reply(f"没找到知识 #{eid}，请用 /群记忆 确认编号。", "empty"))


# 命令三：/群记忆 —— 查看知识列表

list_knowledge = on_command("群记忆", aliases={"知识库", "knowledge", "记忆列表"}, priority=5, block=True)


@list_knowledge.handle()
async def handle_list_knowledge(
    event: MessageEvent,
    bot: Bot,
    matcher: Matcher,
    args: Message = CommandArg(),
):
    """查看知识列表：/群记忆 [页码] [关键词] [#标签]

    用法：
        /群记忆              第一页
        /群记忆 2            第二页
        /群记忆 服务器        搜索含"服务器"的知识
        /群记忆 #开黑         按标签筛选
    """
    text = args.extract_plain_text().strip()
    scope = config._scope_from_event(event)

    page, query, tags = _search_filters(text, allow_page=True)
    if query or tags:
        await _show_matches(matcher, scope, query, tags, quick=False, page=page)
        return

    # 分页列表
    entries, total_pages = config.list_entries(scope, page=page)
    if not 1 <= page <= total_pages:
        await matcher.finish(cute_reply(f"知识库共有 {total_pages} 页，请填写 1～{total_pages} 的页码。", "usage"))
        return
    if not entries:
        await matcher.finish(
            cute_reply("知识库还是空的。发送 /记住 内容 来添加第一条知识。\n"
            "例如：/记住 服务器地址是 mc.example.com #服务器", "empty")
        )

    rows = [
        {
            "id": entry["id"],
            "content": entry.get("content") or "",
            "tags": entry.get("tags") or [],
            "created_by": entry.get("created_by") or "",
            "created_text": _fmt_ts(entry["created_at"]) if entry.get("tags") and entry.get("created_at") else "",
        }
        for entry in entries
    ]
    sample = cute_reply(".", "info")
    suffix = sample[2:] if sample.startswith(".\n") else ""
    await _finish_pages(matcher, build_knowledge_page(
        rows, page=page, total_pages=total_pages, suffix=suffix,
    ))


# 命令四：/查 —— 快速查询知识

search_knowledge = on_command(
    "查", aliases={"searchk", "查知识", "问知识"}, rule=local_command_boundary(), priority=5, block=True,
)


@search_knowledge.handle()
async def handle_search_knowledge(
    event: MessageEvent,
    bot: Bot,
    matcher: Matcher,
    args: Message = CommandArg(),
):
    """快速查询知识：/查 关键词

    用法：
        /查 服务器    查找含"服务器"的知识
        /查 #开黑     按标签查找
    """
    text = args.extract_plain_text().strip()
    if not text:
        await matcher.finish(cute_reply("用法：/查 关键词\n例如：/查 服务器地址", "usage"))

    scope = config._scope_from_event(event)

    _, query, tags = _search_filters(text, allow_page=False)
    await _show_matches(matcher, scope, query, tags, quick=True)


# 自然语言监听："记住，xxx"（群聊 @ 机器人时）

async def _is_at_bot_or_private(event: MessageEvent) -> bool:
    return addressed_to_bot(event)


async def _is_remember_message(event: MessageEvent) -> bool:
    """只响应私聊或明确叫机器人的“记住，内容”，避免重复触发聊天。"""
    text = event.get_plaintext().strip()
    return bool(re.match(r"^记住(?:[，,]|\s)", text)) and await _is_at_bot_or_private(event)


natural_knowledge = on_message(rule=_is_remember_message, priority=10, block=True)


@natural_knowledge.handle()
async def handle_natural_knowledge(event: MessageEvent, bot: Bot, matcher: Matcher):
    """只去掉开头的“记住”和分隔符，保留后面所有行。"""
    text = re.sub(r"^记住(?:[，,]|\s)\s*", "", event.get_plaintext().strip(), count=1)
    await _save_knowledge(event, matcher, text)
