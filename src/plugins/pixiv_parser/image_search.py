"""用 QQ 图片反查 Pixiv 原作品；只在用户使用 /pixivai 时上传图片。

数据流：QQ 图片段 → 图片字节 → 缩小 JPEG → SauceNAO Pixiv 库 → (作品 ID, 相似度)。
只接受指定 QQ 图片域名的直接请求；本地路径仅在 get_image 返回后以 trusted_local
显式放行。结果只是来源候选，search_handlers.py 还要重新获取 Pixiv 详情核验。
"""

import math
from functools import partial

from nonebot import get_driver
from nonebot.adapters.onebot.v11 import MessageEvent

from src.bot_core import qq_image, saucenao
from src.bot_core.selection import candidate_id
from src.bot_core.workload import run_blocking
from src.proxy_access import first_available_proxy

from . import config


def image_segment(event: MessageEvent):
    return qq_image.first_image(event)


def require_api_key() -> str:
    return saucenao.require_key(get_driver, "图片反查")


async def _resolve_ref(ref: str, *, trusted_local: bool = False) -> bytes | None:
    return await saucenao.resolve_ref(
        ref, trusted_local=trusted_local, max_bytes=config.IMAGE_MAX_INPUT_BYTES,
        timeout=config.TIMEOUT, qq_only=True,
    )


async def _get_image_bytes(bot, segment) -> bytes:
    return await qq_image.image_bytes(
        bot, segment, _resolve_ref, api_resolve=partial(_resolve_ref, trusted_local=True),
        error="无法获取图片内容，请重新发送图片后重试。",
    )


def _prepare_image(raw: bytes) -> bytes:
    return saucenao.prepare_jpeg(
        raw, max_bytes=config.IMAGE_MAX_INPUT_BYTES,
        max_pixels=config.IMAGE_MAX_PIXELS, max_edge=config.IMAGE_MAX_EDGE,
    )


def pixiv_candidates(payload: dict) -> list[tuple[str, float]]:
    """只信任 Pixiv 索引的数字 ID，并按相似度排序、去重。"""
    candidates = []
    seen = set()
    results = payload.get("results") if isinstance(payload, dict) else None
    if not isinstance(results, list):
        return []
    for result in results:
        if not isinstance(result, dict):
            continue
        header = result.get("header") or {}
        data = result.get("data") or {}
        if not isinstance(header, dict) or not isinstance(data, dict):
            continue
        try:
            index = candidate_id(header.get("index_id"))
            similarity = float(header.get("similarity", 0))
        except (TypeError, ValueError, OverflowError):
            continue
        illust_id = candidate_id(data.get("pixiv_id"))
        if (index != "5" or not math.isfinite(similarity)
                or not config.IMAGE_MIN_SIMILARITY <= similarity <= 100
                or not illust_id or illust_id in seen):
            continue
        seen.add(illust_id)
        candidates.append((illust_id, similarity))
    candidates.sort(key=lambda candidate: candidate[1], reverse=True)
    return candidates[:config.IMAGE_SOURCE_LIMIT]


async def search_by_image(bot, segment) -> list[tuple[str, float]]:
    """向 SauceNAO 的 Pixiv 图片库查询，再交给 Pixiv 详情接口核验。"""
    key = require_api_key()
    image = await run_blocking(_prepare_image, await _get_image_bytes(bot, segment))
    payload = await saucenao.search(image, key, database="5", proxy=first_available_proxy())
    try:
        status = int(payload["header"].get("status", 0))
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        raise ValueError("图片检索接口没有返回有效结果，请稍后重试。") from None
    if status != 0:
        raise ValueError("图片检索接口拒绝请求，请检查 SAUCENAO_API_KEY 或调用额度。")
    return pixiv_candidates(payload)
