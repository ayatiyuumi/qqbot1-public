"""把向量保存在 SQLite，提供精确检索和有效图索引上的近似检索。

这里不负责把文字或图片变成向量；调用方传入同一模型生成的数字列表。
先读 upsert/delete 了解向量与版本号，再读 rebuild_graph/_current_graph 了解索引，
最后看 search：有效图至少有 64 个节点且无 owner 过滤时用 Vamana，其余精确扫描。
构造 VectorStore 会建目录、打开数据库并初始化表；写入和建图都可能修改本地文件。
"""

from __future__ import annotations

import heapq
import math
import sqlite3
import zlib
from array import array
from collections import OrderedDict
from contextlib import closing, contextmanager
from pathlib import Path
from threading import RLock
from typing import Iterator

from .vamana import VamanaGraph


class VectorStore:
    """namespace 表示业务空间，model_id 表示模型版本，owner 支持按记录所属人过滤。

    向量更新会递增 revision；图只在版本一致时可用于搜索。内存最多保留四份图，
    数据库保存完整向量，因此图损坏或过期仍可逐条计算相似度。
    """

    def __init__(self, path: Path):
        self.path = Path(path)
        self._cache_lock = RLock()
        self._graph_cache: OrderedDict[tuple[str, str, int], VamanaGraph] = OrderedDict()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            # vectors 保存原始归一化向量；revisions 标识当前数据版本；graphs 保存索引快照。
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("""
                CREATE TABLE IF NOT EXISTS vectors (
                    namespace TEXT NOT NULL,
                    item_id TEXT NOT NULL,
                    owner TEXT NOT NULL DEFAULT '',
                    model_id TEXT NOT NULL,
                    dimensions INTEGER NOT NULL,
                    vector BLOB NOT NULL,
                    PRIMARY KEY (namespace, item_id)
                )
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS vectors_lookup
                ON vectors (namespace, model_id, owner)
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS vector_revisions (
                    namespace TEXT NOT NULL,
                    model_id TEXT NOT NULL,
                    revision INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (namespace, model_id)
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS vamana_graphs (
                    namespace TEXT NOT NULL,
                    model_id TEXT NOT NULL,
                    revision INTEGER NOT NULL,
                    point_count INTEGER NOT NULL,
                    graph BLOB NOT NULL,
                    PRIMARY KEY (namespace, model_id)
                )
            """)
            # 升级旧的 vectors.sqlite3 时，为已有向量补上版本号。
            db.execute("""
                INSERT OR IGNORE INTO vector_revisions (namespace, model_id, revision)
                SELECT namespace, model_id, 0 FROM vectors GROUP BY namespace, model_id
            """)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        """事务结束后显式关闭连接，Windows 才能释放数据库文件。"""
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            yield db

    @staticmethod
    def _revision(db: sqlite3.Connection, namespace: str, model_id: str) -> int:
        row = db.execute(
            "SELECT revision FROM vector_revisions WHERE namespace = ? AND model_id = ?",
            (namespace, model_id),
        ).fetchone()
        return row[0] if row else 0

    @staticmethod
    def _decode_vector(raw: bytes, dimensions: int) -> array | None:
        """精确检索和建图共用相同的字节格式。损坏的记录不能参与排名。"""
        values = array("f")
        if not isinstance(raw, bytes) or not raw or len(raw) != dimensions * values.itemsize:
            return None
        values.frombytes(raw)
        return values if all(map(math.isfinite, values)) else None

    def _cache_graph(self, key: tuple[str, str, int], graph: VamanaGraph) -> None:
        with self._cache_lock:
            self._graph_cache[key] = graph
            self._graph_cache.move_to_end(key)
            while len(self._graph_cache) > 4:
                self._graph_cache.popitem(last=False)

    @staticmethod
    def _normalize(values: list[float]) -> array:
        """拒绝空向量、无穷值和零向量，再转成单位长度的 float32。"""
        if not values:
            raise ValueError("向量不能为空")
        numbers = [float(value) for value in values]
        if not all(math.isfinite(value) for value in numbers):
            raise ValueError("向量只能包含有限数字")
        length = math.sqrt(sum(value * value for value in numbers))
        if not math.isfinite(length) or length == 0:
            raise ValueError("向量长度必须大于零")
        return array("f", (value / length for value in numbers))

    @staticmethod
    def _bump_revision(db: sqlite3.Connection, namespace: str, model_id: str) -> None:
        """每次修改向量都让对应图索引过期；旧图仍可用于诊断和重建。"""
        db.execute("""
            INSERT INTO vector_revisions (namespace, model_id, revision)
            VALUES (?, ?, 1)
            ON CONFLICT(namespace, model_id) DO UPDATE SET revision = revision + 1
        """, (namespace, model_id))

    def upsert(
        self, namespace: str, item_id: str, model_id: str,
        vector: list[float], owner: str = "",
    ) -> None:
        """新增或覆盖一条记录；同一个 namespace + item_id 只保留最新模型。"""
        if not namespace or not item_id or not model_id:
            raise ValueError("namespace、item_id 和 model_id 不能为空")
        normalized = self._normalize(vector)
        with self._connect() as db:
            # 先拿写锁，使维度检查与写入成为一个完整操作。
            db.execute("BEGIN IMMEDIATE")
            old = db.execute(
                "SELECT model_id FROM vectors WHERE namespace = ? AND item_id = ?",
                (namespace, item_id),
            ).fetchone()
            row = db.execute(
                "SELECT dimensions FROM vectors WHERE namespace = ? AND model_id = ? LIMIT 1",
                (namespace, model_id),
            ).fetchone()
            if row and row[0] != len(normalized):
                raise ValueError("同一模型的向量维度不一致，请使用新的 model_id")
            db.execute("""
                INSERT INTO vectors (namespace, item_id, owner, model_id, dimensions, vector)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(namespace, item_id) DO UPDATE SET
                    owner = excluded.owner,
                    model_id = excluded.model_id,
                    dimensions = excluded.dimensions,
                    vector = excluded.vector
            """, (namespace, item_id, owner, model_id, len(normalized), normalized.tobytes()))
            self._bump_revision(db, namespace, model_id)
            if old and old[0] != model_id:
                self._bump_revision(db, namespace, old[0])

    def delete(self, namespace: str, item_id: str) -> None:
        """删除向量；重复删除也不会报错。"""
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute(
                "SELECT model_id FROM vectors WHERE namespace = ? AND item_id = ?",
                (namespace, item_id),
            ).fetchone()
            db.execute(
                "DELETE FROM vectors WHERE namespace = ? AND item_id = ?",
                (namespace, item_id),
            )
            if old:
                self._bump_revision(db, namespace, old[0])

    def contains(self, namespace: str, item_id: str, model_id: str) -> bool:
        """判断一条记录是否已用当前模型建立索引。"""
        with self._connect() as db:
            return db.execute(
                "SELECT 1 FROM vectors WHERE namespace = ? AND item_id = ? AND model_id = ?",
                (namespace, item_id, model_id),
            ).fetchone() is not None

    def count(self, namespace: str, model_id: str) -> int:
        """返回指定范围内使用当前模型的向量数。"""
        with self._connect() as db:
            return db.execute(
                "SELECT COUNT(*) FROM vectors WHERE namespace = ? AND model_id = ?",
                (namespace, model_id),
            ).fetchone()[0]

    def graph_status(self, namespace: str, model_id: str) -> str:
        """返回 ready、stale 或 missing，供命令显示索引状态。"""
        with self._connect() as db:
            row = db.execute("""
                SELECT g.revision, r.revision FROM vamana_graphs AS g
                JOIN vector_revisions AS r USING (namespace, model_id)
                WHERE g.namespace = ? AND g.model_id = ?
            """, (namespace, model_id)).fetchone()
        if row is None:
            return "missing"
        return "ready" if row[0] == row[1] else "stale"

    def rebuild_graph(self, namespace: str, model_id: str) -> int | None:
        """从 SQLite 重建 Vamana；构图期间有新写入则放弃旧快照。"""
        with self._connect() as db:
            # 版本号与向量必须来自同一份读快照。
            db.execute("BEGIN")
            revision = self._revision(db, namespace, model_id)
            rows = db.execute("""
                SELECT item_id, dimensions, vector FROM vectors
                WHERE namespace = ? AND model_id = ? ORDER BY item_id
            """, (namespace, model_id)).fetchall()

        # 读出一份数据后在数据库连接外构图，避免长时间占住写锁。
        items = []
        for item_id, dimensions, raw in rows:
            vector = self._decode_vector(raw, dimensions)
            if vector is None:
                raise ValueError("向量内容或维度无效，未发布新图")
            items.append((item_id, tuple(vector)))
        if not items:
            return 0
        graph = VamanaGraph.build(items)
        payload = graph.to_bytes()

        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            current = self._revision(db, namespace, model_id)
            # 构图期间可能新增/删除图片；版本变化时不发布过期图，None 表示需稍后重建。
            if current != revision:
                return None
            db.execute("""
                INSERT INTO vamana_graphs (namespace, model_id, revision, point_count, graph)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(namespace, model_id) DO UPDATE SET
                    revision = excluded.revision,
                    point_count = excluded.point_count,
                    graph = excluded.graph
            """, (namespace, model_id, revision, len(items), payload))

        self._cache_graph((namespace, model_id, revision), graph)
        return len(items)

    def _current_graph(self, namespace: str, model_id: str) -> VamanaGraph | None:
        """只返回与当前向量版本一致的图；损坏时由精确检索兜底。"""
        with self._connect() as db:
            row = db.execute("""
                SELECT g.revision, g.point_count FROM vamana_graphs AS g
                JOIN vector_revisions AS r USING (namespace, model_id)
                WHERE g.namespace = ? AND g.model_id = ? AND g.revision = r.revision
            """, (namespace, model_id)).fetchone()
        # 少量向量直接精确比较更简单；过期图也不会进入后续缓存查找。
        if row is None or row[1] < 64:
            return None
        key = (namespace, model_id, row[0])
        with self._cache_lock:
            graph = self._graph_cache.get(key)
            if graph is not None:
                self._graph_cache.move_to_end(key)
                return graph
        # 先用内存图，未命中才解压数据库快照；解压失败返回 None 走精确检索。
        try:
            with self._connect() as db:
                raw = db.execute("""
                    SELECT g.graph FROM vamana_graphs AS g
                    JOIN vector_revisions AS r USING (namespace, model_id)
                    WHERE g.namespace = ? AND g.model_id = ? AND g.revision = ? AND g.revision = r.revision
                """, (namespace, model_id, row[0])).fetchone()
            if raw is None:
                return None
            graph = VamanaGraph.from_bytes(raw[0])
        except (ValueError, KeyError, TypeError, OverflowError, RecursionError, zlib.error):
            return None
        if len(graph.ids) != row[1]:
            return None
        self._cache_graph(key, graph)
        return graph

    def search(
        self, namespace: str, model_id: str, query: list[float],
        limit: int = 20, owner: str | None = None,
    ) -> list[tuple[str, float]]:
        """返回 (item_id, 余弦相似度)，分数从高到低。"""
        if limit <= 0:
            return []
        target = self._normalize(query)
        # 有新写入时图索引会过期；有 owner 过滤时精确扫描可保证过滤结果完整。
        if owner is None:
            graph = self._current_graph(namespace, model_id)
            if graph is not None:
                return graph.search(tuple(target), limit)
        sql = "SELECT item_id, dimensions, vector FROM vectors WHERE namespace = ? AND model_id = ?"
        params: list[str] = [namespace, model_id]
        if owner is not None:
            sql += " AND owner = ?"
            params.append(owner)
        # 单位向量的点积就是余弦相似度；SQL 先限制空间/模型/所属人，再比较数字。
        def scores(rows: sqlite3.Cursor) -> Iterator[tuple[str, float]]:
            for item_id, dimensions, raw in rows:
                if dimensions != len(target):
                    continue
                candidate = self._decode_vector(raw, dimensions)
                if candidate is not None:
                    yield item_id, sum(left * right for left, right in zip(target, candidate))

        with self._connect() as db:
            # 同分沿用查询顺序。只保留排名靠前的 limit 项，不给全表分数排序。
            return heapq.nlargest(limit, scores(db.execute(sql, params)), key=lambda item: item[1])
