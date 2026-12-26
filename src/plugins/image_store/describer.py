"""image_store 的图片描述生成（语义检索用）。

用视觉大模型生成图片的自然语言描述和标签，供 /搜图 语义检索使用。
必须手动触发 /图片索引 才会调用模型，不会自动扫描整个图库。

与 OCR 的区别：OCR 提取图里的原文，这里生成画面描述和标签。
先用 preprocess_image 得到 (图片字节, MIME)，再交给 describe_image；结果由处理器
写入图片记录。网络或响应解析失败返回空字典，预处理失败则保留原字节作为兜底。
"""

from io import BytesIO

from PIL import Image

from nonebot.log import logger

from .ocr import request_vision


# 描述生成提示词

DESCRIBE_PROMPT = (
    "请用一句话描述这张图片的主要内容（画面里有什么、人物/动物/场景、"
    "整体氛围或情绪），然后列出 3-5 个逗号分隔的中文标签，"
    "尽量覆盖图片的核心元素、风格和常见搜索词。\n\n"
    "输出格式（严格按这个格式，不要加任何解释）：\n"
    "描述：<一句话描述>\n"
    "标签：<标签1>,<标签2>,<标签3>\n\n"
    "例子：\n"
    "描述：一只橘猫趴在键盘上，表情无奈，旁边有咖啡杯\n"
    "标签：猫,橘猫,键盘,无奈,表情包,搞笑\n\n"
    "只输出上面两行，不要加引号、不要翻译、不要额外解释。"
)


# 大模型描述生成

async def describe_image(image_bytes: bytes, mime: str) -> dict:
    """用视觉大模型生成图片描述和标签。

    返回 {"description": "...", "tags": ["tag1", "tag2", ...]}。
    失败返回空字典（不影响存图流程）。
    """
    try:
        content = await request_vision(
            image_bytes, mime, DESCRIBE_PROMPT, timeout=60.0,
            temperature=0.3, accept=_parse_description,
        )
    except ValueError as exc:
        logger.warning(f"[image-store] 描述生成失败：{exc}")
        return {}
    return _parse_description(content)


def _parse_description(text: str) -> dict:
    """解析模型返回的「描述：xxx\n标签：xxx」格式。

    返回 {"description": "...", "tags": [...]}。
    解析失败返回空字典。
    """
    description = ""
    tags = []

    for line in text.split("\n"):
        line = line.strip()
        if line.startswith("描述：") or line.startswith("描述:"):
            description = line.split("：", 1)[-1].split(":", 1)[-1].strip()
        elif line.startswith("标签：") or line.startswith("标签:"):
            tag_text = line.split("：", 1)[-1].split(":", 1)[-1].strip()
            tags = [t.strip() for t in tag_text.replace("，", ",").split(",") if t.strip()]

    if not description and not tags:
        return {}

    return {"description": description, "tags": tags}


# 图片预处理（缩放 + 格式转换，减少传输体积）

def preprocess_image(image_bytes: bytes) -> tuple[bytes, str]:
    """预处理图片：最长边超过 1024 时等比缩放，转 JPEG 减小体积。

    返回 (处理后字节, MIME 类型)。
    """
    try:
        img = Image.open(BytesIO(image_bytes))
        w, h = img.size
        max_edge = 1024
        if max(w, h) > max_edge:
            ratio = max_edge / max(w, h)
            new_size = (int(w * ratio), int(h * ratio))
            # 转 RGB（JPEG 不支持透明通道）
            if img.mode in ("RGBA", "P"):
                img = img.convert("RGB")
            img = img.resize(new_size, Image.LANCZOS)
            buf = BytesIO()
            img.save(buf, format="JPEG", quality=85)
            return buf.getvalue(), "image/jpeg"
        # 没超过阈值，保持原格式
        if img.mode in ("RGBA", "P"):
            # 小尺寸透明图也转 RGB 后保存 JPEG；发模型时不保留透明通道。
            img = img.convert("RGB")
            buf = BytesIO()
            img.save(buf, format="JPEG", quality=95)
            return buf.getvalue(), "image/jpeg"
        return image_bytes, _mime_from_image(img)
    except Exception:
        return image_bytes, "image/png"


def _mime_from_image(img: Image.Image) -> str:
    """从 Pillow Image 对象推断 MIME 类型。"""
    fmt = (img.format or "PNG").upper()
    mime_map = {
        "PNG": "image/png",
        "JPEG": "image/jpeg",
        "JPG": "image/jpeg",
        "WEBP": "image/webp",
        "GIF": "image/gif",
        "BMP": "image/bmp",
    }
    return mime_map.get(fmt, "image/png")
