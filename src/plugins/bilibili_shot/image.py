"""从命令附图或引用消息里取出图片字节。"""

from __future__ import annotations

from io import BytesIO

from nonebot.adapters.onebot.v11 import Bot, MessageEvent, MessageSegment
from PIL import Image

from src.bot_core import qq_image

from . import config


def image_segment(event: MessageEvent) -> MessageSegment | None:
    return qq_image.first_image(event)


async def _resolve_ref(ref: str) -> bytes | None:
    return await qq_image.resolve_ref(ref)


async def get_image_bytes(bot: Bot, seg: MessageSegment) -> bytes:
    return await qq_image.image_bytes(
        bot, seg, _resolve_ref, error="无法获取图片内容，请重新发送截图后再试。",
    )


def preprocess_jpeg(data: bytes) -> tuple[bytes, str]:
    """缩小并转 JPEG，方便视觉模型和 trace.moe。"""
    try:
        img = Image.open(BytesIO(data))
        w, h = img.size
        if getattr(img, "n_frames", 1) > 1:
            img.seek(0)
        img = img.convert("RGB")
        edge = int(config.VISION_MAX_EDGE)
        if max(w, h) > edge:
            scale = edge / max(w, h)
            resample = getattr(Image, "Resampling", Image).LANCZOS
            img = img.resize((max(1, int(w * scale)), max(1, int(h * scale))), resample)
        buf = BytesIO()
        img.save(buf, format="JPEG", quality=int(config.VISION_JPEG_QUALITY))
        return buf.getvalue(), "image/jpeg"
    except Exception:
        return data, "image/jpeg"
