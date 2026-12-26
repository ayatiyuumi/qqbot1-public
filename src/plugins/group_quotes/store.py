"""本群语录库：按群隔离，引用收录，随机或按关键词抽取。

参考社区 nonebot-plugin-quote / nonebot-plugin-quotation 的「引用收录 + 随机投放」，
只做文字、不自动旁听、不接截图 OCR。
"""

from __future__ import annotations

import random
import re
from pathlib import Path

from src.bot_core.command_args import record_number
from src.bot_core.json_store import GroupRecords
from src.bot_core.qq_segments import display_name

MAX_TEXT = 200
MAX_PER_GROUP = 200
NICK_MAX = 24

DATA_FILE = Path.cwd() / "data" / "group_quotes.json"

_URL_ONLY = re.compile(r"^https?://\S+$", re.I)

_records = GroupRecords(DATA_FILE)


def reset_for_tests(path: Path | None = None) -> None:
    global DATA_FILE, _records
    if path is not None:
        DATA_FILE = path
    _records = GroupRecords(DATA_FILE)


def clip_text(raw: str) -> str:
    """去掉多余空白；命令、纯链接丢掉；超长截断。"""
    text = " ".join((raw or "").split())
    if not text or text.startswith("/"):
        return ""
    if _URL_ONLY.fullmatch(text):
        return ""
    return text[:MAX_TEXT]


def _bucket(group_id: int) -> dict:
    """只读取目标群的副本。旧文件的下一编号过小时，仍不重复分配已有编号。"""
    record = _records.get(int(group_id))
    if record is None:
        return {"next_id": 1, "items": []}
    items = record.get("items", [])
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        raise ValueError("群语录列表格式异常，保留原记录")
    highest = max((int(item.get("id") or 0) for item in items), default=0)
    record["next_id"] = max(int(record.get("next_id") or 1), highest + 1, 1)
    record["items"] = items
    return record


def list_quotes(group_id: int) -> list[dict]:
    return list(_bucket(group_id)["items"])


def get_quote(group_id: int, quote_id: int) -> dict | None:
    for item in list_quotes(group_id):
        if int(item.get("id") or 0) == int(quote_id):
            return item
    return None


def search_quotes(group_id: int, query: str = "", user_id: int | None = None) -> list[dict]:
    items = list_quotes(group_id)
    if user_id is not None:
        items = [it for it in items if int(it.get("user_id") or 0) == int(user_id)]
    needle = " ".join((query or "").split()).casefold()
    if not needle:
        return items
    wanted = parse_quote_id(needle)
    if wanted is not None:
        return [item for item in items if int(item.get("id") or 0) == wanted][:1]
    hits = []
    for item in items:
        hay = f"{item.get('nickname') or ''} {item.get('text') or ''}".casefold()
        if needle in hay:
            hits.append(item)
    return hits


def pick_quote(group_id: int, query: str = "", user_id: int | None = None) -> dict | None:
    pool = search_quotes(group_id, query, user_id=user_id)
    if not pool:
        return None
    return random.choice(pool)


def extract_reply(event) -> dict | None:
    """从 OneBot 引用消息抽出说话人和正文。"""
    reply = getattr(event, "reply", None)
    if reply is None:
        return None
    message = getattr(reply, "message", None)
    raw = ""
    if message is not None:
        extract = getattr(message, "extract_plain_text", None)
        raw = extract() if callable(extract) else str(message)
    text = clip_text(raw)
    if not text:
        return None
    sender = getattr(reply, "sender", None)
    user_id = int(getattr(sender, "user_id", 0) or 0) if sender is not None else 0
    nickname = display_name(sender, str(user_id) if user_id else "群友")
    message_id = getattr(reply, "message_id", None)
    try:
        mid = int(message_id) if message_id is not None else None
    except (TypeError, ValueError):
        mid = None
    return {
        "user_id": user_id,
        "nickname": nickname[:NICK_MAX],
        "text": text,
        "message_id": mid,
    }


def add_quote(
    group_id: int,
    *,
    user_id: int,
    nickname: str,
    text: str,
    added_by: int,
    message_id: int | None = None,
) -> dict:
    """收录一条。status=ok / duplicate / empty。"""
    body = clip_text(text)
    if not body:
        return {"status": "empty"}
    name = " ".join((nickname or "").split())[:NICK_MAX] or (str(user_id) if user_id else "群友")
    bucket = _bucket(group_id)
    items: list[dict] = bucket["items"]
    for existing in items:
        if int(existing.get("user_id") or 0) == int(user_id) and str(existing.get("text") or "") == body:
            return {"status": "duplicate", "item": existing}
    quote_id = int(bucket.get("next_id") or 1)
    item = {
        "id": quote_id,
        "user_id": int(user_id),
        "nickname": name,
        "text": body,
        "added_by": int(added_by),
        "message_id": int(message_id) if message_id else None,
    }
    items.append(item)
    bucket["next_id"] = quote_id + 1
    bucket["items"] = items[-MAX_PER_GROUP:]
    _records.replace(int(group_id), bucket)
    return {"status": "ok", "item": item}


def delete_quote(group_id: int, quote_id: int) -> dict | None:
    bucket = _bucket(group_id)
    items: list[dict] = bucket["items"]
    for index, item in enumerate(items):
        if int(item.get("id") or 0) == int(quote_id):
            removed = items.pop(index)
            _records.replace(int(group_id), bucket)
            return removed
    return None


def can_delete(item: dict, *, user_id: int, role: str = "") -> bool:
    uid = int(user_id)
    if uid == int(item.get("added_by") or 0):
        return True
    if uid == int(item.get("user_id") or 0):
        return True
    return str(role or "").lower() in {"owner", "admin"}


def format_quote(item: dict) -> str:
    name = str(item.get("nickname") or "群友")
    text = str(item.get("text") or "")
    qid = int(item.get("id") or 0)
    return f"【语录 #{qid}】\n{name}：{text}"


def parse_quote_id(raw: str) -> int | None:
    return record_number(raw)
