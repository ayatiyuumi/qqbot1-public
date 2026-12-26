"""验证向量存储的持久化、隔离、排序和模型切换。"""

import json
import random
import zlib
from unittest.mock import patch
import tempfile
import unittest
import math
from pathlib import Path

from src.bot_core.vector_store import VectorStore
from src.bot_core.vamana import VamanaGraph


class VectorStoreTests(unittest.TestCase):
    def test_persistence_ranking_and_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "nested" / "vectors.sqlite3"
            store = VectorStore(path)
            store.upsert("group:1", "cat", "model-a", [1, 0], owner="alice")
            store.upsert("group:1", "dog", "model-a", [0.8, 0.6], owner="bob")
            store.upsert("group:2", "other", "model-a", [1, 0], owner="alice")
            store.upsert("group:1", "old-model", "model-b", [1, 0], owner="alice")

            reopened = VectorStore(path)
            self.assertEqual(reopened.count("group:1", "model-a"), 2)
            hits = reopened.search("group:1", "model-a", [1, 0])
            self.assertEqual([item_id for item_id, _ in hits], ["cat", "dog"])
            self.assertAlmostEqual(hits[0][1], 1.0)
            self.assertEqual(
                [item_id for item_id, _ in reopened.search(
                    "group:1", "model-a", [1, 0], owner="alice"
                )],
                ["cat"],
            )
            self.assertEqual(reopened.search("group:3", "model-a", [1, 0]), [])

    def test_upsert_replaces_old_model_and_delete_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            store = VectorStore(Path(folder) / "vectors.sqlite3")
            store.upsert("private:1", "item", "model-a", [1, 0])
            store.upsert("private:1", "item", "model-b", [0, 1])
            self.assertFalse(store.contains("private:1", "item", "model-a"))
            self.assertTrue(store.contains("private:1", "item", "model-b"))
            store.delete("private:1", "item")
            store.delete("private:1", "item")
            self.assertEqual(store.count("private:1", "model-b"), 0)

    def test_rejects_invalid_vectors_and_mismatched_dimensions(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            store = VectorStore(Path(folder) / "vectors.sqlite3")
            for values in ([], [0, 0], [float("nan"), 1], [float("inf"), 1]):
                with self.subTest(values=values), self.assertRaises(ValueError):
                    store.upsert("group:1", "bad", "model-a", values)
            store.upsert("group:1", "valid", "model-a", [1, 0])
            with self.assertRaises(ValueError):
                store.upsert("group:1", "wrong", "model-a", [1, 0, 0])
            self.assertEqual(store.search("group:1", "model-a", [1, 0, 0]), [])

    def test_top_k_matches_stable_full_sort_with_and_without_owner(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        store = VectorStore(Path(folder) / "items.db")
        rng = random.Random(5)
        for i in range(45):
            store.upsert("a", f"{i:02}", "m", [rng.randrange(-2, 3), 1], owner=str(i % 2))
        for owner in (None, "0", "1", "other"):
            full = store.search("a", "m", [1, 0], owner=owner, limit=100)
            self.assertEqual(full, sorted(full, key=lambda item: -item[1]))
            for k in (1, 2, 5, 19, 45):
                self.assertEqual(store.search("a", "m", [1, 0], limit=k, owner=owner), full[:k])

    def test_corrupt_bytes_do_not_hide_other_vectors(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        store = VectorStore(Path(folder) / "items.db")
        for name in ("a", "b"):
            store.upsert("g", name, "m", [1, 0])
        with store._connect() as db:
            db.execute("UPDATE vectors SET vector=? WHERE item_id='a'", (b"bad",))
        self.assertEqual(store.search("g", "m", [1, 0]), [("b", 1)])
        with self.assertRaises(ValueError):
            store.rebuild_graph("g", "m")
        self.assertEqual(store.graph_status("g", "m"), "missing")

    def test_concurrent_write_during_rebuild_prevents_publishing_stale_snapshot(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        store = VectorStore(Path(folder) / "items.db")
        store.upsert("g", "a", "m", [0, 1])
        build = VamanaGraph.build
        def mutate(items):
            store.upsert("g", "b", "m", [1, 0])
            return build(items)
        with patch.object(VamanaGraph, "build", side_effect=mutate):
            self.assertIsNone(store.rebuild_graph("g", "m"))
        self.assertEqual(store.graph_status("g", "m"), "missing")
        self.assertEqual(store.search("g", "m", [1, 0], 1), [("b", 1)])

    def test_corrupt_graph_falls_back_to_exact_without_adding_it_to_cache(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        store = VectorStore(Path(folder) / "items.db")
        store.upsert("g", "a", "m", [1, 0])
        valid = dict(version=1, ids=["a"], vectors=[[1, 0]], start=0, neighbors=[[]])
        payloads = [
            [], valid, dict(valid, vectors=[["invalid", 0]]), dict(valid, neighbors=[[0.5]]),
            dict(valid, start=True), dict(valid, vectors=[[math.inf, 1]]),
        ]
        for data in payloads:
            with self.subTest(data=data):
                blob = zlib.compress(json.dumps(data).encode())
                with store._connect() as db:
                    db.execute("""
                        INSERT OR REPLACE INTO vamana_graphs (namespace, model_id, revision, point_count, graph)
                        VALUES ('g','m',1,64,?)
                    """, (blob,))
                self.assertEqual(store.search("g", "m", [1, 0]), [("a", 1)])
                self.assertFalse(store._graph_cache)

    def test_vamana_persists_and_stale_graph_uses_exact_search(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "vectors.sqlite3"
            store = VectorStore(path)
            for index in range(96):
                angle = index * 2 * math.pi / 96
                store.upsert(
                    "group:1", f"point-{index}", "model-a",
                    [math.cos(angle), math.sin(angle)],
                )
            self.assertEqual(store.graph_status("group:1", "model-a"), "missing")
            self.assertEqual(store.rebuild_graph("group:1", "model-a"), 96)
            self.assertEqual(store.graph_status("group:1", "model-a"), "ready")

            reopened = VectorStore(path)
            self.assertEqual(
                reopened.search("group:1", "model-a", [1, 0], limit=1)[0][0],
                "point-0",
            )
            reopened.upsert("group:1", "closer", "model-a", [1, 0])
            self.assertEqual(reopened.graph_status("group:1", "model-a"), "stale")
            self.assertIn(
                reopened.search("group:1", "model-a", [1, 0], limit=2)[0][0],
                {"point-0", "closer"},
            )
            self.assertEqual(reopened.rebuild_graph("group:1", "model-a"), 97)
            self.assertEqual(reopened.graph_status("group:1", "model-a"), "ready")
            reopened.delete("group:1", "closer")
            self.assertEqual(reopened.graph_status("group:1", "model-a"), "stale")


if __name__ == "__main__":
    unittest.main()
