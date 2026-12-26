"""收到支持的 QQ 视频分享时，只回复简介文字。

这里只连接消息事件与解析函数：规则确认分享 → 请求简介 → 纯文字回复。
导入模块会注册自动响应器；具体网站识别与回退逻辑在 parser.py。
"""

import httpx
from nonebot import on_message
from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message, MessageEvent, MessageSegment
from nonebot.log import logger
from nonebot.matcher import Matcher

from src.bot_core.parsed_share import deduplicate, prepare_result, mark_delivered
from src.command_catalog import split_help_text
from . import parser


def _has_video_share(event: MessageEvent) -> bool:
    return parser.find_share(event.get_message()) is not None


def description_messages(text: str, *, reply_to: object | None = None) -> list[Message]:
    """长简介拆成多条。回复引用只放在第一条，正文里的 [CQ:...] 仍是文字。"""
    messages = []
    for index, part in enumerate(split_help_text(text)):
        message = Message()
        if index == 0 and reply_to is not None:
            message += MessageSegment.reply(reply_to)
        message += MessageSegment.text(part)
        messages.append(message)
    return messages


# 与其它链接解析器同级，先于自然对话执行。
video_description = on_message(rule=_has_video_share, priority=10, block=True)


@video_description.handle()
@deduplicate("video_description")
async def handle_video_description(event: MessageEvent, matcher: Matcher):
    share = parser.find_share(event.get_message())
    if share is None:
        return

    # 页面能提供较完整的作品简介时优先使用；请求失败则保留卡片简介。
    description = ""
    try:
        description = await parser.fetch_public_description(share.url)
    except (httpx.HTTPError, UnicodeError, ValueError) as exc:
        logger.debug(f"[video_description_parser] 公开页面不可访问：{type(exc).__name__}")
    description = description or share.card_description

    prepare_result("video_description", {"url": share.url, "description": description})
    reply_to = event.message_id if isinstance(event, GroupMessageEvent) else None
    messages = description_messages(parser.format_reply(description), reply_to=reply_to)
    await matcher.send(messages[0])
    mark_delivered()
    for message in messages[1:]:
        try:
            await matcher.send(message)
        except Exception as exc:
            logger.warning(f"[video_description_parser] 后续简介未能发出：{exc}")
            break
    await matcher.finish()
