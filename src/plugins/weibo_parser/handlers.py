"""微博单条内容自动响应。

从消息识别微博分享，交给 parser.py 获取内容，再尝试附图。
文字与图片分别处理；图片失败不会让已经取得的正文消失。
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


def _has_weibo(event: MessageEvent) -> bool:
    return find_share(event.get_message(), parser.classify) is not None


weibo = on_message(rule=_has_weibo, priority=10, block=True)


@weibo.handle()
@deduplicate("weibo")
async def handle_weibo(event: MessageEvent, matcher: Matcher):
    share = find_share(event.get_message(), parser.classify)
    if share is None:
        return
    try:
        data = await parser.fetch_post(share)
    except (httpx.HTTPError, ValueError) as exc:
        logger.info(f"[weibo_parser] {type(exc).__name__}")
        await matcher.finish(cute_reply("暂时无法取得这条微博的内容，可打开原链接查看", "error"))
    prepare_result("weibo", data, share.url)
    await content_summary.update_article_summary(
        data, parser, platform="微博", log_tag="weibo",
        eligible=not parser._contains_video(data), include_title=False,
    )
    images = await download_images(data.get("images") or [], parser._IMAGE_HOSTS)
    await finish_text_then_images(matcher, await make_reply(event, parser.format_post(share, data), []), images)
