"""image_store 的索引读写与图片存取。

集中放：索引文件（关键词/识别文字/文件名）的加载与保存、按「群/私聊」隔离的
检索、以及图片字节的获取 / 格式判断 / 落盘。

阅读顺序：_scope_of（隔离范围）→ _find_by_id / _search（定位记录）→ 图片获取与落盘。
导入时会尝试加载 JSON 索引；_index 是共享的内存字典，修改后须显式 _save_index。
filename 是相对 IMAGES_DIR 的路径；索引和图片是两份数据，保存或删除流程由 handlers
负责协调。搜索函数不请求模型，也不直接发送图片。
"""

import re
import uuid
from collections.abc import Callable
from difflib import SequenceMatcher
from functools import lru_cache
from io import BytesIO
from pathlib import Path

from PIL import Image
from nonebot.adapters.onebot.v11 import (
    Bot,
    GroupMessageEvent,
    MessageEvent,
    MessageSegment,
)
from nonebot.log import logger

from src.bot_core import qq_image
from src.bot_core.json_store import JsonCollection, atomic_write_json

from . import config


# 索引（关键词 + 识别文字）的读写

# 索引结构：
# {
#   "records": [
#       {
#           "id": "a1b2c3d4",            # 短编号，/get、/del 用它
#           "keywords": ["猫", "表情包"],  # 用户给的关键词
#           "text": "猫 表情包",           # 用户输入的原始文字
#           "ocr_text": "识别出来的文字",   # 视觉模型识别结果
#           "filename": "xxx.png",        # 图片文件名（在 data/images/ 下）
#           "saved_by": "123456",         # 谁存的（QQ 号）
#           "saved_at": "2026-01-01T12:00:00"  # 保存时间
#       },
#       ...
#   ]
# }
_collection = JsonCollection("records", list)
_index: dict = {"records": []}


def _load_index() -> None:
    global _index
    _index = _collection.load(config.INDEX_FILE, _index, logger)


def _save_index(candidate: dict | None = None) -> None:
    """保存当前索引，或先写入候选状态、成功后才提交到内存。"""
    global _index
    _collection.require_writable(config.INDEX_FILE)
    data = _index if candidate is None else candidate
    atomic_write_json(config.INDEX_FILE, data)
    if candidate is not None:
        # 写盘失败会在上一行抛出异常；原索引仍保持完整，可继续搜索和重试。
        _index = candidate


# 模块加载（机器人启动）时执行：读回上次保存的索引
_load_index()


def _commit_descriptions(updates: list[tuple[dict, dict]]) -> list[dict]:
    """基于最新记录合并这一批描述。已被删除、替换、补标的图片不接受过期结果。"""
    if not updates:
        return []

    records = list(_index["records"])
    positions = {id(record): i for i, record in enumerate(records)}
    committed = []
    for original, result in updates:
        index = positions.pop(id(original), None)
        if index is None or original.get("description") or original.get("tags"):
            continue
        updated = {
            **original,
            "description": result.get("description", ""),
            "tags": result.get("tags", []),
        }
        records[index] = updated
        committed.append(updated)

    if committed:
        _save_index({**_index, "records": records})
    return committed


def _new_id() -> str:
    """生成一个 8 位短编号，并保证和现有记录不重复。"""
    existing = {
        r["id"] for r in _index["records"] if isinstance(r, dict) and isinstance(r.get("id"), str)
    }
    while True:
        cid = uuid.uuid4().hex[:8]
        if cid not in existing:
            return cid


# 群聊返回 group:群号，私聊返回 private:用户号；查询、保存和删除必须使用同一套范围键。
# 这隔离会话数据，群内是否只看自己另由 saved_by/only_mine 过滤，不能把群范围等同于个人所有权。
def _scope_of(event: MessageEvent) -> str:
    """返回当前会话的隔离范围：群聊=group:群号，私聊=private:QQ号。"""
    if isinstance(event, GroupMessageEvent):
        return f"group:{event.group_id}"
    return f"private:{event.user_id}"


def _scope_dir_name(scope: str) -> str:
    """把 scope 转成文件夹名：group:群号 -> 群号，private:QQ号 -> private_QQ号。

    群聊直接用群号；私聊加 private_ 前缀，避免和群号数字混在一起，方便人工查找。
    """
    if scope.startswith("group:"):
        return scope[len("group:"):]
    if scope.startswith("private:"):
        return "private_" + scope[len("private:"):]
    # 兜底：去掉冒号（Windows 文件夹名不允许冒号）
    return scope.replace(":", "_")


def image_id(raw: str) -> str:
    """允许直接粘贴列表里的 [编号]，不从整段话中猜测要操作哪一张。"""
    text = raw.strip()
    if text.startswith(("[", "【")) and text.endswith(("]", "】")):
        text = text[1:-1].strip()
    elif text.startswith(("#", "＃")):
        text = text[1:].strip()
    return text.lower()


def _usable(rec: object, scope: str) -> bool:
    if not isinstance(rec, dict) or rec.get("scope") != scope:
        return False
    if not all(isinstance(rec.get(k), str) and rec[k] for k in ("id", "filename")):
        return False
    for key in ("keywords", "tags"):
        values = rec.get(key) or []
        if not isinstance(values, list) or not all(isinstance(word, str) for word in values):
            return False
    return all(isinstance(rec.get(key) or "", str) for key in ("text", "ocr_text", "description", "saved_at"))


def image_path(record: dict) -> Path:
    """文件名应是相对路径。旧记录有误时保留索引，避免操作图库以外的文件。"""
    root = config.IMAGES_DIR.resolve()
    name = Path(record["filename"])
    path = root / name
    if name.is_absolute() or name.drive or path.is_symlink():
        raise ValueError("图库文件路径异常")
    resolved = path.resolve()
    if resolved == root or not resolved.is_relative_to(root):
        raise ValueError("图库文件路径异常")
    return resolved


def file_in_use(path: Path) -> bool:
    """历史索引可能有多条记录指向同一张图，跨会话也要保留仍在使用的文件。"""
    for row in _index["records"]:
        if isinstance(row, dict) and isinstance(row.get("filename"), str):
            try:
                if image_path(row) == path:
                    return True
            except (OSError, ValueError, RuntimeError):
                continue
    return False


def _find_by_id(cid: str, scope: str) -> dict | None:
    """在指定范围（群 / 私聊）内按编号精确找一条记录。"""
    for r in _index["records"]:
        if isinstance(r, dict) and r.get("id") == cid and _usable(r, scope):
            return r
    return None


def _split_keywords(text: str) -> list[str]:
    """把「猫 表情包」/「猫,表情包」拆成关键词列表，并去重、去掉空项。"""
    parts = re.split(r"[\s,，、;；]+", text)
    return list(dict.fromkeys(part for part in parts if part))


# /l 里表示「只看我存的」的标记词（从关键词里剔除，当作开关）
_MINE_MARKERS = ("-me", "--me", "mine", "我的")


def _record_searchable(rec: dict) -> str:
    """拼出这条记录「可被搜索的全部文字」（关键词 + 原始文字 + 识别文字 + 描述 + 标签），统一小写。"""
    parts = [
        " ".join(rec.get("keywords") or []),
        rec.get("text") or "",
        rec.get("ocr_text") or "",
        rec.get("description") or "",
        " ".join(rec.get("tags") or []),
    ]
    return " ".join(parts).lower()


def _search(
    tokens: list[str],
    scope: str,
    only_mine: bool = False,
    user_id: str | None = None,
) -> list[dict]:
    """在指定范围（群 / 私聊）内检索：所有 token 都必须命中（AND），按保存时间倒序返回。

    only_mine=True 时只返回 saved_by == user_id 的记录（「只看我存的」）。
    """
    tokens = [t.lower() for t in tokens if t]
    if not tokens:
        return []
    results = []
    for rec in _records_in_scope(scope, only_mine, user_id):
        hay = _record_searchable(rec)
        if all(t in hay for t in tokens):
            results.append(rec)
    results.sort(key=lambda r: r.get("saved_at") or "", reverse=True)
    return results


def _records_in_scope(
    scope: str,
    only_mine: bool = False,
    user_id: str | None = None,
) -> list[dict]:
    """当前群或私聊里的全部记录，不按关键词过滤。"""
    results = []
    for rec in _index["records"]:
        if not _usable(rec, scope):
            continue
        if only_mine and str(rec.get("saved_by")) != str(user_id):
            continue
        results.append(rec)
    return results


def _fuzzy_pieces(rec: dict) -> list[str]:
    pieces: list[str] = []
    for value in list(rec.get("keywords") or []) + list(rec.get("tags") or []):
        text = str(value or "").strip().lower()
        if text:
            pieces.append(text)
    for field in ("text", "ocr_text", "description"):
        raw = str(rec.get(field) or "")
        pieces.extend(part.lower() for part in re.split(r"[\s,，、;；]+", raw) if part)
    return pieces


def _subsequence_span(token: str, hay: str) -> int | None:
    """字按顺序出现时，返回第一次盖住它们的窗口长度。"""
    start = 0
    first = last = -1
    for char in token:
        index = hay.find(char, start)
        if index < 0:
            return None
        if first < 0:
            first = index
        last = index
        start = index + 1
    if first < 0:
        return None
    return last - first + 1


def _piece_similarity(token: str, piece: str) -> float:
    """即使短的一边全匹配，相似度也不超过 2 × 短边长度 / 总长度。"""
    shorter = min(len(token), len(piece))
    if shorter < 2 or 2 * shorter / (len(token) + len(piece)) < 0.6:
        return 0.0
    if set(token).isdisjoint(piece):
        return 0.0
    return SequenceMatcher(None, token, piece).ratio()


def _fuzzy_record_score(
    tokens: list[str], rec: dict, similarity: Callable[[str, str], float],
) -> float:
    """先找原文和顺序相同的字。只有需要容错时才拆词，任一词不匹配就跳过整条。"""
    hay = _record_searchable(rec)
    pieces = None
    scores = []
    for token in tokens:
        if token in hay:
            scores.append(1.0)
            continue
        if len(token) == 1:
            return 0.0
        span = _subsequence_span(token, hay)
        if span is not None and span <= max(len(token) * 8, len(token) + 8):
            scores.append(len(token) / span)
            continue
        if pieces is None:
            pieces = _fuzzy_pieces(rec)
        best = max((similarity(token, piece) for piece in pieces), default=0.0)
        if best < 0.6:
            return 0.0
        scores.append(best)
    return sum(scores) / len(scores)


def _search_fuzzy(
    tokens: list[str],
    scope: str,
    only_mine: bool = False,
    user_id: str | None = None,
) -> list[dict]:
    """模糊检索：每个词都要沾上，但不必连成原文里的同一小段。越贴的排越前。"""
    tokens = [t.lower() for t in tokens if t]
    if not tokens:
        return []
    # 图片可能共用标签。比较结果只在本次查询复用，结束后不保留群里的文字。
    similarity = lru_cache(maxsize=1024)(_piece_similarity)
    results = []
    for rec in _records_in_scope(scope, only_mine, user_id):
        score = _fuzzy_record_score(tokens, rec, similarity)
        if score:
            results.append({**rec, "_score": score})
    results.sort(key=lambda r: (r.get("_score", 0), r.get("saved_at") or ""), reverse=True)
    return results


# 这里仍是文字匹配，只给描述/标签命中更多权重；真正的向量相似检索由 embeddings.search 另做。
# 所有查询词仍需在可搜索文本中出现；结果按分数和保存时间排序，未取得向量时可作为完整后备。
def _search_semantic(
    tokens: list[str],
    scope: str,
    only_mine: bool = False,
    user_id: str | None = None,
) -> list[dict]:
    """语义检索：和 _search 一样，但给「描述和标签匹配」的图片更高权重。

    匹配逻辑：
    - 所有 token 都必须在 record 的搜索文字中命中（AND）
    - 排序时优先展示「描述/标签」命中的图片（比纯关键词匹配更相关）
    - 次优是 OCR 文字命中，最后是关键词命中
    """
    tokens = [t.lower() for t in tokens if t]
    if not tokens:
        return []

    results = []
    for rec in _records_in_scope(scope, only_mine, user_id):
        hay = _record_searchable(rec)
        if all(t in hay for t in tokens):
            # 计算匹配权重：描述/标签命中 > OCR 命中 > 关键词命中
            desc_hay = (
                (rec.get("description") or "") + " " + " ".join(rec.get("tags") or [])
            ).lower()
            kw_hay = (
                " ".join(rec.get("keywords") or []) + " " + (rec.get("text") or "")
            ).lower()
            ocr_hay = (rec.get("ocr_text") or "").lower()

            score = 0
            for t in tokens:
                if t in desc_hay:
                    score += 3  # 描述/标签最高权重
                elif t in ocr_hay:
                    score += 2  # OCR 次之
                elif t in kw_hay:
                    score += 1  # 关键词最低

            rec_copy = dict(rec)
            rec_copy["_score"] = score
            results.append(rec_copy)

    # 按分数降序，同分按时间倒序
    results.sort(key=lambda r: (r.get("_score", 0), r.get("saved_at") or ""), reverse=True)
    return results


# 图片字节的获取 / 保存 / 格式判断

def _sniff(data: bytes) -> tuple[str, str]:
    """确认图片格式。过期链接返回的网页、空响应和损坏文件不能当成 PNG 入库。"""
    with Image.open(BytesIO(data)) as image:
        fmt = (image.format or "").lower()
        image.verify()
    ext = ".jpg" if fmt == "jpeg" else "." + fmt
    mime = config._EXT_MIME.get(ext) or Image.MIME.get(fmt.upper())
    if not mime or not mime.startswith("image/"):
        raise ValueError("未知图片格式")
    return ext, mime


# 生成 UUID 文件名并写入当前会话子目录；返回相对 IMAGES_DIR 的路径，方便搬迁项目。
# 写图与写 JSON 索引是两个步骤；调用方随后补元数据，这里尚未保存关键词或 OCR 结果。
def _store_image_bytes(data: bytes, ext: str, scope: str) -> str:
    """把图片字节写进 data/images/<群号或QQ号>/，返回相对路径（子目录/文件名）。"""
    sub = _scope_dir_name(scope)
    folder = config.IMAGES_DIR / sub
    folder.mkdir(parents=True, exist_ok=True)
    name = uuid.uuid4().hex + ext
    path = folder / name
    stream = path.open("xb")
    try:
        with stream:
            stream.write(data)
    except OSError:
        path.unlink(missing_ok=True)
        raise
    # 返回「子目录/文件名」，_send_record 用 IMAGES_DIR 拼接即可还原完整路径
    return str(Path(sub) / name)


async def _resolve_file_ref(ref: str) -> bytes | None:
    return await qq_image.resolve_ref(ref)


async def _get_image_bytes(bot: Bot, seg: MessageSegment) -> bytes:
    return await qq_image.image_bytes(
        bot, seg, _resolve_file_ref, file_first=True, error="无法获取图片内容（既不是 base64，也没有可用 url / 本地路径）",
    )
