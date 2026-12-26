"""从 Pixiv 作品页截图抽出作品 ID、标题、作者。

SauceNAO 对页面截图往往对不上画本身；这里用视觉 JSON，失败再 OCR。
只由 /pixivai 附图路径调用，不旁听普通群图。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from nonebot.log import logger

from src.plugins.image_store import ocr as image_ocr

from . import config, image_search


@dataclass
class Clues:
    id: str = ""
    title: str = ""
    author: str = ""
    raw_text: str = ""


_ILLUST_QUERY_RE = re.compile(r"illust_id=(\d{6,12})", re.I)
_LABELED_ID_RE = re.compile(
    r"(?:作品(?:id|ID|编号)?|illust(?:\s*id)?|id)[:：#\s]*(\d{6,12})",
    re.I,
)
_BARE_ID_RE = re.compile(r"(?<!\d)(\d{8,12})(?!\d)")
_FATAL_IMAGE_HINTS = ("太大", "无法获取", "无法读取", "分辨率")


def is_fatal_image_error(exc: BaseException) -> bool:
    """图片本身读不了时不要再走 OCR；缺 SauceNAO 密钥不算。"""
    if not isinstance(exc, ValueError):
        return False
    text = str(exc)
    return any(hint in text for hint in _FATAL_IMAGE_HINTS)


def _valid_id(value: object) -> str:
    digits = re.sub(r"\D", "", str(value or ""))
    if 6 <= len(digits) <= 12:
        return digits
    return ""


def fill_ids(clues: Clues, text: str) -> None:
    """用作品页路径、illust_id、标注数字补全 ID。"""
    blob = text or ""
    if clues.id and not _valid_id(clues.id):
        blob = f"{clues.id} {blob}"
        clues.id = ""
    if clues.id:
        return
    for matched in config.URL_RE.finditer(blob):
        illust_id = None
        try:
            from . import parser as pixiv_parser
            illust_id = pixiv_parser.extract_illust_id(matched.group(0))
        except Exception:
            illust_id = None
        if illust_id:
            clues.id = illust_id
            return
    found = config.ARTWORK_PATH_RE.search(blob)
    if found:
        clues.id = found.group(1)
        return
    found = _ILLUST_QUERY_RE.search(blob)
    if found:
        clues.id = found.group(1)
        return
    found = _LABELED_ID_RE.search(blob)
    if found:
        clues.id = found.group(1)
        return
    lowered = blob.lower()
    if "pixiv" in lowered or "artwork" in lowered or "插画" in blob or "作品" in blob:
        found = _BARE_ID_RE.search(blob)
        if found:
            clues.id = found.group(1)


def parse_vision_json(raw: str) -> Clues:
    """把模型输出收成线索；不是 JSON 时把原文留给正则去抠 ID。"""
    text = (raw or "").strip()
    clues = Clues(raw_text=text)
    data = image_ocr.vision_fields(text)
    if not data:
        fill_ids(clues, text)
        if data is None and not clues.title:
            clues.title = image_ocr.clue_text(text, 60)
        return clues
    clues.id = _valid_id(data.get("id"))
    clues.title = image_ocr.clue_text(data.get("title"), 80)
    clues.author = image_ocr.clue_text(data.get("author"), 40)
    fill_ids(clues, " ".join((clues.id, clues.title, clues.author, clues.raw_text)))
    return clues


def search_queries(clues: Clues) -> list[str]:
    """生成去重后的 Pixiv 标签搜索词，标题优先。"""
    queries: list[str] = []
    seen: set[str] = set()
    title = clues.title.strip()
    author = clues.author.strip()
    for item in (title, f"{title} {author}".strip() if title and author else "", author):
        key = " ".join(item.split())
        if len(key) < 2 or key in seen:
            continue
        seen.add(key)
        queries.append(key[:200])
    return queries


async def _vision_json(image_bytes: bytes) -> str:
    from io import BytesIO

    from PIL import Image

    jpeg = image_bytes
    mime = "image/jpeg"
    try:
        with Image.open(BytesIO(image_bytes)) as original:
            original.load()
            image = original.convert("RGB")
            image.thumbnail((config.IMAGE_MAX_EDGE, config.IMAGE_MAX_EDGE))
            output = BytesIO()
            image.save(output, format="JPEG", quality=85)
            jpeg = output.getvalue()
    except Exception:
        pass
    return await image_ocr.request_vision(
        jpeg, mime, config.PAGE_VISION_PROMPT, timeout=float(config.PAGE_VISION_TIMEOUT), accept=str.strip,
    )


async def extract_clues(bot, segment) -> Clues:
    """视觉 JSON 优先，失败则退回 OCR 文本再抠 ID/标题。"""
    image_bytes = await image_search._get_image_bytes(bot, segment)
    try:
        raw = await _vision_json(image_bytes)
        clues = parse_vision_json(raw)
        if clues.id or clues.title or clues.author:
            return clues
    except Exception as exc:
        logger.info(f"[pixiv] 视觉抽线索失败，改 OCR：{exc!r}")

    text, _backend = await image_ocr._ocr_image(image_bytes, "image/jpeg")
    clues = Clues(raw_text=text or "")
    fill_ids(clues, clues.raw_text)
    if not clues.title:
        lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
        clues.title = image_ocr.clue_text(max(lines, key=len) if lines else text, 80)
    return clues
