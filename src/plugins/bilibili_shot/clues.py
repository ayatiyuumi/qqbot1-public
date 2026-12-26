"""从截图里抽出 BV、标题、UP、弹幕等线索。"""

from __future__ import annotations

import re
from dataclasses import dataclass

from nonebot.log import logger

from src.plugins.bilibili_parser import config as bili_config
from src.plugins.image_store import ocr as image_ocr

from . import config
from .image import preprocess_jpeg


@dataclass
class Clues:
    bv: str = ""
    av: str = ""
    title: str = ""
    up: str = ""
    danmaku: str = ""
    is_anime_frame: bool = False
    raw_text: str = ""


def parse_vision_json(raw: str) -> Clues:
    """把模型输出收成线索；不是 JSON 时把原文留给正则去抠 BV。"""
    text = (raw or "").strip()
    clues = Clues(raw_text=text)
    data = image_ocr.vision_fields(text)
    if not data:
        fill_ids(clues, text)
        if data is None and not clues.title:
            clues.title = image_ocr.clue_text(text, 60)
        return clues
    clues.bv = image_ocr.clue_text(data.get("bv"), 16)
    clues.av = re.sub(r"\D", "", str(data.get("av") or ""))[:15]
    clues.title = image_ocr.clue_text(data.get("title"), 80)
    clues.up = image_ocr.clue_text(data.get("up"), 40)
    clues.danmaku = image_ocr.clue_text(data.get("danmaku"), 40)
    clues.is_anime_frame = bool(data.get("is_anime_frame"))
    fill_ids(clues, " ".join((clues.bv, clues.title, clues.raw_text)))
    return clues


def fill_ids(clues: Clues, text: str) -> None:
    """用 B 站解析同一套 BV/av 规则补全编号。"""
    if clues.bv and not bili_config._BV_RE.fullmatch(clues.bv):
        text = f"{clues.bv} {text}"
        clues.bv = ""
    if not clues.bv:
        found = bili_config._BV_RE.search(text or "")
        if found:
            clues.bv = found.group(0)
    if not clues.av:
        found = bili_config._AV_RE.search(text or "")
        if found:
            clues.av = found.group(1)


def search_queries(clues: Clues) -> list[str]:
    """生成去重后的 B 站搜索词，标题优先。"""
    queries: list[str] = []
    seen: set[str] = set()
    title = clues.title.strip()
    up = clues.up.strip()
    for item in (title, f"{title} {up}".strip() if title and up else "", up, clues.danmaku.strip()):
        key = " ".join(item.split())
        if len(key) < 2 or key in seen:
            continue
        seen.add(key)
        queries.append(key)
    return queries


async def _vision_json(image_bytes: bytes, mime: str) -> str:
    jpeg, jpeg_mime = preprocess_jpeg(image_bytes)
    return await image_ocr.request_vision(
        jpeg, jpeg_mime, config.VISION_PROMPT, timeout=float(config.VISION_TIMEOUT), accept=str.strip,
    )


async def extract_clues(image_bytes: bytes, mime: str = "image/jpeg") -> Clues:
    """视觉 JSON 优先，失败则退回 OCR 文本再抠 BV/标题。"""
    try:
        raw = await _vision_json(image_bytes, mime)
        clues = parse_vision_json(raw)
        if clues.bv or clues.title or clues.up or clues.is_anime_frame:
            return clues
    except Exception as exc:
        logger.info(f"[bilibili-shot] 视觉抽线索失败，改 OCR：{exc!r}")

    text, _backend = await image_ocr._ocr_image(image_bytes, mime)
    clues = Clues(raw_text=text or "")
    fill_ids(clues, clues.raw_text)
    if not clues.title:
        lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
        clues.title = image_ocr.clue_text(max(lines, key=len) if lines else text, 80)
    return clues
