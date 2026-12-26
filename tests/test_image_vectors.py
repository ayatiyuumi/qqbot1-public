"""验证图库能把已有描述写进向量存储，再按群和存图者搜索。"""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import nonebot

nonebot.init()

from src.plugins.image_store import config, embeddings  # noqa: E402


class ImageVectorTests(unittest.IsolatedAsyncioTestCase):
    async def test_index_search_and_delete_existing_description(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            async def fake_embed(text: str) -> list[float]:
                return [1.0, 0.0] if "猫" in text else [0.0, 1.0]

            settings = {
                "base_url": "http://local.test/v1",
                "model": "test-model",
                "api_key": "",
            }
            with (
                patch.object(config, "VECTOR_FILE", Path(folder) / "vectors.sqlite3"),
                patch.object(config, "get_embedding_config", return_value=settings),
                patch.object(embeddings, "embed_text", side_effect=fake_embed),
            ):
                embeddings._store.cache_clear()
                try:
                    cat = {
                        "scope": "group:1", "id": "cat", "saved_by": "alice",
                        "description": "一只猫在睡觉", "tags": ["宠物"],
                    }
                    dog = {
                        "scope": "group:1", "id": "dog", "saved_by": "bob",
                        "description": "一只狗在跑步", "tags": ["宠物"],
                    }
                    private = {
                        "scope": "private:1", "id": "secret", "saved_by": "alice",
                        "description": "一只猫", "tags": [],
                    }
                    for rec in (cat, dog, private):
                        self.assertTrue(await embeddings.index_record(rec))

                    self.assertEqual(await embeddings.count("group:1"), 2)
                    self.assertTrue(await embeddings.is_indexed(cat))
                    self.assertEqual(
                        [item_id for item_id, _ in await embeddings.search("group:1", "猫")],
                        ["cat", "dog"],
                    )
                    self.assertEqual(
                        [item_id for item_id, _ in await embeddings.search(
                            "group:1", "猫", owner="alice"
                        )],
                        ["cat"],
                    )
                    await embeddings.delete("group:1", "cat")
                    self.assertEqual(await embeddings.count("group:1"), 1)
                    self.assertEqual(await embeddings.count("private:1"), 1)
                finally:
                    embeddings._store.cache_clear()


if __name__ == "__main__":
    unittest.main()
