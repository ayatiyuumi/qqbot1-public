"""验证绘图结果。以实际像素和文件格式为准，不信任接口声明的类型。"""

import base64
from io import BytesIO

from PIL import Image

MAX_BYTES = 32 * 1024 * 1024
MAX_PIXELS = 32_000_000
_MIME = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp"}


def image_mime(raw: bytes) -> str:
    """在解压像素前检查尺寸。verify 检查文件结构，load 才会发现被截断的 JPEG。"""
    if not raw or len(raw) > MAX_BYTES:
        raise ValueError("invalid image size")
    try:
        with Image.open(BytesIO(raw)) as image:
            if image.width * image.height > MAX_PIXELS:
                raise ValueError("image exceeds pixel limit")
            mime = _MIME.get(image.format)
            if not mime:
                raise ValueError("unsupported generated image format")
            image.verify()
        with Image.open(BytesIO(raw)) as image:
            image.load()
    except (OSError, SyntaxError, EOFError, Image.DecompressionBombError) as exc:
        raise ValueError("damaged image") from exc
    return mime


def from_base64(value: object) -> tuple[bytes, str]:
    """接受纯 Base64 或图片数据 URI，允许换行，拒绝附带无关字符的结果。"""
    if not isinstance(value, str):
        raise ValueError("missing base64")
    value = value.strip()
    if value.startswith("data:image/"):
        header, _, value = value.partition(",")
        if not header.endswith(";base64"):
            raise ValueError("invalid image data URI")
    value = value.replace("\r", "").replace("\n", "")
    if len(value) > ((MAX_BYTES + 2) // 3) * 4:
        raise ValueError("encoded image too large")
    raw = base64.b64decode(value, validate=True)
    return raw, image_mime(raw)
