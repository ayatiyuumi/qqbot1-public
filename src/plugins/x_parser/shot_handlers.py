"""/搜X：附图或引用截图后查找原帖。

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
from src.bot_core.share_preview import download_images, setting
from src.proxy_access import first_available_proxy

from . import shot

shot_cmd = on_command("搜X", aliases={"原帖", "截图搜x"}, priority=5, block=True)


@shot_cmd.handle()
async def handle_shot(bot: Bot, event: MessageEvent, matcher: Matcher):
    """取附图或引用图，走截图漏斗，成功时带第一条配图回复。"""
    seg = shot.image_segment(event)
    if seg is None:
        await matcher.finish(cute_reply(shot.NO_IMAGE_HINT, "usage"))

    await matcher.send(cute_reply(shot.WAITING, "waiting"))
    try:
        data = await shot.get_image_bytes(bot, seg)
        result = await shot.find_posts(data)
    except ValueError as exc:
        health.record("x_parser", "search", ok=False, error=exc)
        await matcher.finish(cute_reply(str(exc), "error"))
    except Exception as exc:
        logger.warning(f"[x-shot] 搜原帖失败：{exc!r}")
        health.record("x_parser", "search", ok=False, error=exc)
        await matcher.finish(cute_reply(shot.FETCH_FAIL, "error"))

    health.record("x_parser", "search")
    images: list[bytes] = []
    if result.hits:
        try:
            images = await download_images(
                result.hits[0].data.get("images") or [],
                {"pbs.twimg.com", "video.twimg.com"},
                proxy=first_available_proxy(setting("X_PROXY")),
            )
        except Exception as exc:
            logger.info(f"[x-shot] 配图下载失败：{exc!r}")

    msg = Message()
    if isinstance(event, GroupMessageEvent):
        msg += MessageSegment.reply(event.message_id)
    for blob in images[:4]:
        msg += MessageSegment.image(blob)
    tone = "success" if result.hits else "empty"
    msg += MessageSegment.text(cute_reply(shot.format_result(result), tone))
    await matcher.finish(msg)
