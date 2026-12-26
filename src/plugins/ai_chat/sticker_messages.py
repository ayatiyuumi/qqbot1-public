"""QQ 消息中的表情候选、引用图片、会话范围和图片发送回退。"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from nonebot.adapters.onebot.v11 import Bot, GroupMessageEvent, Message, MessageEvent, MessageSegment
from nonebot.log import logger

from . import config


def _sniff_ext(data: bytes) -> str:
    try:
        from PIL import Image
        from io import BytesIO

        fmt = (Image.open(BytesIO(data)).format or "").upper()
        return {
            "PNG": ".png",
            "JPEG": ".jpg",
            "JPG": ".jpg",
            "WEBP": ".webp",
            "GIF": ".gif",
        }.get(fmt, ".png")
    except Exception:
        return ".png"


def _seg_data(seg) -> dict:
    if isinstance(seg, dict):
        return seg.get("data") or {}
    return getattr(seg, "data", None) or {}


def _is_sticker_like_image(seg) -> bool:
    """优先认 NapCat/QQ 自定义表情（sub_type=1）；否则仅「纯图短消息」候选在外层判断。"""
    if getattr(seg, "type", None) != "image" and not (
        isinstance(seg, dict) and seg.get("type") == "image"
    ):
        return False
    data = _seg_data(seg)
    sub = data.get("sub_type", data.get("subtype"))
    if sub in (1, "1", 1.0):
        return True
    # 部分实现用 asface / emoji 标记
    if str(data.get("asface") or "").lower() in {"1", "true", "yes"}:
        return True
    return False


_STICKER_URL_RE = re.compile(
    r"(https?://|www\.|b23\.tv|t\.co/|xhslink|douyin\.com|xiaohongshu)",
    re.I,
)
_STICKER_SHARE_RE = re.compile(r"(分享了|的动态|的视频|的直播|点击查看|网页链接)")


def _message_is_sticker_candidate(event: MessageEvent) -> list[Any]:
    """返回值得入库的图片段列表；空表示不收。"""
    segs = list(event.get_message())
    image_segs = [s for s in segs if getattr(s, "type", "") == "image"]
    if not image_segs:
        return []

    stickerish = [s for s in image_segs if _is_sticker_like_image(s)]
    if stickerish:
        return stickerish[:3]

    # 无 sub_type 时只收「整条只有一张图、且没有文字」的斗图；带链接/分享文案的跳过。
    text = (event.get_plaintext() or "").strip()
    if text.startswith("/"):
        return []
    if _STICKER_URL_RE.search(text) or _STICKER_SHARE_RE.search(text):
        return []
    if len(image_segs) == 1 and not text:
        return image_segs[:1]
    return []


def _scope_key(event: MessageEvent) -> str:
    if isinstance(event, GroupMessageEvent):
        return f"group_{event.group_id}"
    uid = getattr(event, "user_id", None)
    if uid is not None:
        return f"user_{uid}"
    return "user_unknown"


def _image_segs_from_event(event: MessageEvent) -> list[Any]:
    segs = [s for s in event.get_message() if getattr(s, "type", "") == "image"]
    if segs:
        return segs
    reply = getattr(event, "reply", None)
    if reply is None:
        return []
    try:
        message = reply.message
    except Exception:
        return []
    return [s for s in message if getattr(s, "type", "") == "image"]


def _sticker_segment(path: Path, summary: str) -> MessageSegment:
    """构造带 sub_type=1 的图片段；NapCat 可能显示为自定义表情。"""
    uri = path.resolve().as_uri()
    return MessageSegment(
        "image",
        {
            "file": uri,
            "sub_type": 1,
            "summary": summary[:12] or "[表情]",
        },
    )


def _plain_image_segment(path: Path) -> MessageSegment:
    """自定义表情的 file URI 被拒后，改发图片字节。再发同一条 URI 通常还是失败。"""
    return MessageSegment.image(path.read_bytes())


async def send_image(bot: Bot, event: MessageEvent, path: Path, item: dict) -> bool:
    """优先使用自定义表情，发送失败时按图片字节重试一次。取消会直接传给调用方。"""
    summary = (
        str(item.get("text") or "").strip()
        or str(item.get("caption") or "").strip()
        or str(item.get("scene") or "表情")
    )[:10]
    default_summary = config._env_setting("STICKER_SUMMARY", "") or getattr(
        config, "STICKER_SUMMARY", "[表情]"
    )
    label = summary if summary else str(default_summary)

    # 群聊私聊都可发；失败则退回普通图片
    try:
        await bot.send(event, Message(_sticker_segment(path, label)))
    except Exception as exc:
        if item.get("disabled") or item.get("pending"):
            return False
        logger.warning(f"[ai-chat/sticker] sub_type=1 发送失败，退回普通图片：{exc}")
        try:
            await bot.send(event, Message(_plain_image_segment(path)))
        except Exception as exc2:
            logger.warning(f"[ai-chat/sticker] 普通图片也发送失败：{exc2}")
            return False
    return True
