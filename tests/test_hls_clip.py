"""HLS 只取覆盖区间、不追外部密钥、不把网络清单交给 FFmpeg。"""
import asyncio
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
import httpx

from src.bot_core import hls_clip as hls, video_gif
from src.bot_core.video_gif import GifOptions

MANIFEST = "#EXTM3U\n#EXTINF:2,\na.ts\n#EXTINF:2,\nb.ts\n#EXTINF:2,\nc.ts\n#EXT-X-ENDLIST\n"


class HlsTests(unittest.IsolatedAsyncioTestCase):
    def test_playlist_resolves_relative_paths_and_master_variants(self):
        variants, segments = hls.parse_playlist(MANIFEST, "https://cdn.example/folder/video.m3u8")
        self.assertEqual(variants, [])
        self.assertEqual([s["start"] for s in segments], [0, 2, 4])
        self.assertEqual(segments[1]["url"], "https://cdn.example/folder/b.ts")
        variants, _ = hls.parse_playlist("#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=123,RESOLUTION=640x360\n360.m3u8\n", "https://cdn.example/master.m3u8")
        self.assertEqual(variants, [(360, "https://cdn.example/360.m3u8")])

    def test_encrypted_and_byterange_manifests_are_rejected(self):
        for marker in ('#EXT-X-KEY:METHOD=AES-128,URI="https://private/key"\n', '#EXT-X-BYTERANGE:1024@0\n'):
            with self.assertRaises(ValueError):
                hls.parse_playlist("#EXTM3U\n" + marker + "#EXTINF:2,\na.ts", "https://cdn.example/a.m3u8")

    async def test_only_covering_segments_download_and_start_adjusts(self):
        requested = []
        async def download(url, stream, headers, **kwargs):
            requested.append(url)
            return url, stream.write(b"segment")
        with tempfile.TemporaryDirectory() as folder, \
             patch.object(hls, "read_playlist", AsyncMock(return_value=(MANIFEST, "https://cdn.example/a.m3u8"))), \
             patch.object(hls, "write_media", side_effect=download):
            target = Path(folder) / "video.media"
            adjusted = await hls.download_clip("https://cdn.example/a.m3u8", target, GifOptions(2.5, 1, 320, 10))
            self.assertEqual(requested, ["https://cdn.example/b.ts"])
            self.assertEqual(adjusted.start, .5)
            self.assertEqual(target.read_bytes(), b"segment")

    async def test_clip_crossing_discontinuity_is_rejected_before_download(self):
        manifest = MANIFEST.replace("#EXTINF:2,\nb.ts", "#EXT-X-DISCONTINUITY\n#EXTINF:2,\nb.ts")
        with tempfile.TemporaryDirectory() as folder, \
             patch.object(hls, "read_playlist", AsyncMock(return_value=(manifest, "https://cdn.example/a.m3u8"))), \
             patch.object(hls, "write_media", AsyncMock()) as download:
            with self.assertRaises(ValueError):
                await hls.download_clip("https://cdn.example/a.m3u8", Path(folder) / "video", GifOptions(1, 3))
            download.assert_not_awaited()

    def test_invalid_duration_and_unsupported_storage_fail_before_network(self):
        for value in ("nan", "inf", "-1", "0", "60.1", ""):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "时长无效"):
                hls.parse_playlist(f"#EXTM3U\n#EXTINF:{value},\na.ts", "https://cdn.example/m")
        for tag in ("#EXT-X-SESSION-KEY:METHOD=UNKNOWN", "#EXT-X-KEY:METHOD=NONE-INVALID"):
            with self.subTest(tag=tag), self.assertRaisesRegex(ValueError, "加密"):
                hls.parse_playlist("#EXTM3U\n" + tag, "https://cdn.example/m")
        plain = MANIFEST.replace("#EXTM3U", "#EXTM3U\n#EXT-X-KEY:METHOD=NONE")
        self.assertEqual(len(hls.parse_playlist(plain, "https://cdn.example/m")[1]), 3)

    async def test_redirect_master_init_order_and_combined_byte_limit(self):
        requests = []
        source = "https://cdn.example/master"

        async def request(req):
            path = req.url.path
            requests.append(path)
            if path == "/master":
                return httpx.Response(302, headers={"location": "/folder/master.m3u8"})
            if path == "/folder/master.m3u8":
                return httpx.Response(200, text="#EXTM3U\n#EXT-X-STREAM-INF:RESOLUTION=640x360\nclip.m3u8")
            if path == "/folder/clip.m3u8":
                return httpx.Response(200, text=MANIFEST.replace("#EXTM3U", '#EXTM3U\n#EXT-X-MAP:URI="first"'))
            return httpx.Response(200, content=path.rsplit("/", 1)[-1].encode())

        real_client = httpx.AsyncClient
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(video_gif, "public_url", new_callable=AsyncMock) as validate,
            patch.object(video_gif, "first_available_proxy", return_value=""),
            patch.object(video_gif.httpx, "AsyncClient",
                         side_effect=lambda **kw: real_client(transport=httpx.MockTransport(request), **kw)),
        ):
            target = Path(folder) / "video"
            other = Path(folder) / "segment-0.media"
            other.write_bytes(b"keep")
            await hls.download_clip(source, target, GifOptions(1, 2))
            self.assertEqual(target.read_bytes(), b"firsta.tsb.ts")
            self.assertEqual(requests, ["/master", "/folder/master.m3u8", "/folder/clip.m3u8",
                                        "/folder/first", "/folder/a.ts", "/folder/b.ts"])
            self.assertEqual(validate.await_count, len(requests))
            self.assertEqual(other.read_bytes(), b"keep")
            with patch.object(hls, "MAX_INPUT", 8), self.assertRaisesRegex(ValueError, "片段超过"):
                await hls.download_clip(source, target, GifOptions(1, 2))
            self.assertEqual(target.read_bytes(), b"firsta.tsb.ts")
            self.assertEqual({p.name for p in Path(folder).iterdir()}, {"video", "segment-0.media"})

    async def test_cancellation_does_not_publish_partial_media(self):
        async def cancel(url, stream, headers, **kwargs):
            stream.write(b"partial")
            raise asyncio.CancelledError()

        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(hls, "read_playlist", return_value=(MANIFEST, "https://cdn.example/m")),
            patch.object(hls, "write_media", side_effect=cancel),
        ):
            target = Path(folder) / "video"
            target.write_bytes(b"original")
            with self.assertRaises(asyncio.CancelledError):
                await hls.download_clip("https://cdn.example/m", target, GifOptions(1, 3))
            self.assertEqual(target.read_bytes(), b"original")
            self.assertEqual(list(Path(folder).iterdir()), [target])
