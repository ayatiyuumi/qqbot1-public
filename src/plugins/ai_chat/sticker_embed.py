"""表情包标注的文本向量：写入独立 SQLite，检索时与 BM25 混合。

没有本地 CLIP，不上传图片；复用 image_store 已配置的 OpenAI 兼容 /embeddings。
未配置向量模型时整段静默跳过，BM25 路径不受影响。
"""

from __future__ import annotations

import asyncio
from functools import lru_cache
from pathlib import Path

from nonebot.log import logger

from src.bot_core.vector_store import VectorStore
from src.plugins.image_store import embeddings as img_emb

from . import sticker_catalog


NAMESPACE = "contextual_stickers"
_VECTOR_NAME = "vectors.sqlite3"


def configured() -> bool:
    return img_emb.configured()


def _bank_dir() -> Path:
    from . import contextual_sticker as cs
    return cs._BANK_DIR


@lru_cache(maxsize=1)
def _store() -> VectorStore:
    path = _bank_dir() / _VECTOR_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    return VectorStore(path)


def reset_store() -> None:
    _store.cache_clear()


def item_text(item: dict) -> str:
    name = str(item.get("name") or "").strip() or sticker_catalog._derive_short_name(item)
    return sticker_catalog._semantic_doc(item, name)[:4000]


async def index_item(item: dict) -> bool:
    """标注写好后调用；没配置或没有语义文字时返回 False。"""
    if not configured():
        return False
    item_id = str(item.get("id") or "")
    text = item_text(item)
    if not item_id or not text:
        return False
    try:
        vector = await img_emb.embed_text(text)
        await asyncio.to_thread(
            _store().upsert, NAMESPACE, item_id, img_emb.model_id(), vector, "",
        )
        return True
    except Exception as exc:
        logger.info(f"[ai-chat/sticker] 向量索引失败 {item_id[:8]}：{exc!r}")
        return False


async def search_scores(query: str, limit: int = 20) -> dict[str, float]:
    """返回 item_id → 余弦相似度；失败或未配置时为空。"""
    q = " ".join((query or "").split())
    if not q or not configured():
        return {}
    try:
        vector = await img_emb.embed_text(q[:4000])
        hits = await asyncio.to_thread(
            _store().search, NAMESPACE, img_emb.model_id(), vector, limit,
        )
    except Exception as exc:
        logger.info(f"[ai-chat/sticker] 向量检索失败：{exc!r}")
        return {}
    return {item_id: float(score) for item_id, score in hits if score > 0}
