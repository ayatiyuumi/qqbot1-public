"""聊天历史的 SQLite 行格式和增量写入。事务和内存快照由 config 统一管理。"""

import json
import time

from .history_format import HISTORY_KEY, HISTORY_META_KEY, clean_message_ids

_HISTORY_META_DB_KEY = "chat_history_meta"


def _meta_text(slim: dict) -> str:
    meta = slim.get(HISTORY_META_KEY)
    if not isinstance(meta, dict):
        return ""
    return json.dumps(meta, ensure_ascii=False, sort_keys=True)


def _message_fingerprint(message: dict) -> tuple:
    raw_ids = message.get("message_ids")
    if isinstance(raw_ids, list):
        ids = tuple(str(item) for item in raw_ids)
    else:
        ids = ()
    return (
        message.get("role"),
        message.get("content"),
        message.get("user_id"),
        message.get("message_id"),
        ids,
    )


def fingerprint_state(slim: dict) -> dict:
    sessions: dict[str, tuple] = {}
    for session_id, per_session in slim.items():
        if session_id == HISTORY_META_KEY or not isinstance(per_session, dict):
            continue
        messages = per_session.get(HISTORY_KEY) or []
        sessions[str(session_id)] = tuple(
            _message_fingerprint(message)
            for message in messages
            if isinstance(message, dict)
        )
    return {"meta": _meta_text(slim), "sessions": sessions}


def _message_db_row(session_id: str, seq: int, message: dict) -> tuple:
    user_id = message.get("user_id")
    user_id = str(user_id) if user_id not in (None, "") else None
    message_id = str(message.get("message_id") or "").strip() or None
    raw_ids = message.get("message_ids")
    ids_text = None
    if isinstance(raw_ids, list):
        kept = clean_message_ids(raw_ids)
        if kept:
            ids_text = json.dumps(kept, ensure_ascii=False)
    return (
        session_id,
        seq,
        str(message.get("role")),
        str(message.get("content")),
        user_id,
        message_id,
        ids_text,
    )


def _ensure_chat_message_columns(conn) -> None:
    """旧库没有消息号列。新库建表时已经带上，这里再补一次也无害。"""
    cols = {row[1] for row in conn.execute("PRAGMA table_info(chat_messages)")}
    if "message_id" not in cols:
        conn.execute("ALTER TABLE chat_messages ADD COLUMN message_id TEXT")
    if "message_ids" not in cols:
        conn.execute("ALTER TABLE chat_messages ADD COLUMN message_ids TEXT")


def _replace_session_messages(conn, session_id: str, messages: list, *, pos: int | None, now: float) -> None:
    if pos is None:
        conn.execute(
            "UPDATE chat_sessions SET updated=? WHERE session_id=?",
            (now, session_id),
        )
    else:
        conn.execute(
            "INSERT INTO chat_sessions(session_id, pos, updated) VALUES(?,?,?)",
            (session_id, pos, now),
        )
    conn.execute("DELETE FROM chat_messages WHERE session_id=?", (session_id,))
    conn.executemany(
        "INSERT INTO chat_messages(session_id, seq, role, content, user_id, message_id, message_ids) "
        "VALUES(?,?,?,?,?,?,?)",
        [
            _message_db_row(session_id, index, message)
            for index, message in enumerate(messages)
            if isinstance(message, dict)
        ],
    )


def _write_meta(conn, slim: dict) -> None:
    meta = slim.get(HISTORY_META_KEY)
    if isinstance(meta, dict):
        conn.execute(
            "INSERT OR REPLACE INTO meta(k, v) VALUES(?,?)",
            (_HISTORY_META_DB_KEY, json.dumps(meta, ensure_ascii=False)),
        )
    else:
        conn.execute("DELETE FROM meta WHERE k=?", (_HISTORY_META_DB_KEY,))


def write_all(conn, slim: dict) -> None:
    """首次保存或导入旧记录时，在外层事务中对齐整份快照。"""
    _ensure_chat_message_columns(conn)
    conn.execute("DELETE FROM chat_sessions")  # 级联删 chat_messages
    _write_meta(conn, slim)
    now = time.time()
    pos = 0
    for session_id, session in slim.items():
        if session_id == HISTORY_META_KEY or not isinstance(session, dict):
            continue
        messages = session.get(HISTORY_KEY)
        if messages:
            _replace_session_messages(conn, str(session_id), messages, pos=pos, now=now)
            pos += 1


def write_changes(conn, slim: dict, cached: dict, current: dict) -> None:
    """指纹每轮只计算一次，成功提交后同一份指纹可用于下轮比较。"""
    _ensure_chat_message_columns(conn)
    if current["meta"] != cached.get("meta"):
        _write_meta(conn, slim)
    previous = cached.get("sessions") or {}
    sessions = current["sessions"]
    for session_id in previous:
        if session_id not in sessions:
            conn.execute("DELETE FROM chat_sessions WHERE session_id=?", (session_id,))
    now = time.time()
    for key, fingerprint in sessions.items():
        if not fingerprint or previous.get(key) == fingerprint:
            continue
        row = conn.execute("SELECT pos FROM chat_sessions WHERE session_id=?", (key,)).fetchone()
        pos = None
        if row is None:
            pos = conn.execute("SELECT COALESCE(MAX(pos), -1) + 1 AS n FROM chat_sessions").fetchone()["n"]
        _replace_session_messages(conn, key, slim[key][HISTORY_KEY], pos=pos, now=now)


def _message_from_row(row) -> dict:
    item = {"role": row["role"], "content": row["content"]}
    if row["user_id"]:
        item["user_id"] = row["user_id"]
    message_id = str(row["message_id"] or "").strip()
    if message_id:
        item["message_id"] = message_id
    raw_ids = row["message_ids"]
    if raw_ids:
        try:
            parsed = json.loads(raw_ids)
        except (TypeError, ValueError):
            parsed = None
        if isinstance(parsed, list):
            kept = clean_message_ids(parsed)
            if kept:
                item["message_ids"] = kept
    return item


def read_all(conn) -> dict:
    out: dict = {}
    _ensure_chat_message_columns(conn)
    rows = conn.execute(
        "SELECT v FROM meta WHERE k=?",
        (_HISTORY_META_DB_KEY,),
    ).fetchall()
    if rows:
        try:
            meta = json.loads(rows[0]["v"])
            if isinstance(meta, dict):
                out[HISTORY_META_KEY] = meta
        except (TypeError, ValueError):
            pass
    for row in conn.execute("SELECT session_id FROM chat_sessions ORDER BY pos, rowid"):
        out[row["session_id"]] = {HISTORY_KEY: []}
    for row in conn.execute(
        "SELECT session_id, role, content, user_id, message_id, message_ids "
        "FROM chat_messages ORDER BY session_id, seq"
    ):
        session = out.get(row["session_id"])
        if session is None:
            continue
        session[HISTORY_KEY].append(_message_from_row(row))
    return out
