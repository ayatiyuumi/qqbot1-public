"""xianyu_parser 的消息规则与响应器注册。

集中放：判断消息里是否含闲鱼内容的规则函数，以及 on_message 响应器 + 主处理函数。

本插件的阅读主线：分享短链/商品页 → 还原 itemId → 闲鱼 H5 接口 → 商品预览。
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
from . import config, parser


# 注册响应器 + 主处理函数

def _has_xianyu(event: MessageEvent) -> bool:
    """规则函数：消息里是否出现了闲鱼商品相关内容。

    只有返回 True 时响应器才会真正执行，普通消息直接跳过，不影响 AI 聊天等其它插件。
    淘宝短链必须同时带「闲鱼」字样，避免把淘宝/天猫分享误当成闲鱼。
    """
    if config._DEBUG:
        segs = [seg.type for seg in event.get_message()]
        logger.info(f"[xianyu-debug] 收到消息类型: {segs!r}")

    texts = list(parser._iter_text_values(event))
    joined = "\n".join(texts)
    keyword = parser._has_xianyu_keyword(joined)

    for url in parser._iter_card_urls(event):
        if parser._is_direct_item_url(url):
            return True
        if parser._is_tb_short_url(url) and keyword:
            return True

    for text in texts:
        if parser._looks_xianyu(text):
            return True
    return False


# on_message：任何消息都会先进过这里，由 rule=_has_xianyu 判断是否含闲鱼内容。
# priority=10：比 AI 自然对话（priority 20）更早执行（数字越小越先）。
# block=True：一旦本插件处理完，就拦住后续更低的响应器（避免 AI 又回一遍）。
xianyu = on_message(rule=_has_xianyu, priority=10, block=True)


def _first_url(event: MessageEvent) -> str | None:
    """沿用本平台的卡片判断和文字提取规则，找到第一条即可停止。"""
    texts = list(parser._iter_text_values(event))
    keyword = parser._has_xianyu_keyword("\n".join(texts))

    def from_card(raw: str) -> str | None:
        url = parser._clean_url(raw)
        if parser._is_direct_item_url(url) or (keyword and parser._is_tb_short_url(url)):
            return url
        return None

    return first_reference(parser._iter_card_urls(event), texts, from_card, parser._find_urls)


@xianyu.handle()
@deduplicate("xianyu")
async def handle_xianyu(event: MessageEvent, matcher: Matcher, bot: Bot):
    url = _first_url(event)
    if not url:
        return await matcher.finish(cute_reply("没有找到可解析的闲鱼链接", "empty"))

    try:
        info = await parser._fetch_item(url)
    except httpx.HTTPError as exc:
        logger.warning(f"[xianyu] 请求失败：{type(exc).__name__}")
        return await matcher.finish(cute_reply("暂时无法读取闲鱼页面，请稍后重试。", "error"))
    except ValueError as exc:
        return await matcher.finish(cute_reply(str(exc), "error"))

    prepare_result("xianyu", info)
    # 商品图文只发聊天记录。发不出去时再退回带商品图的简介。
    if await parser._send_forward(bot, event, info):
        mark_delivered()
        return await matcher.finish()

    urls = (info.get("images") or [])[:config._MAX_IMAGES]
    await finish_preview(matcher, event, parser._format_info(info), urls, parser._download_image)
