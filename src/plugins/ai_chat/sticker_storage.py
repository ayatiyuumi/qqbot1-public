"""表情元数据和使用次数的 SQLite 读写。图库路径由调用方提供，内存缓存由调用方持有。"""

import json
from pathlib import Path

from nonebot.log import logger

from . import db as _db


_STICKER_COLS = ("filename", "scene", "caption", "text", "source_group", "source_user", "created_at", "last_used_at")


def _write_items(conn, items: list) -> None:
    """整表重写图库元数据（库小，最多几百条；一个事务内完成）。"""
    keep: set[str] = set()
    for pos, it in enumerate(items):
        if not isinstance(it, dict) or not it.get("id"):
            raise ValueError("表情条目缺少 ID，取消写入")
        sid = str(it["id"])
        if sid in keep:
            raise ValueError("表情 ID 重复，取消写入")
        keep.add(sid)
        vals = [None if it.get(c) is None else str(it.get(c)) for c in _STICKER_COLS]
        conn.execute(
            "INSERT INTO stickers(id, hash, pos, filename, scene, caption, text, source_group, source_user, "
            "created_at, last_used_at, disabled, data) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET hash=excluded.hash, pos=excluded.pos, filename=excluded.filename, "
            "scene=excluded.scene, caption=excluded.caption, text=excluded.text, source_group=excluded.source_group, "
            "source_user=excluded.source_user, created_at=excluded.created_at, last_used_at=excluded.last_used_at, "
            "disabled=excluded.disabled, data=excluded.data",
            (sid, str(it.get("hash") or sid), pos, *vals, 1 if it.get("disabled") else 0,
             json.dumps(it, ensure_ascii=False)),
        )
        conn.execute("DELETE FROM sticker_tags WHERE sticker_id=?", (sid,))
        tags = it.get("tags") if isinstance(it.get("tags"), list) else []
        conn.executemany("INSERT OR IGNORE INTO sticker_tags(sticker_id, tag) VALUES(?,?)",
                         [(sid, str(t)) for t in tags if str(t).strip()])
    if keep:
        marks = ",".join("?" * len(keep))
        params = tuple(keep)
        conn.execute(f"DELETE FROM stickers WHERE id NOT IN ({marks})", params)
        conn.execute(f"DELETE FROM sticker_usage WHERE sticker_id NOT IN ({marks})", params)
    else:
        conn.execute("DELETE FROM stickers")
        conn.execute("DELETE FROM sticker_usage")


def _import_index_json(conn, data) -> None:
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        raise ValueError("旧图库缺少条目列表，取消迁移")
    _write_items(conn, data["items"])
    for it in data["items"]:
        if it.get("last_used_at"):
            conn.execute("INSERT OR IGNORE INTO sticker_usage(sticker_id, use_count, last_used_at) VALUES(?,?,?)",
                         (str(it["id"]), 1, str(it["last_used_at"])))


def load_items(db_file: Path, index_file: Path) -> list[dict]:
    """首次使用时导入旧 JSON，随后按固定目录顺序读回。"""
    _db.import_json_once(db_file, index_file, "stickers", _import_index_json)
    items = []
    for row in _db.query(db_file, "SELECT id, data FROM stickers ORDER BY pos, rowid"):
        # 保存时会删除不在内存列表里的记录。漏读一行也不能把结果当成完整图库。
        it = json.loads(row["data"])
        if not isinstance(it, dict) or not it.get("id") or str(it["id"]) != row["id"]:
            raise ValueError("图库记录与表情 ID 不一致")
        items.append(it)
    return items


def save_items(db_file: Path, items: list[dict]) -> None:
    with _db.transaction(db_file) as conn:
        _write_items(conn, items)


def record_usage(db_file: Path, sticker_id: str, scope: str, when: str) -> None:
    try:
        with _db.transaction(db_file) as conn:
            conn.execute(
                "INSERT INTO sticker_usage(sticker_id, use_count, last_used_at, last_scope) VALUES(?,1,?,?) "
                "ON CONFLICT(sticker_id) DO UPDATE SET use_count=use_count+1, last_used_at=excluded.last_used_at, "
                "last_scope=excluded.last_scope", (sticker_id, when, scope))
    except Exception as exc:
        logger.warning(f"[ai-chat/sticker] 记录使用次数失败：{exc}")


def usage_stats(db_file: Path) -> dict[str, dict]:
    """{id: {"use_count", "last_used_at", "last_scope"}}，供审计/调试。"""
    try:
        rows = _db.query(db_file, "SELECT sticker_id, use_count, last_used_at, last_scope FROM sticker_usage")
    except Exception:
        return {}
    return {r["sticker_id"]: {"use_count": r["use_count"], "last_used_at": r["last_used_at"],
                              "last_scope": r["last_scope"]} for r in rows}
