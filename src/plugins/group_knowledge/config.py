"""group_knowledge 的配置、文件路径与数据读写。

集中放：文件路径、可调常量、知识条目的加载与保存。

本插件主线：记住/查询/忘记命令 → 按群或私聊确定范围 → 读写知识记录 → 整理搜索结果。
本模块负责状态结构和读写；用户命令在 handlers.py。
内存中的记录和磁盘JSON是两层状态，保存函数把变更原子写回，不能把运行数据当源码覆盖。
"""

import time
from pathlib import Path

from nonebot.log import logger

from src.bot_core.json_store import JsonCollection, atomic_write_json


# 文件路径 / 可调常量

# 知识库数据文件：{ "entries": [ { ... }, ... ] }
DATA_FILE = Path(__file__).resolve().parent / "knowledge.json"

# /群记忆 每页最多显示多少条
PAGE_SIZE = 15

# 排查开关
_DEBUG = False


# 知识条目数据模型
# 每条知识：
# {
#   "id": 1,                    # 从 1 起选择最小未使用编号；删除后的空缺可能被复用
#   "scope": "group:123456",    # 隔离范围：群=group:群号，私聊=private:QQ号
#   "content": "服务器地址是...",  # 知识内容
#   "tags": ["服务器", "地址"],     # 可选标签（用于分类和检索）
#   "created_by": "123456789",  # 谁创建的（QQ 号）
#   "created_at": 1234567890.0, # 创建时间戳
#   "updated_at": 1234567890.0, # 最后更新时间戳
# }


# 数据读写

# 内存中的知识数据
_collection = JsonCollection("entries", list)
_data: dict = {"entries": []}


def _load() -> None:
    global _data
    _data = _collection.load(DATA_FILE, _data, logger)


def _save(entries: list[dict] | None = None) -> None:
    """先保存候选列表，成功后再更新内存；写入失败不改变当前知识。"""
    global _data
    updated = _data if entries is None else {**_data, "entries": entries}
    _collection.require_writable(DATA_FILE)
    atomic_write_json(DATA_FILE, updated)
    _data = updated


def _scope_from_event(event) -> str:
    """从消息事件提取隔离范围。"""
    from nonebot.adapters.onebot.v11 import GroupMessageEvent

    if isinstance(event, GroupMessageEvent):
        return f"group:{event.group_id}"
    return f"private:{event.user_id}"


def add_entry(scope: str, content: str, tags: list[str], created_by: str) -> dict:
    """添加一条知识，返回添加后的条目。"""
    # 生成不重复的编号
    existing_ids = {
        e["id"] for e in _data["entries"] if isinstance(e, dict) and type(e.get("id")) is int
    }
    eid = 1
    while eid in existing_ids:
        eid += 1

    now = time.time()
    entry = {
        "id": eid,
        "scope": scope,
        "content": content,
        "tags": tags,
        "created_by": str(created_by),
        "created_at": now,
        "updated_at": now,
    }
    # 不先 append 到共享列表：磁盘满等故障时，失败的添加不能只留在内存。
    _save([*_data["entries"], entry])
    return entry


# 先核对条目编号与当前群/私聊范围；函数没有要求创建者等于请求者。
# 调用入口白名单决定谁能使用删除，记录 saved_by 只是来源字段，不能误解为所有权检查。
def remove_entry(eid: int, scope: str) -> bool:
    """删除一条知识（按 id + scope 验证），返回是否成功。"""
    for i, e in enumerate(_data["entries"]):
        if isinstance(e, dict) and type(e.get("id")) is int and e["id"] == eid and e.get("scope") == scope:
            _save(_data["entries"][:i] + _data["entries"][i + 1:])
            return True
    return False


def _entries_for(scope: str):
    """只读当前会话中能安全展示的记录。坏条目保留在原文件中，不影响其余知识。"""
    for entry in _data["entries"]:
        if not isinstance(entry, dict) or entry.get("scope") != scope:
            continue
        if type(entry.get("id")) is not int or entry["id"] <= 0:
            continue
        if not isinstance(entry.get("content"), str):
            continue
        tags = entry.get("tags") or []
        if not isinstance(tags, list) or not all(isinstance(tag, str) for tag in tags):
            continue
        stamp = entry.get("updated_at", 0)
        if type(stamp) not in (int, float) or not 0 <= stamp <= 253402300799:
            continue
        yield entry


def search_entries(scope: str, query: str | None = None, tags: list[str] | None = None) -> list[dict]:
    """在指定范围内搜索知识条目。

    参数：
    - scope: 隔离范围
    - query: 内容关键词（可选，模糊匹配）
    - tags: 标签过滤（可选，所有标签都必须匹配，AND）
    """
    q = query.lower() if query else ""
    required = {tag.lower() for tag in tags or []}
    results = []
    for entry in _entries_for(scope):
        labels = [tag.lower() for tag in (entry.get("tags") or [])]
        if not required.issubset(labels):
            continue
        if q and q not in (entry.get("content") or "").lower() and q not in " ".join(labels):
            continue
        results.append(entry)
    results.sort(key=lambda r: r.get("updated_at", 0), reverse=True)
    return results


def _match_score(entry: dict, query: str) -> float:
    """完整问题和标签优先。没有强匹配时，再检查连续四个字。"""
    content = str(entry.get("content") or "")
    tags = [str(tag).strip().lower() for tag in (entry.get("tags") or []) if str(tag).strip()]
    full_text = (content + " " + " ".join(tags)).lower()
    score = 5.0 if query in full_text else 0.0
    score += sum(3.0 for tag in tags if len(tag) >= 2 and tag in query)
    if score:
        return score
    for index in range(len(content) - 3):
        piece = content[index:index + 4].lower()
        if len(piece.strip()) >= 4 and piece in query:
            return 1.5
    return 0.0


def match_for_query(
    scope: str,
    query: str,
    *,
    max_hits: int = 3,
    max_chars: int = 360,
) -> list[dict]:
    """按当前提问抽几条相关知识，给其它插件注入用。没命中返回空列表。"""
    q = (query or "").strip().lower()
    if len(q) < 2 or max_chars <= 0 or max_hits <= 0:
        return []
    scored: list[tuple[float, dict]] = []
    for entry in _entries_for(scope):
        score = _match_score(entry, q)
        if score > 0:
            scored.append((score, entry))
    scored.sort(key=lambda item: (-item[0], -float(item[1].get("updated_at") or 0)))
    picked: list[dict] = []
    used = 0
    for _, entry in scored:
        line = str(entry.get("content") or "").strip()
        if not line:
            continue
        remaining = max_chars - used - int(bool(picked))
        if remaining <= 0:
            break
        if len(line) > remaining:
            # 给 AI 的片段可以截断，存储的原文必须保留。
            picked.append({**entry, "content": line[:remaining]})
            break
        used += len(line) + int(bool(picked))
        picked.append(entry)
        if len(picked) >= max_hits:
            break
    return picked


def list_entries(scope: str, page: int = 1, page_size: int = PAGE_SIZE) -> tuple[list[dict], int]:
    """分页列出指定范围的知识条目。返回 (条目列表, 总页数)。"""
    return page_of(search_entries(scope), page, page_size)


def page_of(entries: list[dict], page: int, page_size: int) -> tuple[list[dict], int]:
    """先检查页码，再切片。负数切片在 Python 中会从末尾倒数。"""
    if page_size <= 0:
        raise ValueError("每页条数必须为正数")
    total = max(1, (len(entries) + page_size - 1) // page_size)
    if not 1 <= page <= total:
        return [], total
    start = (page - 1) * page_size
    return entries[start:start + page_size], total


# 模块加载时自动读回数据
_load()
