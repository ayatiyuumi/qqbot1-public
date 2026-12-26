"""xiaoheihe_parser 的消息规则与响应器注册。

集中放：判断消息里是否含小黑盒内容的规则函数，以及 on_message 响应器 + 主处理函数。

本插件的阅读主线：帖子分享/卡片 → 识别帖子编号 → 带签名请求 → 清理正文与图片 → 信息卡片及合并转发。
这里负责消息规则、响应器注册和 QQ 回复；抓取函数在同目录 parser.py。
装饰器在导入时完成注册，收到符合规则的消息后才执行业务函数。
"""

from src.bot_core.interaction_text import cute_reply

import httpx

from nonebot import on_message
from nonebot.adapters.onebot.v11 import Bot, MessageEvent
from nonebot.log import logger
from nonebot.matcher import Matcher

from src.bot_core.share_card import first_reference
from src.bot_core.parsed_share import (
    deduplicate,
    prepare_result,
    finish_preview,
    mark_delivered,
)
from src.bot_core import content_summary
from . import config, parser


# 注册响应器 + 主处理函数

def _has_xiaoheihe(event: MessageEvent) -> bool:
    """规则函数：消息里是否出现了小黑盒帖子相关内容。"""
    if config._DEBUG:
        segs = [seg.type for seg in event.get_message()]
        logger.info(f"[xiaoheihe-debug] 收到消息类型: {segs!r}")

    for url in parser._iter_card_urls(event):
        if parser._looks_xiaoheihe(url):
            return True
    for text in parser._iter_text_values(event):
        if parser._looks_xiaoheihe(text):
            return True
    return False


xiaoheihe = on_message(rule=_has_xiaoheihe, priority=10, block=True)


@xiaoheihe.handle()
@deduplicate("xiaoheihe")
async def handle_xiaoheihe(bot: Bot, event: MessageEvent, matcher: Matcher):
    ref = first_reference(
        parser._iter_card_urls(event), parser._iter_text_values(event),
        lambda url: ("url", url) if parser._looks_xiaoheihe(url) else None,
        parser._find_refs,
    )
    if ref is None:
        return await matcher.finish(cute_reply("没有找到可解析的小黑盒链接", "empty"))

    kind, value = ref
    try:
        if kind == "url":
            kind, value = await parser._resolve_url(value)
        if kind != "link_id":
            return await matcher.finish(cute_reply("暂不支持解析这种小黑盒链接", "warning"))
        result = await parser._fetch_post(value)
    except httpx.HTTPError as exc:
        logger.warning(f"[xiaoheihe] 请求失败：{type(exc).__name__}")
        return await matcher.finish(cute_reply("暂时无法读取小黑盒帖子，请稍后重试。", "error"))
    except ValueError as exc:
        return await matcher.finish(cute_reply(str(exc), "error"))

    prepare_result("xiaoheihe", result)
    has_images = bool(result.get("images"))
    has_video = parser._has_video(result)
    video_only = not has_images and has_video
    await content_summary.update_article_summary(
        result, config, platform="小黑盒", log_tag="xiaoheihe",
        eligible=not has_video, body_field="desc",
    )
    # 带图的帖子只发聊天记录。没有配图的视频帖发带封面的简介。
    if not video_only:
        try:
            sent = await parser._send_forward(bot, event, result)
        except Exception as exc:  # noqa: BLE001 —— 聊天记录失败时改发简介
            logger.warning(f"[xiaoheihe] 发送聊天记录失败：{type(exc).__name__}")
            sent = False
        if sent:
            mark_delivered()
            return await matcher.finish()

    await finish_preview(
        matcher, event, parser._result_to_text(result), [result.get("cover") or ""], parser._download_image,
    )
