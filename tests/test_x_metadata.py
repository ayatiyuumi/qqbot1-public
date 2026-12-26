"""只用模拟响应验证 X 接口参数。"""

from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from src.bot_core.shared_cache import TTLCache
from src.bot_core.x_metadata import load_metadata


class XMetadataTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.now = 0
        self.cache = TTLCache(1, 3600, clock=lambda: self.now)
        self.client = SimpleNamespace(get=AsyncMock())
        self.good = {"graphql": {}, "header": {"authorization": "Bearer synthetic"}}

    async def load(self, data, status=200):
        self.client.get.return_value = SimpleNamespace(status_code=status, json=lambda: data)
        return await load_metadata(
            self.client, self.cache, error=ValueError,
            unavailable="unavailable", invalid="invalid", missing_auth="missing",
        )

    async def test_success_expires_without_sliding(self):
        self.assertIs(await self.load(self.good), self.good)
        self.now = 3599
        self.assertIs(await self.load({}), self.good)
        self.client.get.assert_awaited_once()
        self.now = 3600
        with self.assertRaisesRegex(ValueError, "unavailable"):
            await self.load({}, 503)

    async def test_invalid_data_never_cached(self):
        for bad, reason in (([], "invalid"), ({"graphql": []}, "invalid"),
                            ({"graphql": {}, "header": ["unexpected"]}, "missing"),
                            ({"graphql": {}, "header": {"authorization": True}}, "missing")):
            with self.assertRaisesRegex(ValueError, reason):
                await self.load(bad)
            self.assertEqual(len(self.cache), 0)
        self.assertIs(await self.load(self.good), self.good)
