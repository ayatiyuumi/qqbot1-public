"""Vamana 近邻图：随机初始图、两轮 GreedySearch 与 RobustPrune。

按 DiskANN 论文的构图步骤实现，供小型本地图索引使用。这里把图和向量一起
缓存在内存；不是微软 DiskANN 的 SSD 优化实现。原始向量仍由 SQLite 保存。

向量表示模型提取的数字特征，节点是图片记录，边是可继续搜索的邻居编号。
build 建图，search 从入口沿邻居找近似相似项，to_bytes/from_bytes 保存和恢复图。
输入向量应已归一化且来自同一模型；本模块只计算内存数据，不生成向量或访问数据库。
"""

from __future__ import annotations

import json
import math
import random
import zlib
from dataclasses import dataclass


def _check_vectors(vectors: list) -> None:
    dimensions = None
    for row in vectors:
        if not isinstance(row, list) or not row or (dimensions is not None and len(row) != dimensions):
            raise ValueError("Vamana 图向量维度不一致")
        if any(type(value) not in (float, int) or not math.isfinite(value) for value in row):
            raise ValueError("Vamana 图向量数值无效")
        dimensions = len(row)


def _distance(left: tuple[float, ...], right: tuple[float, ...]) -> float:
    """输入已归一化，1 - 点积即余弦距离。"""
    return max(0.0, 1.0 - sum(a * b for a, b in zip(left, right)))


def _greedy_search(
    vectors: tuple[tuple[float, ...], ...],
    neighbors: list[set[int]] | tuple[tuple[int, ...], ...],
    start: int, query: tuple[float, ...], beam: int,
) -> tuple[list[int], set[int]]:
    """返回搜索候选和走访过的全部节点；构图需要后者。"""
    distances: dict[int, float] = {}

    def distance(index: int) -> float:
        if index not in distances:
            distances[index] = _distance(vectors[index], query)
        return distances[index]

    candidates = {start}
    visited: set[int] = set()
    # 从候选中最近的未走访节点展开邻居，候选超出 beam 时只保留较近的部分。
    # visited 保留走过的全部节点，即使它后来被候选上限淘汰，构图仍能利用它。
    while True:
        unexplored = candidates - visited
        if not unexplored:
            break
        current = min(unexplored, key=distance)
        visited.add(current)
        candidates.update(neighbors[current])
        if len(candidates) > beam:
            candidates = set(sorted(candidates, key=distance)[:beam])
    return sorted(candidates, key=distance), visited


def _robust_prune(
    point: int, candidates: set[int], neighbors: list[set[int]],
    vectors: tuple[tuple[float, ...], ...], alpha: float, degree: int,
) -> None:
    """选近邻并移除由已选节点覆盖的候选，保留少量长距离边。"""
    remaining = (candidates | neighbors[point]) - {point}
    selected: set[int] = set()
    # 每轮选一个最近邻，再去掉由这个邻居已充分覆盖的候选。
    # alpha 越大，覆盖条件越难满足，可能保留更多连接不同区域的边。
    while remaining and len(selected) < degree:
        nearest = min(remaining, key=lambda node: _distance(vectors[point], vectors[node]))
        selected.add(nearest)
        remaining.remove(nearest)
        remaining = {
            node for node in remaining
            if alpha * _distance(vectors[nearest], vectors[node])
            > _distance(vectors[point], vectors[node])
        }
    neighbors[point] = selected


@dataclass(frozen=True)
class VamanaGraph:
    """图的不可变快照；neighbors 保存节点下标，ids 把下标还原成业务记录 ID。"""
    ids: tuple[str, ...]
    vectors: tuple[tuple[float, ...], ...]
    neighbors: tuple[tuple[int, ...], ...]
    start: int

    @classmethod
    def build(
        cls, items: list[tuple[str, tuple[float, ...]]],
        degree: int = 16, build_beam: int = 32, alpha: float = 1.2,
    ) -> VamanaGraph:
        """用固定随机种子构图，便于重建和测试。"""
        if degree < 1 or build_beam < 1 or alpha < 1:
            raise ValueError("Vamana 参数必须满足 degree、build_beam >= 1 且 alpha >= 1")
        if not items:
            return cls((), (), (), 0)
        ids = tuple(item_id for item_id, _ in items)
        vectors = tuple(vector for _, vector in items)
        dimensions = len(vectors[0])
        if not dimensions or any(len(vector) != dimensions for vector in vectors):
            raise ValueError("所有向量必须有相同的非零维度")

        n = len(items)
        max_degree = min(degree, n - 1)
        rng = random.Random(42)
        # 起始图为固定种子的随机邻接表。抽样跳过当前节点，避免自己连自己。
        graph = [
            {candidate if candidate < node else candidate + 1
             for candidate in rng.sample(range(n - 1), max_degree)}
            for node in range(n)
        ]
        # 用离所有向量平均位置最近的节点作为公共搜索入口。
        center = tuple(sum(vector[d] for vector in vectors) / n for d in range(dimensions))
        start = min(range(n), key=lambda node: _distance(vectors[node], center))

        # 两轮构图：先用较严格的剪枝整理近邻，再按配置 alpha 留下更丰富的连接。
        for pass_alpha in (1.0, alpha):
            order = list(range(n))
            rng.shuffle(order)
            for point in order:
                _, visited = _greedy_search(vectors, graph, start, vectors[point], build_beam)
                _robust_prune(point, visited, graph, vectors, pass_alpha, max(1, max_degree))
                # 补反向边，让别人也能走到当前节点；超过度数上限则重新剪枝。
                for neighbor in tuple(graph[point]):
                    if point in graph[neighbor]:
                        continue
                    if len(graph[neighbor]) < max_degree:
                        graph[neighbor].add(point)
                    else:
                        _robust_prune(
                            neighbor, graph[neighbor] | {point}, graph,
                            vectors, pass_alpha, max_degree,
                        )

        return cls(ids, vectors, tuple(tuple(sorted(edges)) for edges in graph), start)

    def search(
        self, query: tuple[float, ...], limit: int, beam: int = 64,
    ) -> list[tuple[str, float]]:
        """近似查找；分数仍使用余弦相似度。"""
        if not self.ids or limit <= 0:
            return []
        if len(query) != len(self.vectors[0]):
            return []
        candidates, _ = _greedy_search(
            self.vectors, self.neighbors, self.start, query, max(limit, beam),
        )
        return [
            (self.ids[node], 1.0 - _distance(self.vectors[node], query))
            for node in candidates[:limit]
        ]

    def to_bytes(self) -> bytes:
        """压缩的 JSON 快照；不用 pickle，避免读取数据文件时执行任意代码。"""
        payload = {
            "version": 1,
            "ids": self.ids,
            "vectors": self.vectors,
            "neighbors": self.neighbors,
            "start": self.start,
        }
        return zlib.compress(json.dumps(payload, separators=(",", ":")).encode("utf-8"))

    @classmethod
    def from_bytes(cls, raw: bytes) -> VamanaGraph:
        """校验整张图的结构后才放进缓存。失败时存储层改用原始向量。"""
        payload = json.loads(zlib.decompress(raw))
        if not isinstance(payload, dict) or payload.get("version") != 1:
            raise ValueError("Vamana 图版本不受支持")
        ids, vectors, neighbors = (payload.get(key) for key in ("ids", "vectors", "neighbors"))
        if not all(isinstance(rows, list) for rows in (ids, vectors, neighbors)):
            raise ValueError("Vamana 图缺少数据")
        start = payload.get("start")
        n = len(ids)
        if type(start) is not int or not 0 <= start < max(n, 1) or len(vectors) != n or len(neighbors) != n:
            raise ValueError("Vamana 图数据不完整")
        if not all(isinstance(item, str) and item for item in ids) or len(set(ids)) != n:
            raise ValueError("Vamana 节点编号无效或重复")
        _check_vectors(vectors)
        for row in neighbors:
            if not isinstance(row, list) or any(type(node) is not int or not 0 <= node < n for node in row):
                raise ValueError("Vamana 图包含无效节点")
        return cls(tuple(ids), tuple(map(tuple, vectors)), tuple(map(tuple, neighbors)), start)
