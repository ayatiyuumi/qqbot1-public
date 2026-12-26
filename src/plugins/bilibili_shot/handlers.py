"""/搜B站：附图或引用截图后查找原视频。

只在用户发命令时运行。没有图就提示用法，不进入补图等待，也不旁听普通群图。
"""

from src.bot_core.interaction_text import cute_reply

from nonebot import on_command
from nonebot.adapters.onebot.v11 import (
    Bot,
    GroupMessageEvent,
    Message,
    MessageEvent,
    MessageSegment,
)
from nonebot.log import logger
from nonebot.matcher import Matcher

from src.bot_core import health
from src.plugins.bilibili_parser import parser as bili_parser

from . import config, image, pipeline

shot = on_command("搜B站", aliases={"原视频", "截图搜b站"}, priority=5, block=True)


@shot.handle()
async def handle_shot(bot: Bot, event: MessageEvent, matcher: Matcher):
    """取附图或引用图，走截图漏斗，成功时带第一条封面回复。"""
    seg = image.image_segment(event)
    if seg is None:
        await matcher.finish(cute_reply(config.NO_IMAGE_HINT, "usage"))

    await matcher.send(cute_reply(config.WAITING, "waiting"))
    try:
        data = await image.get_image_bytes(bot, seg)
        result = await pipeline.find_videos(data)
    except ValueError as exc:
        health.record("bilibili_shot", "search", ok=False, error=exc)
        await matcher.finish(cute_reply(str(exc), "error"))
    except Exception as exc:
        logger.warning(f"[bilibili-shot] 搜原视频失败：{exc!r}")
        health.record("bilibili_shot", "search", ok=False, error=exc)
        await matcher.finish(cute_reply(config.FETCH_FAIL, "error"))

    health.record("bilibili_shot", "search")
    cover = None
    if result.hits and result.hits[0].cover:
        try:
            cover = await bili_parser._download_cover(result.hits[0].cover)
        except Exception as exc:
            logger.info(f"[bilibili-shot] 封面下载失败：{exc!r}")

    msg = Message()
    if isinstance(event, GroupMessageEvent):
        msg += MessageSegment.reply(event.message_id)
    tone = "success" if result.hits else "empty"
    msg += MessageSegment.text(cute_reply(pipeline.format_result(result), tone))
    await matcher.send(msg)
    if cover:
        try:
            await matcher.send(MessageSegment.image(cover))
        except Exception as exc:
            logger.warning(f"[bilibili-shot] 封面未能单独发出：{exc!r}")
    await matcher.finish()
