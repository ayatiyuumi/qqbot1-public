"""bilibili_parser 的消息规则与响应器注册。

集中放：判断消息里是否含 B 站内容的规则函数，以及 on_message 响应器 + 主处理函数。

本插件的阅读主线：消息中的网址/卡片 → _find_message_refs → 按视频/动态/专栏/直播间/用户空间/活动页分别请求 → 整理文字和图片。
这里负责消息规则、响应器注册和 QQ 回复；抓取函数在同目录 parser.py。
装饰器在导入时完成注册，收到符合规则的消息后才执行业务函数。
"""

from src.bot_core.interaction_text import cute_reply

import httpx

from nonebot import on_message
from nonebot.adapters.onebot.v11 import Bot, Message, MessageEvent, MessageSegment
from nonebot.exception import FinishedException
from nonebot.log import logger
from nonebot.matcher import Matcher

from src.bot_core.share_preview import text_reply
from src.bot_core.parsed_share import deduplicate, prepare_result, mark_delivered, finish_result
from src.bot_core import content_summary
from . import config, parser


# 注册响应器 + 主处理函数

def _has_bilibili(event: MessageEvent) -> bool:
    """规则函数：直接发 B 站内容，或引用 B 站内容并明确要求解析。"""
    if config._DEBUG:
        segs = [seg.type for seg in event.get_message()]
        logger.info(f"[bilibili-debug] 收到消息类型: {segs!r}")

    _, refs = _message_and_refs(event)
    return bool(refs)


def _message_and_refs(event: MessageEvent) -> tuple[Message, list]:
    """链接和卡片资料始终取自同一条消息，当前消息优先。"""
    message = event.get_message()
    refs = parser._find_message_refs(message)
    reply = getattr(event, "reply", None)
    if not refs and reply is not None and config._REPLY_PARSE_INTENT_RE.search(event.get_plaintext()):
        message = reply.message
        refs = parser._find_message_refs(message)
    return message, refs


bilibili = on_message(rule=_has_bilibili, priority=10, block=True)


async def _fetch_reference(message: Message, kind: str, value: str) -> dict | None:
    """只在短链展开后选择接口。页面解析还要从原卡片补标题与描述。"""
    if kind == "url":
        kind, value = await parser._resolve_url(value)
    if kind in ("bvid", "aid"):
        return await parser._fetch_video(kind, value)
    if kind == "page":
        hint = parser._card_hints_from_message(message)
        return await parser._fetch_page(value, hint=hint)
    loaders = {
        "dynamic": parser._fetch_dynamic,
        "article": parser._fetch_article,
        "live": parser._fetch_live,
        "space": parser._fetch_space,
    }
    load = loaders.get(kind)
    return await load(value) if load is not None else None


async def _send_preview(event: MessageEvent, matcher: Matcher, result: dict) -> None:
    """B 站保留封面和简介同发。组合消息被拒绝时尝试纯文字。"""
    info = text_reply(event, parser._result_to_text(result))
    cover = await parser._download_cover(result.get("cover") or "")
    if cover:
        info += MessageSegment.image(cover)
    try:
        await finish_result(matcher, info)
    except FinishedException:
        raise
    except Exception:
        await matcher.finish(cute_reply("解析到了，但回复发不出去", "error"))


# 规则先收集当前消息或明确请求解析的引用，只处理本次确认的内容类型。
# 图文/专栏只发聊天记录；视频、直播间和用户空间发带封面的简介。聊天记录失败时退回简介。
# 成功发送后才通知共享去重层，不在收到链接时就把失败请求永久记成已处理。
@bilibili.handle()
@deduplicate("bilibili")
async def handle_bilibili(bot: Bot, event: MessageEvent, matcher: Matcher):
    message, refs = _message_and_refs(event)
    if not refs:
        return await matcher.finish(cute_reply("没有找到可解析的 B 站链接", "empty"))
    try:
        result = await _fetch_reference(message, *refs[0])
    except httpx.HTTPError as exc:
        logger.warning(f"[bilibili] 请求失败：{type(exc).__name__}")
        return await matcher.finish(cute_reply("暂时无法读取 B 站内容，请稍后重试。", "error"))
    except parser.BilibiliError as exc:
        return await matcher.finish(cute_reply(str(exc), "error"))
    except (ValueError, TypeError, AttributeError, KeyError, IndexError, OverflowError, httpx.InvalidURL) as exc:
        logger.warning(f"[bilibili] 返回内容异常：{type(exc).__name__}")
        return await matcher.finish(cute_reply("B 站返回的内容暂时无法解析，请稍后重试。", "error"))
    if result is None:
        return await matcher.finish(cute_reply("暂不支持解析这种链接", "warning"))

    prepare_result("bilibili", result)
    is_article = result["label"] in ("B站图文动态", "B站专栏")
    await content_summary.update_article_summary(
        result, config, platform=result["label"], log_tag="bilibili",
        eligible=is_article, timeout=8,
    )
    # 图文动态 / 专栏：只发聊天记录（完整正文和上限内的配图），不再另发简介。
    if is_article:
        try:
            sent = await parser._send_forward(bot, event, result)
        except Exception as exc:  # noqa: BLE001 —— 聊天记录失败时改发简介
            logger.warning(f"[bilibili] 发送聊天记录失败：{type(exc).__name__}")
            sent = False
        if sent:
            mark_delivered()
            return await matcher.finish()
    await _send_preview(event, matcher, result)
