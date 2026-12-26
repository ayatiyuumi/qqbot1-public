"""QQ 帮助菜单的文字选项、图片渲染和逐页发送。只接收经过权限筛选的菜单。"""

import asyncio
from collections.abc import Callable

from nonebot.adapters.onebot.v11 import Message, MessageSegment
from nonebot.log import logger
from nonebot.matcher import Matcher

from src.bot_core.help_image import HelpImagePage
from src.bot_core.help_menu import HelpMenu
from src.command_catalog import split_help_text


# Pillow 在后台线程绘图，同时最多处理两个菜单。
_render_slots = asyncio.Semaphore(2)


def parse_query(raw: str) -> tuple[str, bool]:
    """末尾加“文字”切换成可复制的文字；其余参数仍是插件名/分类。"""
    words = raw.split()
    text_only = bool(words and words[-1].casefold() in {"文字", "text", "--text"})
    if text_only:
        words.pop()
    return " ".join(words), text_only


async def _send_text(matcher: Matcher, text: str) -> None:
    """即使示例含有 CQ 码，也只发送可复制的文字。"""
    for chunk in split_help_text(text):
        await matcher.send(Message(MessageSegment.text(chunk)))


async def send(
    matcher: Matcher,
    text: str,
    *,
    title: str,
    text_only: bool,
    menu: HelpMenu | None,
    render: Callable[..., list[HelpImagePage]],
) -> None:
    """绘图失败或无页时发完整文字。单页发送失败时只补该页，再继续后面的图片。"""
    pages = []
    if not text_only:
        try:
            async with _render_slots:
                options = {"menu": menu} if menu is not None else {}
                pages = await asyncio.to_thread(render, text, title=title, **options)
        except Exception as exc:
            logger.warning(f"[帮助菜单] 图片渲染失败，回退文字：{type(exc).__name__}")
    if not pages:
        await _send_text(matcher, text)
        return

    for page in pages:
        try:
            await matcher.send(Message(MessageSegment.image(page.image)))
        except Exception as exc:
            logger.warning(f"[帮助菜单] 图片发送失败，当前页回退文字：{type(exc).__name__}")
            await _send_text(matcher, page.fallback_text or page.text)
