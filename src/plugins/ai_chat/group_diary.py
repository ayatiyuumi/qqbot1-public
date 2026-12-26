"""把即将过期或挤出缓冲的群旁听折成近日摘要。

群聊上下文只留一小时、最多几十条。过期后丢掉就接不上「昨天约了开黑」这类事。
这里不调模型，只把过期条目压成短行写盘，自然对话时再附一小段。

数据：SQLite data/ai_chat.db（diary_groups / diary_lines / diary_seen）；
旧 data/group_diary.json 首次启动导入一次后改名为 .json.migrated。/clrm ctx 不清；/clrm diary 与 /clrm group 会清。
"""

from __future__ import annotations

import re
import time
from datetime import datetime
from pathlib import Path

from nonebot.log import logger

from . import db as _db

DATA_FILE = Path.cwd() / "data" / "group_diary.json"  # 旧 JSON，仅用于一次性迁移
_DEFAULT_JSON = DATA_FILE

MAX_ENTRIES_PER_GROUP = 8
MAX_LINE_CHARS = 72
MAX_INJECT_CHARS = 420
SAVE_EVERY_N = 8

_SPACE_RE = re.compile(r"\s+")

_data: dict = {"v": 1, "groups": {}}
# 群号 -> 尚未保存的改动次数，累计到阈值后一次提交。
_pending: dict[str, int] = {}
_loaded = False


class DiaryStorageError(RuntimeError):
    """群摘要清除未能提交，调用方需给管理员明确的失败提示。"""


def _db_file() -> Path:
    return _db.db_path_for(DATA_FILE, _DEFAULT_JSON)


def _write_group(conn, gid: str, bucket: dict | None) -> None:
    """在同一事务中只替换本群的摘要和去重编号，清空时只做级联删除。"""
    conn.execute("DELETE FROM diary_groups WHERE group_id=?", (gid,))
    if bucket is None:
        return
    conn.execute("INSERT INTO diary_groups(group_id, updated) VALUES(?,?)",
                 (gid, float(bucket.get("updated") or 0)))
    conn.executemany("INSERT INTO diary_lines(group_id, seq, line) VALUES(?,?,?)",
                     [(gid, i, str(x)) for i, x in enumerate(bucket.get("lines") or [])])
    conn.executemany("INSERT INTO diary_seen(group_id, seq, message_id) VALUES(?,?,?)",
                     [(gid, i, str(x)) for i, x in enumerate(bucket.get("seen") or [])])


def _import_json(conn, loaded) -> None:
    if not isinstance(loaded, dict) or not isinstance(loaded.get("groups"), dict):
        raise ValueError("旧摘要缺少群记录，取消迁移")
    for gid, bucket in loaded["groups"].items():
        if not isinstance(bucket, dict) or any(
            not isinstance(bucket.get(field, []), list) for field in ("lines", "seen")
        ):
            raise ValueError("旧摘要的群记录格式错误，取消迁移")
        _write_group(conn, str(gid), bucket)


def _ensure_loaded() -> bool:
    """三张表都读完才发布缓存。中途出错则留到下一次访问重试。"""
    global _loaded, _data
    if _loaded:
        return True
    try:
        dbf = _db_file()
        _db.import_json_once(dbf, DATA_FILE, "diary_groups", _import_json, raise_on_read_error=True)
        groups: dict = {}
        for r in _db.query(dbf, "SELECT group_id, updated FROM diary_groups"):
            groups[r["group_id"]] = {"lines": [], "seen": [], "updated": r["updated"]}
        for r in _db.query(dbf, "SELECT group_id, line FROM diary_lines ORDER BY group_id, seq"):
            groups.setdefault(r["group_id"], {"lines": [], "seen": []})["lines"].append(r["line"])
        for r in _db.query(dbf, "SELECT group_id, message_id FROM diary_seen ORDER BY group_id, seq"):
            groups.setdefault(r["group_id"], {"lines": [], "seen": []})["seen"].append(r["message_id"])
    except Exception as exc:
        logger.warning(f"[group_diary] 读取失败，暂停写入：{exc}")
        return False
    _data = {"v": 1, "groups": groups}
    _loaded = True
    return True


def _save(force: bool = False) -> None:
    if not _loaded or not _pending:
        return
    if not force and sum(_pending.values()) < SAVE_EVERY_N:
        return
    try:
        with _db.transaction(_db_file()) as conn:
            for gid in _pending:
                _write_group(conn, gid, _data["groups"].get(gid))
    except Exception as exc:
        logger.warning(f"[group_diary] 写库失败，下次再试：{exc}")
        return
    _pending.clear()


def flush() -> None:
    _save(force=True)


def _diary_qq(user_id: object) -> str:
    """只把够长的 QQ 写进摘要。测试用的短号和空值保持老格式。"""
    from src.bot_core.qq_mentions import normalize_account

    account = normalize_account(user_id) or ""
    if re.fullmatch(r"\d{5,14}", account):
        return account
    return ""


def _line_from_entry(entry: dict) -> str:
    name = str(entry.get("name") or "").strip()[:12]
    text = _SPACE_RE.sub(" ", str(entry.get("text") or "").strip())
    if not text and entry.get("image"):
        text = "[图片]"
    if not text:
        return ""
    if len(text) > MAX_LINE_CHARS:
        text = text[: MAX_LINE_CHARS - 1].rstrip() + "…"
    qq = _diary_qq(entry.get("user_id")) if name else ""
    shown = f"{name}（QQ：{qq}）" if name and qq else name
    clock = ""
    ts = entry.get("timestamp")
    if isinstance(ts, (int, float)) and ts > 0:
        clock = datetime.fromtimestamp(ts).strftime("%m-%d %H:%M")
    if clock and shown:
        return f"{clock} {shown}：{text}"
    if shown:
        return f"{shown}：{text}"
    return text


def fold_entries(group_id: int, entries: list[dict]) -> int:
    """把挤出一小时缓冲的旁听折进近日摘要。返回新写入的行数。"""
    if not entries or not _ensure_loaded():
        return 0
    key = str(int(group_id))
    bucket = _data["groups"].setdefault(key, {"lines": [], "seen": []})
    # 字典在去重的同时保持插入顺序，截断时才能保留最近的消息编号。
    seen = dict.fromkeys(str(x) for x in bucket["seen"])
    added = 0
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        mid = str(entry.get("message_id") or "").strip()
        if mid and mid in seen:
            continue
        line = _line_from_entry(entry)
        if not line:
            continue
        bucket["lines"].append(line)
        if mid:
            seen[mid] = None
        added += 1
    if not added:
        return 0
    bucket["lines"] = bucket["lines"][-MAX_ENTRIES_PER_GROUP:]
    bucket["seen"] = list(seen)[-MAX_ENTRIES_PER_GROUP * 4 :]
    bucket["updated"] = time.time()
    _pending[key] = _pending.get(key, 0) + added
    _save()
    return added


def diary_lines(group_id: int) -> list[str]:
    """全部摘要行，不按注入字数截断。认人要读到行首的 QQ。"""
    if not _ensure_loaded():
        return []
    bucket = _data["groups"].get(str(int(group_id)))
    if not isinstance(bucket, dict):
        return []
    return [str(x).strip() for x in (bucket.get("lines") or []) if str(x).strip()]


def format_diary(group_id: int) -> str:
    """给自然对话注入的近日摘要；没有内容返回空串。"""
    lines = diary_lines(group_id)
    if not lines:
        return ""
    body = "\n".join(lines[-MAX_ENTRIES_PER_GROUP:])
    if len(body) > MAX_INJECT_CHARS:
        body = body[-MAX_INJECT_CHARS:].lstrip()
    return "【本群近日摘要】\n" + body


def clear_group(group_id: int) -> int:
    """单独提交目标群。提交成功后才清理缓存，失败时保留原记录和待写内容。"""
    if not _ensure_loaded():
        raise DiaryStorageError("无法读取群摘要")
    key = str(int(group_id))
    bucket = _data["groups"].get(key)
    if not isinstance(bucket, dict):
        return 0
    try:
        with _db.transaction(_db_file()) as conn:
            _write_group(conn, key, None)
    except Exception as exc:
        logger.warning(f"[group_diary] 清空摘要失败：{exc}")
        raise DiaryStorageError("无法提交群摘要清除") from exc
    _data["groups"].pop(key)
    _pending.pop(key, None)
    return len(bucket["lines"])


def reset_for_tests() -> None:
    global _data, _loaded
    _data = {"v": 1, "groups": {}}
    _pending.clear()
    _loaded = True
