"""群聊、私聊中的北邮人论坛链接自动响应，无需 @。

主线：从消息找到论坛分享 → 取得首篇内容 → 下载可访问图片 → 组合回复。
域名、登录页和附件处理由 parser.py 负责；自动响应器由本模块注册。
"""

from src.bot_core.interaction_text import cute_reply

import httpx
from nonebot import on_message
from nonebot.adapters.onebot.v11 import MessageEvent
from nonebot.log import logger
from nonebot.matcher import Matcher

from src.bot_core.share_preview import find_share, make_reply
from src.bot_core.parsed_share import deduplicate, prepare_result, finish_text_then_images
from . import parser


def _has_byr(event: MessageEvent) -> bool:
    return find_share(event.get_message(), parser.classify) is not None


# 与其他链接解析器使用相同优先级；群开关和安静模式由共享预处理器检查。
byr = on_message(rule=_has_byr, priority=10, block=True)


@byr.handle()
@deduplicate("byr")
async def handle_byr(event: MessageEvent, matcher: Matcher):
    share = find_share(event.get_message(), parser.classify)
    if share is None:
        return
    try:
        data = await parser.fetch_article(share)
    except ValueError as exc:
        await matcher.finish(await make_reply(event, cute_reply(f"【北邮人论坛】\n{exc}\n{parser.article_url(share)}", "error"), []))
        return
    except httpx.HTTPError as exc:
        # 只记录异常类型，不记录请求头、Cookie 或论坛响应内容。
        logger.info(f"[byr_parser] 网络请求失败：{type(exc).__name__}")
        await matcher.finish(await make_reply(event, cute_reply(f"北邮人论坛暂时连接失败，请稍后重试。\n{parser.article_url(share)}", "error"), []))
        return
    prepare_result("byr", data, parser.article_url(share))
    images = await parser.download_images(data.get("images") or [], parser.article_url(share))
    await finish_text_then_images(matcher, await make_reply(event, parser.format_article(share, data), []), images)
