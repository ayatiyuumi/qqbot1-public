"""机器人共用的 SQLite 小助手（标准库 sqlite3），放在 bot_core 以便 ai_chat 以外的模块
（如 bot_core.group_memes）也能用，不触发插件包导入。ai_chat/db.py 只是转出口。

- 每个数据库文件一条连接（check_same_thread=False），WAL 模式，外加一把可重入锁：
  事件循环里的同步调用和 asyncio.to_thread 里的调用都安全串行。
- transaction(path) 用 BEGIN IMMEDIATE ... COMMIT，出错自动回滚。
- 表结构集中在 SCHEMA，首次连接时建表（IF NOT EXISTS）。
- import_json_once：库里没数据且旧 JSON 存在时导入一次，然后把 JSON 改名为 *.json.migrated（不删）。

默认库：data/ai_chat.db。
"""

from __future__ import annotations

import os
import sqlite3
import threading
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Callable, Iterator

from nonebot.log import logger

# 可用环境变量 AI_CHAT_DB 覆盖（测试用临时库，避免写到真实 data/）
DEFAULT_DB = Path(os.getenv("AI_CHAT_DB") or Path.cwd() / "data" / "ai_chat.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS topics (
    key TEXT PRIMARY KEY,              -- g<群号> 或 p<QQ>
    kind TEXT NOT NULL,                -- group / private
    scope_id TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    updated REAL NOT NULL DEFAULT 0,
    last REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_topics_kind ON topics(kind, scope_id);
CREATE TABLE IF NOT EXISTS topic_pending (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    key TEXT NOT NULL,
    ts INTEGER NOT NULL,
    user_id TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_topic_pending_key ON topic_pending(key, id);
CREATE TABLE IF NOT EXISTS user_profiles (
    user_id TEXT PRIMARY KEY,
    name TEXT NOT NULL DEFAULT '',
    profile TEXT NOT NULL DEFAULT '',
    updated REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS user_pending (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    text TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_user_pending_user ON user_pending(user_id, id);

CREATE TABLE IF NOT EXISTS stickers (
    id TEXT PRIMARY KEY,
    hash TEXT UNIQUE,
    pos INTEGER NOT NULL DEFAULT 0,    -- 保持原索引顺序
    filename TEXT,
    scene TEXT,
    caption TEXT,
    text TEXT,
    disabled INTEGER NOT NULL DEFAULT 0,
    source_group TEXT,
    source_user TEXT,
    created_at TEXT,
    last_used_at TEXT,
    data TEXT NOT NULL                 -- 完整条目 JSON（含未来新增字段）
);
CREATE INDEX IF NOT EXISTS idx_stickers_pos ON stickers(pos);
CREATE TABLE IF NOT EXISTS sticker_tags (
    sticker_id TEXT NOT NULL REFERENCES stickers(id) ON DELETE CASCADE,
    tag TEXT NOT NULL,
    PRIMARY KEY (sticker_id, tag)
);
CREATE INDEX IF NOT EXISTS idx_sticker_tags_tag ON sticker_tags(tag);
CREATE TABLE IF NOT EXISTS sticker_usage (
    sticker_id TEXT PRIMARY KEY,
    use_count INTEGER NOT NULL DEFAULT 0,
    last_used_at TEXT,
    last_scope TEXT
);
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);

-- ai_chat 长期对话记忆（原 ai_chat/chat_history.json）
CREATE TABLE IF NOT EXISTS chat_sessions (
    session_id TEXT PRIMARY KEY,
    pos INTEGER NOT NULL DEFAULT 0,    -- 保持「最早接触」顺序，供 MAX_SESSIONS 淘汰
    updated REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_chat_sessions_pos ON chat_sessions(pos);
CREATE TABLE IF NOT EXISTS chat_messages (
    session_id TEXT NOT NULL REFERENCES chat_sessions(session_id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    user_id TEXT,
    message_id TEXT,                   -- 触发这条记忆的 QQ 消息，重启后旁听去重还用得上
    message_ids TEXT,                  -- 连发收成一轮时的全部消息号，JSON 数组
    PRIMARY KEY (session_id, seq)
);

-- 群近日摘要（原 data/group_diary.json）
CREATE TABLE IF NOT EXISTS diary_groups (
    group_id TEXT PRIMARY KEY,
    updated REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS diary_lines (
    group_id TEXT NOT NULL REFERENCES diary_groups(group_id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    line TEXT NOT NULL,
    PRIMARY KEY (group_id, seq)
);
CREATE TABLE IF NOT EXISTS diary_seen (
    group_id TEXT NOT NULL REFERENCES diary_groups(group_id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    message_id TEXT NOT NULL,
    PRIMARY KEY (group_id, seq)
);

-- 群高频梗（原 data/group_memes.json）
CREATE TABLE IF NOT EXISTS usage_daily (
    day TEXT NOT NULL,
    scope TEXT NOT NULL,
    calls INTEGER NOT NULL DEFAULT 0,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (day, scope)
);
CREATE INDEX IF NOT EXISTS idx_usage_day ON usage_daily(day);

CREATE TABLE IF NOT EXISTS group_memes (
    group_id TEXT NOT NULL,
    phrase TEXT NOT NULL,
    count INTEGER NOT NULL DEFAULT 0,
    last_seen REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (group_id, phrase)
);
CREATE INDEX IF NOT EXISTS idx_group_memes_rank ON group_memes(group_id, count DESC, last_seen DESC);
"""

_conns: dict[str, sqlite3.Connection] = {}
_lock = threading.RLock()
_active: dict[str, int] = {}  # 同一连接的借用次数，嵌套查询不提前关闭


@contextmanager
def readonly(path: Path | str, *, timeout: float = 8) -> Iterator[sqlite3.Connection]:
    """单独打开已有文件。只读查询、备份和健康检查都不初始化业务表。"""
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=timeout)) as conn:
        yield conn


def _open(key: str) -> sqlite3.Connection:
    Path(key).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(key, check_same_thread=False, isolation_level=None, timeout=10)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.executescript(SCHEMA)
    except BaseException:
        conn.close()
        raise
    return conn


def _is_default(key: str) -> bool:
    return key == str(Path(DEFAULT_DB).resolve())


def connect(path: Path | str = DEFAULT_DB) -> sqlite3.Connection:
    """默认库返回常驻连接；其它路径（测试临时库）也缓存，直到 close_all/_release。"""
    key = str(Path(path).resolve())
    with _lock:
        conn = _conns.get(key)
        if conn is None:
            conn = _open(key)
            _conns[key] = conn
        return conn


def _release(path: Path | str) -> None:
    """非默认库用完即关，避免 Windows 下临时目录删不掉。"""
    key = str(Path(path).resolve())
    if _is_default(key) or _active.get(key):
        return
    conn = _conns.pop(key, None)
    if conn is not None:
        try:
            conn.close()
        except Exception:
            pass


@contextmanager
def _session(path: Path | str) -> Iterator[sqlite3.Connection]:
    """同一操作只认一个绝对路径。事务中查询同一临时库时，最外层退出再释放。"""
    key = str(Path(path).resolve())
    with _lock:
        conn = connect(key)
        _active[key] = _active.get(key, 0) + 1
        try:
            yield conn
        finally:
            _active[key] -= 1
            if not _active[key]:
                _active.pop(key)
                _release(key)


@contextmanager
def transaction(path: Path | str = DEFAULT_DB) -> Iterator[sqlite3.Connection]:
    with _session(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        # sqlite3 的上下文管理器在提交失败时也会回滚，常驻连接可继续用于下一次写入。
        with conn:
            yield conn


def query(path: Path | str, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
    with _session(path) as conn:
        return conn.execute(sql, params).fetchall()


def db_path_for(json_file: Path | str, default_json: Path | str) -> Path:
    """生产路径对应共用库；被测试改到别处的 JSON 路径对应同目录的 <名>.db，互不串数据。"""
    jf = Path(json_file)
    try:
        if jf.resolve() == Path(default_json).resolve():
            return Path(DEFAULT_DB)
    except OSError:
        pass
    return jf.with_name(jf.stem + ".db")


def _import_allowed(path: Path | str, json_file: Path) -> bool:
    """设置了 AI_CHAT_DB（测试）时，只导入库所在目录内的 JSON，绝不动真实数据文件。"""
    if not os.getenv("AI_CHAT_DB"):
        return True
    try:
        json_file.resolve().relative_to(Path(path).resolve().parent)
        return True
    except ValueError:
        return False


def close_all() -> None:
    with _lock:
        for conn in _conns.values():
            try:
                conn.close()
            except Exception:
                pass
        _conns.clear()


def _archive_import(json_file: Path, db_path: Path) -> None:
    """保留以前的迁移副本。归档失败不会撤销已经提交的数据库事务。"""
    target = json_file.with_name(json_file.name + ".migrated")
    try:
        number = 1
        while target.exists():
            target = json_file.with_name(f"{json_file.name}.{number}.migrated")
            number += 1
        json_file.rename(target)
    except OSError as exc:
        logger.warning(f"[ai-chat/db] 已导入，但旧 JSON 归档失败：{type(exc).__name__}")
    else:
        logger.info(f"[ai-chat/db] 已把 {json_file.name} 导入 {db_path.name}，原文件改名为 {target.name}")


def import_json_once(path: Path | str, json_file: Path, table: str,
                     importer: Callable[[sqlite3.Connection, object], None], *,
                     raise_on_read_error: bool = False) -> bool:
    """空表首次导入旧 JSON。调用方可选择在读取失败时中止加载，防止新数据阻塞下次迁移。"""
    json_file = Path(json_file)
    if not json_file.exists() or not _import_allowed(path, json_file):
        return False
    with _lock:
        if query(path, f"SELECT 1 FROM {table} LIMIT 1"):
            return False
        try:
            from src.bot_core.json_store import load_json
            data = load_json(json_file)
        except Exception as exc:
            if raise_on_read_error:
                raise
            logger.warning(f"[ai-chat/db] 读取旧 JSON 失败，跳过迁移：{type(exc).__name__}")
            return False
        with transaction(path) as conn:
            # 读取文件期间其他进程可能完成了迁移，在写锁内再确认一次。
            if conn.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():
                return False
            importer(conn, data)
        _archive_import(json_file, Path(path))
        return True
