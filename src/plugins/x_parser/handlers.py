"""X 链接自动响应；优先于普通 AI 对话。

从群/私聊消息识别单帖分享，交给 parser.py 获取文字，再尝试附图。
导入时注册响应器；deduplicate 在同一会话内避免成功分享重复回复。
"""

from src.bot_core.interaction_text import cute_reply

import httpx
from nonebot import on_message
from nonebot.adapters.onebot.v11 import MessageEvent
from nonebot.log import logger
from nonebot.matcher import Matcher

from src.bot_core.share_preview import download_images, find_share, make_reply, setting
from src.bot_core.parsed_share import deduplicate, prepare_result, finish_text_then_images
from src.proxy_access import first_available_proxy
from . import parser


def _has_x_post(event: MessageEvent) -> bool:
    return find_share(event.get_message(), parser.classify) is not None


x_post = on_message(rule=_has_x_post, priority=10, block=True)


@x_post.handle()
@deduplicate("x")
async def handle_x_post(event: MessageEvent, matcher: Matcher):
    share = find_share(event.get_message(), parser.classify)
    if share is None:
        return
    try:
        data = await parser.fetch_post(share)
    except (httpx.HTTPError, ValueError) as exc:
        logger.info(f"[x_parser] {type(exc).__name__}")
        await matcher.finish(cute_reply("暂时无法取得这条 X 帖子的内容，可打开原链接查看", "error"))
    prepare_result("x", data, share.url)
    images = await download_images(
        data.get("images") or [],
        {"pbs.twimg.com", "video.twimg.com"},
        proxy=first_available_proxy(setting("X_PROXY")),
    )
    await finish_text_then_images(matcher, await make_reply(event, parser.format_post(share, data), []), images)
