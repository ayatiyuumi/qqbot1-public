"""把图库已有的中文描述变成向量，并写入共享向量存储引擎。

使用 OpenAI 兼容的 /embeddings 接口；未配置时图库继续使用原有文字搜索。

向量可理解成一组表达文字含义的数字，供相似度搜索使用。
embed_text 请求模型；index_record 把结果按会话范围和模型标识写入 SQLite；search
只返回 (图片编号, 相似度) 列表，handlers.py 再核对可见记录并与文字搜索名次合并。
本模块不上传图片；数据库和 Vamana 图的细节由共享 VectorStore 处理。
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import Callable
from functools import lru_cache

import httpx

from src.bot_core.vector_store import VectorStore

from . import config


def configured() -> bool:
    """检查向量接口地址和模型名是否配置；不请求服务，也不验证账号额度。"""
    cfg = config.get_embedding_config()
    return bool(cfg["base_url"] and cfg["model"])


# 把接口地址与模型名组合成模型版本身份；即使模型名称相同，不同服务也不能混用向量。
def model_id() -> str:
    """地址和模型名共同标识一套向量，避免不同服务的同名模型混用。"""
    cfg = config.get_embedding_config()
    return f"{cfg['base_url']}|{cfg['model']}"


@lru_cache(maxsize=1)
def _store() -> VectorStore:
    """首次需要时创建并缓存 SQLite 向量存储对象；具体表结构交给共享 VectorStore。"""
    return VectorStore(config.VECTOR_FILE)


def record_text(rec: dict) -> str:
    """用现有描述、标签和文字做索引，不再次发送图片。"""
    return "\n".join(part for part in (
        rec.get("description") or "",
        " ".join(rec.get("tags") or []),
        " ".join(rec.get("keywords") or []),
        rec.get("ocr_text") or "",
    ) if part).strip()[:4000]


# 只发送图片已有的文字描述、标签等文本；原始图片留在本地图库。
# 返回接口生成的向量；维数、有限值和归一化等存储约束由 VectorStore 再检查。
async def embed_text(text: str) -> list[float]:
    """调用配置的向量接口；失败抛异常，由命令回退到文字搜索。"""
    cfg = config.get_embedding_config()
    if not cfg["base_url"] or not cfg["model"]:
        raise RuntimeError("尚未配置向量模型")
    headers = {}
    if cfg["api_key"]:
        headers["Authorization"] = f"Bearer {cfg['api_key']}"
    async with httpx.AsyncClient(timeout=30.0) as client:
        response = await client.post(
            f"{cfg['base_url']}/embeddings",
            headers=headers,
            json={"model": cfg["model"], "input": text},
        )
    response.raise_for_status()
    values = response.json()["data"][0]["embedding"]
    if not isinstance(values, list) or not values:
        raise ValueError("向量接口没有返回有效向量")
    vector = [float(value) for value in values]
    if not all(math.isfinite(value) for value in vector):
        raise ValueError("向量接口返回了非有限数字")
    return vector


# 没有模型配置或缺少描述时返回 False；这是正常未索引，不是图像下载失败。
# 调用成功后按 scope、图片 ID、当前模型和创建者落库；向量变更会使旧图索引过期。
async def index_record(rec: dict, *, is_current: Callable[[], bool] | None = None) -> bool:
    """描述准备好后调用；没配置或没有描述时返回 False。"""
    if not configured() or not (rec.get("description") or rec.get("tags")):
        return False
    model = model_id()
    vector = await embed_text(record_text(rec))
    # 模型请求期间可能发生删除、替换或模型切换，不能把旧结果写给新记录。
    if model_id() != model or (is_current is not None and not is_current()):
        return False
    await asyncio.to_thread(
        _store().upsert, rec["scope"], rec["id"], model,
        vector, str(rec.get("saved_by") or ""),
    )
    return True


async def is_indexed(rec: dict) -> bool:
    """检查当前图片在当前模型下是否已有向量；未配置向量模型则返回 False。"""
    if not configured():
        return False
    return await asyncio.to_thread(
        _store().contains, rec["scope"], rec["id"], model_id(),
    )


async def count(scope: str) -> int:
    """统计当前群/私聊在当前模型下的向量数；未配置模型时返回 0。"""
    if not configured():
        return 0
    return await asyncio.to_thread(_store().count, scope, model_id())


async def graph_status(scope: str) -> str:
    """读取当前范围的图索引状态（ready/stale/missing）；未配置模型返回 missing。"""
    if not configured():
        return "missing"
    return await asyncio.to_thread(_store().graph_status, scope, model_id())


async def rebuild_graph(scope: str) -> int | None:
    """一批向量写入后重建当前范围的 Vamana 图，不再调用模型。"""
    if not configured():
        return 0
    return await asyncio.to_thread(_store().rebuild_graph, scope, model_id())


async def search(scope: str, query: str, owner: str | None = None) -> list[tuple[str, float]]:
    """只查当前群/私聊和当前模型；owner 可限制为自己的图片。"""
    vector = await embed_text(query)
    return await asyncio.to_thread(
        _store().search, scope, model_id(), vector, 20, owner,
    )


async def delete(scope: str, item_id: str) -> None:
    """删除指定范围内该图片的向量；数据库尚不存在时直接返回，不创建空数据库。"""
    if not config.VECTOR_FILE.exists():
        return
    await asyncio.to_thread(_store().delete, scope, item_id)
