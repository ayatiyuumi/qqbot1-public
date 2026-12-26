"""xiaohongshu_parser 的消息规则与响应器注册。

集中放：判断消息里是否含小红书内容的规则函数，以及 on_message 响应器 + 主处理函数。

本插件的阅读主线：分享网址/卡片 → 短链与访问参数 → 网页初始状态 → JSON-LD/元标签回退 → 笔记预览。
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

def _has_xiaohongshu(event: MessageEvent) -> bool:
    """规则函数：消息里是否出现了小红书相关内容。

    只有返回 True 时响应器才会真正执行，普通消息直接跳过，不影响 AI 聊天等其它插件。
    """
    if config._DEBUG:
        segs = [seg.type for seg in event.get_message()]
        logger.info(f"[xhs-debug] 收到消息类型: {segs!r}")

    # 1) 小程序卡片里专门提取出来的跳转链接
    for url in parser._iter_card_urls(event):
        if parser._is_xhs_url(url):
            return True

    # 2) 所有文本（含卡片 JSON 字符串）里的小红书链接
    for text in parser._iter_text_values(event):
        if parser._looks_xiaohongshu(text):
            return True
    return False


# on_message：任何消息都会先进过这里，由 rule=_has_xiaohongshu 判断是否含小红书内容。
# priority=10：比 AI 自然对话（priority 20）更早执行（数字越小越先）。
# block=True：一旦本插件处理完，就拦住后续更低的响应器（避免 AI 又回一遍）。
xiaohongshu = on_message(rule=_has_xiaohongshu, priority=10, block=True)


def _first_url(event: MessageEvent) -> str | None:
    """沿用本平台的卡片判断和文字提取规则，找到第一条即可停止。"""
    def from_card(raw: str) -> str | None:
        url = parser._clean_url(raw)
        return url if parser._is_xhs_url(url) else None

    return first_reference(parser._iter_card_urls(event), parser._iter_text_values(event), from_card, parser._find_urls)


@xiaohongshu.handle()
@deduplicate("xiaohongshu")
async def handle_xiaohongshu(event: MessageEvent, matcher: Matcher, bot: Bot):
    url = _first_url(event)
    if not url:
        return await matcher.finish(cute_reply("没有找到可解析的小红书链接", "empty"))

    try:
        info = await parser._fetch_note(url)
    except httpx.HTTPError as exc:
        logger.warning(f"[xiaohongshu] 请求失败：{type(exc).__name__}")
        return await matcher.finish(cute_reply("暂时无法读取小红书页面，请稍后重试。", "error"))
    except ValueError as exc:
        return await matcher.finish(cute_reply(str(exc), "error"))

    prepare_result("xiaohongshu", info)
    is_article = parser._fmt_type(info.get("type")) == "图文"
    await content_summary.update_article_summary(
        info, config, platform="小红书", log_tag="xiaohongshu", eligible=is_article,
    )
    # 图文只发聊天记录。视频只发带封面的简介。
    if is_article:
        if await parser._send_forward(bot, event, info):
            mark_delivered()
            return await matcher.finish()

    urls = (info.get("images") or [])[:1]
    await finish_preview(matcher, event, parser._format_info(info), urls, parser._download_image)
