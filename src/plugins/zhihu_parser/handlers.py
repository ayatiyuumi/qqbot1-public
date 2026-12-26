"""知乎问题、回答、文章链接自动响应。

从消息识别知乎问题、回答或文章，交给 parser.py 取内容并组织预览。
这里负责事件和 QQ 回复，网页字段与回退来源在 parser.py。
"""

from src.bot_core.interaction_text import cute_reply

import httpx
from nonebot import on_message
from nonebot.adapters.onebot.v11 import MessageEvent
from nonebot.log import logger
from nonebot.matcher import Matcher

from src.bot_core.share_preview import download_images, find_share, make_reply
from src.bot_core.parsed_share import deduplicate, prepare_result, finish_text_then_images
from src.bot_core import content_summary
from . import parser


def _has_zhihu(event: MessageEvent) -> bool:
    return find_share(event.get_message(), parser.classify) is not None


zhihu = on_message(rule=_has_zhihu, priority=10, block=True)


@zhihu.handle()
@deduplicate("zhihu")
async def handle_zhihu(event: MessageEvent, matcher: Matcher):
    share = find_share(event.get_message(), parser.classify)
    if share is None:
        return
    try:
        data = await parser.fetch_content(share)
    except (httpx.HTTPError, ValueError) as exc:
        logger.info(f"[zhihu_parser] {type(exc).__name__}")
        await matcher.finish(cute_reply("暂时无法取得这条知乎内容，可打开原链接查看", "error"))
    prepare_result("zhihu", data, share.url)
    await content_summary.update_article_summary(
        data, parser, platform="知乎", log_tag="zhihu",
    )
    images = await download_images(data.get("images") or [], parser._IMAGE_HOSTS)
    await finish_text_then_images(matcher, await make_reply(event, parser.format_content(share, data), []), images)
