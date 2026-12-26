"""pixiv_parser 的消息规则与自动回复处理。

_has_pixiv 是轻量触发规则，只有命中才请求作品详情；每条消息只处理第一件作品。
共享 deduplicate 装饰器管理分享去重，prepare_result 注册统一解析结果，mark_delivered
在信息成功发送后标记已投递。图集发送复用 parser.py，导入本模块会注册自动响应器。
"""

from src.bot_core.interaction_text import cute_reply

import httpx
from nonebot import on_message
from nonebot.adapters.onebot.v11 import (
    Bot,
    GroupMessageEvent,
    Message,
    MessageEvent,
    MessageSegment,
)
from nonebot.matcher import Matcher

from src.bot_core.parsed_share import deduplicate, mark_delivered, prepare_result
from . import parser


def _has_pixiv(event: MessageEvent) -> bool:
    """只有消息中出现 Pixiv 域名和有效作品链接时才触发。"""
    return any(
        parser.looks_like_pixiv(text) and parser.find_illust_ids(text)
        for text in parser.iter_text_values(event)
    )


# priority=10：先于 AI 自然对话处理链接；block=True：避免 AI 再回复一次链接内容。
pixiv = on_message(rule=_has_pixiv, priority=10, block=True)


@pixiv.handle()
@deduplicate("pixiv")
async def handle_pixiv(event: MessageEvent, matcher: Matcher, bot: Bot):
    """解析一条消息中的第一件 Pixiv 作品。"""
    illust_ids = []
    for text in parser.iter_text_values(event):
        for illust_id in parser.find_illust_ids(text):
            if illust_id not in illust_ids:
                illust_ids.append(illust_id)

    if not illust_ids:
        await matcher.finish()

    # 一次只处理第一条，防止一段消息含很多链接时刷屏。
    illust_id = illust_ids[0]

    try:
        info = await parser.fetch_illust(illust_id)
    except httpx.HTTPError:
        await matcher.finish(cute_reply("暂时无法访问 Pixiv，请稍后重试或打开原链接。", "error"))
    except ValueError as exc:
        await matcher.finish(cute_reply(str(exc), "warning"))

    prepare_result("pixiv", info, f"https://www.pixiv.net/artworks/{illust_id}")

    # 图集只发聊天记录。图片下不来时再发文字卡片。
    if await parser.send_forward(bot, event, info):
        mark_delivered()
        await matcher.finish()

    message = Message()
    if isinstance(event, GroupMessageEvent):
        message += MessageSegment.reply(event.message_id)
    message += MessageSegment.text(parser.format_info(info))
    await matcher.send(message)
    mark_delivered()
    await matcher.finish()
