"""图库图片获取回归；图片解析和 NapCat 都用受控替身，不访问网络。"""

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import nonebot


try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()

from src.plugins.image_store import storage  # noqa: E402


class ImageStoreImageFetchTests(unittest.IsolatedAsyncioTestCase):
    async def test_usable_url_does_not_call_napcat(self) -> None:
        bot = SimpleNamespace(get_image=AsyncMock())
        seg = SimpleNamespace(data={"file": "opaque-image-id", "url": "https://image.test/a"})
        with patch.object(storage, "_resolve_file_ref", side_effect=[None, b"picture"]) as resolve:
            self.assertEqual(await storage._get_image_bytes(bot, seg), b"picture")
        bot.get_image.assert_not_awaited()
        self.assertEqual([call.args[0] for call in resolve.await_args_list], [
            "opaque-image-id", "https://image.test/a",
        ])

    async def test_inline_picture_returns_without_calling_napcat(self) -> None:
        bot = SimpleNamespace(get_image=AsyncMock())
        seg = SimpleNamespace(data={"file": "base64://cGljdHVyZQ=="})
        self.assertEqual(await storage._get_image_bytes(bot, seg), b"picture")
        bot.get_image.assert_not_awaited()

    async def test_failed_direct_references_fall_back_to_api_file(self) -> None:
        bot = SimpleNamespace(get_image=AsyncMock(return_value={"file": "base64://cGljdHVyZQ=="}))
        seg = SimpleNamespace(data={"file": "opaque-image-id"})
        with patch.object(storage, "_resolve_file_ref", side_effect=[None, b"picture"]):
            self.assertEqual(await storage._get_image_bytes(bot, seg), b"picture")
        bot.get_image.assert_awaited_once_with(file="opaque-image-id")

    async def test_api_url_is_supported_and_repeated_references_are_skipped(self) -> None:
        bot = SimpleNamespace(get_image=AsyncMock(return_value={
            "file": "https://image.test/expired", "url": "https://image.test/fresh",
        }))
        seg = SimpleNamespace(data={
            "file": "https://image.test/expired", "url": "https://image.test/expired",
        })
        with patch.object(storage, "_resolve_file_ref", side_effect=[None, b"picture"]) as resolve:
            self.assertEqual(await storage._get_image_bytes(bot, seg), b"picture")
        self.assertEqual([call.args[0] for call in resolve.await_args_list], [
            "https://image.test/expired", "https://image.test/fresh",
        ])

    async def test_stalled_api_is_cancelled_by_the_wait_timeout(self) -> None:
        cancelled = asyncio.Event()

        async def stalled_api(**kwargs):
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        # 缩短等待时间让测试很快结束，同时核对生产代码确实设置了 15 秒上限。
        original_wait_for = asyncio.wait_for

        async def short_wait_for(awaitable, timeout):
            self.assertEqual(timeout, 15.0)
            return await original_wait_for(awaitable, timeout=0.01)

        bot = SimpleNamespace(get_image=stalled_api)
        seg = SimpleNamespace(data={"file": "opaque-image-id"})
        with (
            patch.object(storage, "_resolve_file_ref", return_value=None),
            patch.object(storage.qq_image.asyncio, "wait_for", side_effect=short_wait_for),
        ):
            with self.assertRaisesRegex(ValueError, "无法获取图片内容"):
                await storage._get_image_bytes(bot, seg)
        self.assertTrue(cancelled.is_set())


if __name__ == "__main__":
    unittest.main()
