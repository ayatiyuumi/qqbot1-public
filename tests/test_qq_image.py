"""只用合成图片、临时文件和模拟适配器验证公共取图逻辑。"""

import asyncio
import base64
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from src.bot_core import qq_image, saucenao


class ImageFetchTests(unittest.IsolatedAsyncioTestCase):
    def test_attachment_then_quote_and_broken_quote(self):
        image = SimpleNamespace(type="image")
        other = SimpleNamespace(type="image")
        event = SimpleNamespace(get_message=lambda: [image, other], reply=SimpleNamespace(message=[other]))
        self.assertIs(qq_image.first_image(event), image)
        event.get_message = lambda: []
        self.assertIs(qq_image.first_image(event), other)
        event.reply.message = 1
        self.assertIsNone(qq_image.first_image(event))

    async def test_forwarded_dict_uses_url_and_avoids_adapter(self):
        bot = SimpleNamespace(get_image=AsyncMock())
        resolve = AsyncMock(return_value=b"picture")
        segment = {"data": {"url": "link", "file": "key"}}
        data = await qq_image.image_bytes(bot, segment, resolve, error="未取得图片")
        self.assertEqual(data, b"picture")
        resolve.assert_awaited_once_with("link")
        bot.get_image.assert_not_awaited()

    async def test_cancelled_adapter_call_is_not_a_missing_image(self):
        bot = SimpleNamespace(get_image=AsyncMock(side_effect=asyncio.CancelledError))
        with self.assertRaises(asyncio.CancelledError):
            await qq_image.image_bytes(bot, {"data": {"file": "key"}}, AsyncMock(return_value=None), error="失败")

    async def test_reverse_search_direct_reference_cannot_read_local_file(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "sample.png"
            path.write_bytes(b"sample")
            raw = path.as_uri()

            async def resolve(ref, trusted_local=False):
                return await saucenao.resolve_ref(
                    ref, trusted_local=trusted_local, max_bytes=1024, timeout=20, qq_only=True,
                )

            self.assertIsNone(await resolve(raw))
            bot = SimpleNamespace(get_image=AsyncMock(return_value={"file": raw}))
            data = await qq_image.image_bytes(
                bot, {"data": {"file": "media-id"}}, resolve,
                api_resolve=lambda ref: resolve(ref, trusted_local=True), error="无法读取",
            )
            bot.get_image.assert_awaited_once()
            self.assertEqual(data, b"sample")

    async def test_paths_are_only_read_from_adapter_file_response(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "sample 测试.png"
            path.write_bytes(b"picture")
            bot = SimpleNamespace(get_image=AsyncMock(return_value={"file": path.as_uri()}))
            for raw in (str(path), path.as_uri(), "../sample", r"\\share\sample.png"):
                with self.subTest(raw=raw), self.assertRaisesRegex(ValueError, "未取得图片"):
                    await qq_image.image_bytes(
                        bot, {"data": {"file": raw, "url": raw}}, qq_image.resolve_ref, error="未取得图片",
                    )
            bot.get_image.assert_not_awaited()
            data = await qq_image.image_bytes(
                bot, {"data": {"file": "opaque"}}, qq_image.resolve_ref, error="未取得图片",
            )
            self.assertEqual(data, b"picture")
            bot.get_image.return_value = {"url": path.as_uri()}
            with self.assertRaisesRegex(ValueError, "未取得图片"):
                await qq_image.image_bytes(bot, {"data": {"file": "opaque"}}, qq_image.resolve_ref, error="未取得图片")

    async def test_empty_link_uses_adapter_instead_of_dropping_the_image(self):
        bot = SimpleNamespace(get_image=AsyncMock(return_value={"file": "base64://YWJj"}))
        segment = {"data": {"url": "https://example.invalid/empty", "file": "opaque"}}
        resolve = AsyncMock(side_effect=[b"", None, b"abc"])
        self.assertEqual(await qq_image.image_bytes(bot, segment, resolve, error="空图片"), b"abc")
        bot.get_image.assert_awaited_once()

    async def test_stream_rejects_html_and_bounds_the_download(self):
        def send(request):
            if request.url.path == "/error":
                return httpx.Response(200, text="<html>expired</html>", headers={"Content-Type": "text/html"})
            return httpx.Response(200, content=b"1234")

        async with httpx.AsyncClient(transport=httpx.MockTransport(send)) as client:
            self.assertIsNone(await qq_image.download_image(client, "https://example.invalid/error"))
            url = "https://example.invalid/photo"
            self.assertEqual(await qq_image.download_image(client, url, limit=4), b"1234")
            with self.assertRaisesRegex(ValueError, "图片太大"):
                await qq_image.download_image(client, url, limit=3)
        with self.assertRaisesRegex(ValueError, "图片太大"):
            await qq_image.resolve_ref(url, download=AsyncMock(return_value=b"1234"), limit=3)

    async def test_inline_image_data_uri_under_same_limits(self):
        ref = "data:image/png;base64,YWJj"
        self.assertEqual(await qq_image.resolve_ref(ref, limit=3), b"abc")
        with self.assertRaisesRegex(ValueError, "图片太大"):
            await qq_image.resolve_ref(ref, limit=2)
        self.assertIsNone(await qq_image.resolve_ref("data:text/plain;base64,YWJj"))
        self.assertIsNone(await qq_image.resolve_ref("base64://???"))

    async def test_malformed_and_oversized_base64(self):
        self.assertIsNone(await qq_image.resolve_ref("base64://???", strict=True))
        for size in (3, 16):
            ref = "base64://" + base64.b64encode(b"A" * size).decode()
            with self.assertRaisesRegex(ValueError, "图片太大"):
                await qq_image.resolve_ref(ref, limit=2, strict=True)
        self.assertEqual(await qq_image.resolve_ref("base64://YWI=", limit=2, strict=True), b"ab")

    async def test_api_failure_log_contains_neither_image_nor_exception_body(self):
        bot = SimpleNamespace(get_image=AsyncMock(side_effect=OSError("private-body")))
        segment = {"data": {"file": "private-id", "url": "private-link"}}
        with patch.object(qq_image.logger, "warning") as log, self.assertRaisesRegex(ValueError, "未读取"):
            await qq_image.image_bytes(bot, segment, AsyncMock(return_value=None), error="未读取")
        log.assert_called_once()
        self.assertNotIn("private", str(log.call_args))

    async def test_reverse_search_stream_is_bounded_and_qq_hosts_checked_before_fetch(self):
        client = httpx.AsyncClient(transport=httpx.MockTransport(lambda req: httpx.Response(200, content=b"1234")))
        opts = dict(max_bytes=3, timeout=20, trusted_local=False, qq_only=True)
        with patch.object(saucenao.httpx, "AsyncClient", return_value=client) as factory:
            self.assertIsNone(await saucenao.resolve_ref("https://example.invalid/a", **opts))
            factory.assert_not_called()
            with self.assertRaisesRegex(ValueError, "图片太大"):
                await saucenao.resolve_ref("https://gchat.qpic.cn/test.png", **opts)
            factory.assert_called_once_with(timeout=20, follow_redirects=False)


if __name__ == "__main__":
    unittest.main()
