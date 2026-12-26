"""按会话选择图片，分批生成描述、建立向量。命令入口负责回复和重建图。"""

import re

from nonebot.log import logger

from . import describer, embeddings, storage

BATCH_LIMIT = 20


def described(record: dict) -> bool:
    return bool(record.get("description") or record.get("tags"))


def _by_id(scope: str, ids: list[str]) -> list[dict]:
    """批量校验并按用户输入顺序去重，不为重复编号多次请求模型。"""
    unique = dict.fromkeys(storage.image_id(raw) for raw in ids)
    if len(unique) > BATCH_LIMIT:
        raise ValueError("每批最多 20 张")
    records = []
    for cid in unique:
        record = storage._find_by_id(cid, scope)
        if record is None:
            raise LookupError(cid[:40])
        records.append(record)
    return records


def _recent(scope: str, *, with_description: bool) -> list[dict]:
    records = [
        rec for rec in storage._records_in_scope(scope)
        if described(rec) == with_description
    ]
    return sorted(records, key=lambda rec: rec.get("saved_at") or "", reverse=True)


def _recent_count(text: str) -> int:
    match = re.fullmatch(r"最近\s*(\d{1,16})", text)
    if not match or int(match[1]) < 1:
        raise ValueError("最近后面请填写正整数")
    return min(int(match[1]), BATCH_LIMIT)


def description_targets(scope: str, text: str) -> list[dict]:
    """图片索引兼容省略数量的“最近”，原命令默认选 5 张。"""
    if not text.startswith("最近"):
        return _by_id(scope, text.split())
    count = 5 if text == "最近" else _recent_count(text)
    return _recent(scope, with_description=False)[:count]


async def vector_targets(scope: str, text: str) -> list[dict]:
    """补向量只选择已描述的图片。按最近时间选择时跳过已索引记录。"""
    if not text.startswith("最近"):
        records = _by_id(scope, text.split())
        return [rec for rec in records if described(rec)]
    count = _recent_count(text)
    targets = []
    for rec in _recent(scope, with_description=True):
        if not await embeddings.is_indexed(rec):
            targets.append(rec)
            if len(targets) >= count:
                break
    return targets


async def describe_batch(targets: list[dict]) -> tuple[list[dict], int]:
    """暂存模型结果，批次结束后一次性保存。取消或保存失败都不会发布半份描述。"""
    updates = []
    failures = 0
    pending = set()
    for rec in targets:
        if described(rec) or rec["id"] in pending:
            continue
        if storage._find_by_id(rec["id"], rec["scope"]) is not rec:
            continue
        try:
            data = storage.image_path(rec).read_bytes()
            processed, mime = describer.preprocess_image(data)
            result = await describer.describe_image(processed, mime)
        except Exception as exc:
            logger.warning(f"[image-store] 索引图片 {rec['id']} 失败：{type(exc).__name__}")
            failures += 1
            continue
        if result:
            updates.append((rec, result))
            pending.add(rec["id"])
        else:
            failures += 1
    return storage._commit_descriptions(updates), failures


async def index_vectors(records: list[dict]) -> tuple[int, int]:
    """按图片逐条统计向量写入，某张失败时继续处理其余记录。"""
    success = failure = 0
    for rec in records:
        def current(record=rec):
            return storage._find_by_id(record["id"], record["scope"]) is record

        try:
            if current() and await embeddings.index_record(rec, is_current=current):
                success += 1
        except Exception as exc:
            logger.warning(f"[image-store] 图片 {rec['id']} 向量索引失败：{type(exc).__name__}")
            failure += 1
    return success, failure
