"""消息看板的 SQLite 数据层；不依赖 NoneBot，便于独立测试和维护。

这是同步 SQLite 数据接口；调用方用 asyncio.to_thread 把它放到线程运行。
阅读顺序：initialize 建表 → add 保存摘要 → messages / overview 查询 → _prune 清理。
reserve_send / finish_send / get_send 管理发送回执，与收到的群消息记录分开保存。
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator


class MessageStore:
    """同步数据库接口；插件入口使用 asyncio.to_thread，避免阻塞机器人。"""

    # 保存数据库位置、保留天数和最大消息数；构造对象不等于表已经初始化，启动时还要调用 initialize。
    # RLock 串行化本对象的同步 SQLite 操作，Web/采集入口再把它放在线程中调用。
    def __init__(self, path: Path, retention_days: int = 7, max_messages: int = 20_000):
        self.path = Path(path)
        self.retention_days = max(1, int(retention_days))
        self.max_messages = max(1, int(max_messages))
        # 同一个连接不跨线程使用；锁负责把多条 SQL 组成的操作完整串起来。
        self._lock = threading.RLock()

    # 每次打开独立 SQLite 连接，with 管理提交/回滚，finally 显式关闭文件句柄。
    # 这允许 Windows 上临时数据库正常删除；不能只退出事务却一直留着连接。
    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        try:
            with connection:
                yield connection
        finally:
            # sqlite3 的 with 语句只负责事务，并不会关闭连接。
            connection.close()

    def initialize(self) -> None:
        """第一次启动创建表；以后的启动保留已有记录和最初记录时间。"""
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self._connection() as connection:
                connection.execute("PRAGMA journal_mode=WAL")
                connection.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS metadata (
                        key TEXT PRIMARY KEY,
                        value TEXT NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS groups (
                        bot_id TEXT NOT NULL,
                        group_id TEXT NOT NULL,
                        group_name TEXT NOT NULL DEFAULT '',
                        PRIMARY KEY (bot_id, group_id)
                    );
                    CREATE TABLE IF NOT EXISTS messages (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        time INTEGER NOT NULL,
                        received_at INTEGER NOT NULL,
                        bot_id TEXT NOT NULL,
                        group_id TEXT NOT NULL,
                        group_name TEXT NOT NULL DEFAULT '',
                        user_id TEXT NOT NULL,
                        user_name TEXT NOT NULL,
                        message_id TEXT NOT NULL,
                        text TEXT NOT NULL,
                        is_command INTEGER NOT NULL,
                        command TEXT NOT NULL,
                        is_tome INTEGER NOT NULL,
                        segments TEXT NOT NULL
                    );
                    CREATE UNIQUE INDEX IF NOT EXISTS messages_delivery
                        ON messages(bot_id, group_id, message_id, time)
                        WHERE message_id <> '';
                    CREATE INDEX IF NOT EXISTS messages_group
                        ON messages(bot_id, group_id, id DESC);
                    CREATE INDEX IF NOT EXISTS messages_group_id
                        ON messages(group_id, id DESC);
                    CREATE INDEX IF NOT EXISTS messages_command
                        ON messages(is_command, id DESC);
                    CREATE INDEX IF NOT EXISTS messages_received
                        ON messages(received_at);
                    CREATE TABLE IF NOT EXISTS sent_messages (
                        request_id TEXT PRIMARY KEY,
                        bot_id TEXT NOT NULL,
                        group_id TEXT NOT NULL,
                        group_name TEXT NOT NULL DEFAULT '',
                        text TEXT NOT NULL,
                        status TEXT NOT NULL,
                        detail TEXT NOT NULL,
                        message_id TEXT NOT NULL DEFAULT '',
                        created_at INTEGER NOT NULL,
                        updated_at INTEGER NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS sent_messages_created
                        ON sent_messages(created_at);
                    """
                )
                connection.execute(
                    "INSERT OR IGNORE INTO metadata(key, value) VALUES ('recording_since', ?)",
                    (str(int(time.time())),),
                )
                # 上次进程中断的请求不能直接重发：QQ 可能已经收到，只是回执没保存。
                connection.execute(
                    "UPDATE sent_messages SET status='unknown', detail=? WHERE status='pending'",
                    ("机器人曾重启，无法确认这次发送结果，请先查看目标群。",),
                )
                self._prune(connection)

    # 请求编号是网页一次发送操作的稳定身份；先持久化占位，再允许实际调用 QQ。
    # 重复编号返回已有回执而不重发，重启后也能查询；占位不能证明 QQ 已送达。
    def reserve_send(self, request_id: str, bot_id: str, group_id: str, text: str):
        """先写入发送编号，再调用 QQ；相同编号不会重复发送，即使网页重新连接。"""
        with self._lock, self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM sent_messages WHERE request_id=?", (request_id,)).fetchone()
            if row:
                if (row["bot_id"], row["group_id"], row["text"]) != (bot_id, group_id, text):
                    raise ValueError("同一发送编号不能用于不同的目标或内容。")
                return False, dict(row)
            now = int(time.time())
            connection.execute(
                """INSERT INTO sent_messages
                   (request_id,bot_id,group_id,text,status,detail,created_at,updated_at)
                   VALUES (?,?,?,?,'pending',?,?,?)""",
                (request_id, bot_id, group_id, text, "正在发送，请等待回执。", now, now),
            )
            row = connection.execute("SELECT * FROM sent_messages WHERE request_id=?", (request_id,)).fetchone()
            return True, dict(row)

    # 把发送编号的状态、消息 ID 和可读失败说明写回，返回保存后的记录。
    # 发送成功但确认写入失败仍可能出现结果未知，需要查询/核对，不应自动生成新编号重发。
    def finish_send(self, request_id: str, status: str, detail: str, message_id: str = "", group_name: str = ""):
        # 网页取消请求时，先发起的 SQLite 写入可能仍在工作。明确回执不可被稍后的
        # “未知”覆盖，先写入的“未知”仍允许后到的 QQ 确认补全。
        with self._lock, self._connection() as connection:
            connection.execute(
                """UPDATE sent_messages SET status=?,detail=?,message_id=?,group_name=?,updated_at=?
                   WHERE request_id=? AND status IN ('pending','unknown')""",
                (status, detail, message_id, group_name[:200], int(time.time()), request_id),
            )
            row = connection.execute("SELECT * FROM sent_messages WHERE request_id=?", (request_id,)).fetchone()
            return dict(row) if row else None

    # 按网页发送编号读取持久化回执，没有记录返回 None；这个查询本身不会再调用 QQ 发送。
    def get_send(self, request_id: str):
        with self._lock, self._connection() as connection:
            self._prune(connection)
            row = connection.execute("SELECT * FROM sent_messages WHERE request_id=?", (request_id,)).fetchone()
            return dict(row) if row else None

    def get_message(self, record_id: int):
        """附件查询必须从已有记录出发，不能让网页随意指定 QQ 消息 ID。"""
        with self._lock, self._connection() as connection:
            self._prune(connection)
            row = connection.execute("SELECT * FROM messages WHERE id=?", (record_id,)).fetchone()
            return self._message_dict(row) if row else None

    @staticmethod
    def _upsert_group(connection: sqlite3.Connection, bot_id: str, group_id: str, group_name: str) -> None:
        # 有些消息事件只带群号。空名称不能覆盖连接时从 QQ 获取的真实群名。
        connection.execute(
            """INSERT INTO groups(bot_id, group_id, group_name) VALUES (?, ?, ?)
            ON CONFLICT(bot_id, group_id) DO UPDATE SET group_name =
                CASE WHEN excluded.group_name <> '' THEN excluded.group_name ELSE groups.group_name END""",
            (bot_id, group_id, group_name),
        )

    def add(self, record: dict[str, Any]) -> bool:
        """写入一条摘要，重复投递返回 False；成功写入后执行保留策略。"""
        with self._lock, self._connection() as connection:
            bot_id = str(record["bot_id"])
            group_id = str(record["group_id"])
            group_name = str(record.get("group_name") or "")[:200]
            self._upsert_group(connection, bot_id, group_id, group_name)
            cursor = connection.execute(
                """INSERT OR IGNORE INTO messages(
                    time, received_at, bot_id, group_id, group_name,
                    user_id, user_name, message_id, text, is_command, command, is_tome, segments
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    int(record["time"]), int(record["received_at"]), bot_id, group_id, group_name,
                    str(record.get("user_id") or ""), str(record.get("user_name") or ""),
                    str(record.get("message_id") or ""), str(record.get("text") or ""),
                    int(bool(record.get("is_command"))), str(record.get("command") or ""),
                    int(bool(record.get("is_tome"))),
                    json.dumps(record.get("segments", []), ensure_ascii=False, separators=(",", ":")),
                ),
            )
            added = cursor.rowcount > 0
            self._prune(connection)
            return added

    def update_groups(self, bot_id: str, groups: list[dict[str, Any]]) -> None:
        """缓存 QQ 群列表，让尚未收到消息的群也能出现在侧栏。"""
        with self._lock, self._connection() as connection:
            for group in groups:
                group_id = group.get("group_id")
                if group_id is None or str(group_id) == "":
                    continue
                self._upsert_group(
                    connection, str(bot_id), str(group_id), str(group.get("group_name") or "")[:200]
                )

    # 把 SQLite Row 转成页面需要的字典，并把布尔/附件 JSON 字段还原；不是读取原附件。
    @staticmethod
    def _message_dict(row: sqlite3.Row) -> dict[str, Any]:
        record = dict(row)
        record["is_command"] = bool(record["is_command"])
        record["is_tome"] = bool(record["is_tome"])
        record["segments"] = json.loads(record["segments"])
        return record

    # 以本地记录 ID 作为翻页游标；新的记录到来不会改变已返回旧页的边界。
    # 过滤值全部作为 SQL 参数传入；关键字中的 %、_ 和引号按普通文字处理。
    def messages(
        self,
        *,
        bot_id: str = "",
        group_id: str = "",
        kind: str = "all",
        q: str = "",
        before_id: int | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        """按消息 id 倒序翻页；所有筛选值通过参数传递，不拼进 SQL。"""
        conditions: list[str] = []
        parameters: list[Any] = []
        if bot_id:
            conditions.append("m.bot_id = ?")
            parameters.append(str(bot_id))
        if group_id:
            conditions.append("m.group_id = ?")
            parameters.append(str(group_id))
        if kind in ("command", "message"):
            conditions.append("m.is_command = ?")
            parameters.append(int(kind == "command"))
        if q:
            # instr 做字面子串搜索：用户输入 %、_ 或引号都有普通文字含义。
            conditions.append("(instr(m.text, ?) > 0 OR instr(m.user_name, ?) > 0 OR instr(m.user_id, ?) > 0)")
            parameters.extend((str(q), str(q), str(q)))
        if before_id is not None:
            conditions.append("m.id < ?")
            parameters.append(int(before_id))
        limit = min(200, max(1, int(limit)))
        where = " WHERE " + " AND ".join(conditions) if conditions else ""
        parameters.append(limit + 1)
        with self._lock, self._connection() as connection:
            # 无新消息的群也需要过期清理，不能只依赖 add() 被调用。
            self._prune(connection)
            rows = connection.execute(
                """SELECT m.id, m.time, m.received_at, m.bot_id, m.group_id,
                    COALESCE(NULLIF(g.group_name, ''), NULLIF(m.group_name, ''), m.group_id) AS group_name,
                    m.user_id, m.user_name, m.message_id, m.text,
                    m.is_command, m.command, m.is_tome, m.segments
                    FROM messages m LEFT JOIN groups g
                    ON g.bot_id = m.bot_id AND g.group_id = m.group_id"""
                + where + " ORDER BY m.id DESC LIMIT ?",
                parameters,
            ).fetchall()
        return {"items": [self._message_dict(row) for row in rows[:limit]], "has_more": len(rows) > limit}

    def overview(self) -> dict[str, Any]:
        """统计保留期内的消息；每个机器人在每个群拥有独立统计。"""
        with self._lock, self._connection() as connection:
            self._prune(connection)
            group_rows = connection.execute(
                """SELECT g.bot_id, g.group_id,
                    COALESCE(NULLIF(g.group_name, ''), g.group_id) AS group_name,
                    COUNT(m.id) AS message_count,
                    COALESCE(SUM(m.is_command), 0) AS command_count,
                    MAX(m.time) AS last_time
                    FROM groups g LEFT JOIN messages m
                    ON m.bot_id = g.bot_id AND m.group_id = g.group_id
                    GROUP BY g.bot_id, g.group_id
                    ORDER BY MAX(m.id) DESC, g.group_name, g.bot_id, g.group_id"""
            ).fetchall()
            stats = dict(connection.execute(
                """SELECT COUNT(*) AS message_count,
                    COALESCE(SUM(is_command), 0) AS command_count,
                    MAX(received_at) AS last_received_at FROM messages"""
            ).fetchone())
            stats["group_count"] = len(group_rows)
            since = connection.execute("SELECT value FROM metadata WHERE key = 'recording_since'").fetchone()
        return {
            "groups": [dict(row) for row in group_rows],
            "stats": stats,
            "recording_since": int(since["value"]) if since else None,
        }

    # 按收到消息的本地时间执行保留策略，不能相信外部事件时间来决定记录寿命。
    # 清理在当前事务内完成；未确认发送占位保留，以便网页断线后查询结果。
    def _prune(self, connection: sqlite3.Connection) -> None:
        # 按实际接收时间清理：QQ 事件自己的时间可能来自补发或时钟错误。
        """在当前数据库事务内按接收时间和条数清理记录，保留尚未确认的发送占位。"""
        cutoff = int(time.time()) - self.retention_days * 86_400
        connection.execute("DELETE FROM messages WHERE received_at < ?", (cutoff,))
        connection.execute("DELETE FROM sent_messages WHERE created_at < ? AND status <> 'pending'", (cutoff,))
        connection.execute(
            """DELETE FROM sent_messages WHERE request_id IN (
                SELECT request_id FROM sent_messages WHERE status <> 'pending'
                ORDER BY created_at DESC, request_id DESC LIMIT -1 OFFSET ?
            )""", (self.max_messages,),
        )
        # 留下最近接收的最多 N 条；同一秒收到多条消息时再用 id 判断先后。
        # 不使用 QQ 事件的 time，以免补发的旧消息挤掉真正刚收到的记录。
        connection.execute(
            """DELETE FROM messages WHERE id IN (
                SELECT id FROM messages ORDER BY received_at DESC, id DESC LIMIT -1 OFFSET ?
            )""",
            (self.max_messages,),
        )

    def prune(self) -> None:
        """提供给定时任务的显式清理入口。"""
        with self._lock, self._connection() as connection:
            self._prune(connection)
