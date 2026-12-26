"""新平台路由、真实 FFmpeg 裁片、下载上限与子进程取消；不访问 QQ。"""
import asyncio
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch, AsyncMock
import httpx
import imageio_ffmpeg
from PIL import Image
from io import BytesIO
from src.bot_core import platform_media as platforms, video_gif as gif
from src.bot_core.media_process import run_process


class PlatformTests(unittest.TestCase):
    def test_routes_are_specific_and_playlists_do_not_match(self):
        valid = {"youtube": "https://youtu.be/abcdefghijk", "acfun": "https://www.acfun.cn/v/ac123",
                 "kuaishou": "https://v.kuaishou.com/Abc123"}
        for platform, url in valid.items():
            self.assertIsNotNone(platforms.classify(platform, url))
            self.assertIsNone(platforms.classify(platform, url.replace("https://", "file://")))
        for url in ("https://youtube.com/playlist?list=x", "https://youtube.com/channel/a", "https://youtube.com.evil.com/watch?v=abcdefghijk"):
            self.assertIsNone(platforms.classify("youtube", url))

    def test_kuaishou_public_json_video_and_atlas(self):
        photo = {"caption": "作品标题", "userName": "作者", "duration": 5000,
            "coverUrls": [{"url": "https://p.kwimgs.com/cover.jpg"}],
            "mainMvUrls": [{"url": "https://v.kwimgs.com/video.mp4"}],
            "ext_params": {"atlas": {"cdnList": [{"cdn": "p.kwimgs.com"}], "list": ["a.jpg", "b.jpg"]}}}
        document = '<script>window.INIT_STATE = ' + json.dumps({"key": {"photo": photo}}) + ';</script>'
        result = platforms.kuaishou_state(document, "https://www.kuaishou.com/short-video/a")
        self.assertEqual(result.title, "作品标题")
        self.assertEqual(result.duration, 5)
        self.assertEqual(len(result.images), 3)
        self.assertEqual(result.video_url, "https://v.kwimgs.com/video.mp4")
        with self.assertRaises(ValueError):
            platforms.kuaishou_state("<html>login</html>", result.url)

    def test_video_selection_skips_large_live_and_manifests(self):
        result = {"formats": [{"url": "https://cdn/manifest", "protocol": "m3u8_native", "ext": "mp4"},
            {"url": "https://cdn/huge", "ext": "mp4", "filesize": 50 * 1024**2},
            {"url": "https://cdn/480", "ext": "mp4", "height": 480, "vcodec": "h264"},
            {"url": "https://cdn/720", "ext": "mp4", "height": 720}]}
        self.assertEqual(platforms.select_video(result), "https://cdn/480")
        result["is_live"] = True
        self.assertEqual(platforms.select_video(result), "")

    def test_selection_prefers_direct_video_then_falls_back_to_hls_in_source_order(self):
        stream = {"url": "https://cdn/stream", "protocol": "m3u8_native", "height": 480}
        direct = {"url": "https://cdn/direct", "ext": "webm", "height": 720, "filesize_approx": 40 * 1024**2}
        formats = [stream, {**stream, "url": "https://cdn/tied"}, direct]
        self.assertEqual(platforms.select_video({"formats": formats}), direct["url"])
        direct["filesize_approx"] += 1
        self.assertEqual(platforms.select_video({"formats": formats}), stream["url"])
        self.assertEqual(platforms.select_video({**stream, "vcodec": "none"}), "")

    def test_video_metadata_survives_missing_and_inconsistent_fields(self):
        result = platforms.kuaishou_state(
            'window.INIT_STATE={"x":{"photo":{"duration":"?", "ext_params":[],"mainMvUrls":[{"url":"https://example.invalid/a.mp4"}]}}}</script>',
            "https://www.kuaishou.com/short-video/a",
        )
        self.assertIsNone(result.duration)
        self.assertTrue(result.video_url.endswith(".mp4"))
        self.assertEqual(platforms.select_video({"formats": 3}), "")
        formats = [None, {"url": "https://cdn/large", "ext": "mp4", "filesize": "999999999"},
                   {"url": "https://cdn/small", "ext": "mp4", "filesize": "82", "height": "480"}]
        self.assertEqual(platforms.select_video({"formats": formats}), "https://cdn/small")
        entry = {"url": "https://cdn/seg", "protocol": "m3u8_native", "duration": 0}
        result = platforms.video_metadata(entry, "bilibili", "https://www.bilibili.com/video/av12")
        self.assertEqual(result.video_protocol, "m3u8_native")
        self.assertIsNone(result.duration)
        self.assertEqual(result.identity, "bilibili:av12")

    def test_time_formats_and_incomplete_options(self):
        for text in ("1:75", "1:-1", "-1:61", "1.5:3", "2:60", "0 1 --文字", "0 2 --fps 6 --帧率 7"):
            with self.subTest(value=text), self.assertRaises(ValueError):
                gif.parse_options(text)
        self.assertEqual(gif.parse_options("０：３０.５ .5").start, 30.5)
        self.assertEqual(gif.parse_options("60:00 1").start, 3600)

    def test_options_have_clear_bounds_and_caption_is_literal(self):
        result = gif.parse_options("1:20 2.5 --宽 320 --帧率 12 --文字 测试 [a]; drawbox=x")
        self.assertEqual((result.start, result.duration, result.width, result.fps), (80, 2.5, 320, 12))
        self.assertEqual(result.caption, "测试 [a]; drawbox=x")
        for text in ("nan 3", "0 9", "-1 2", "0 3 --宽 1000", "0 3 --帧率 99", "0 3 --宽", "1 2 3"):
            with self.assertRaises(ValueError):
                gif.parse_options(text)


class MediaTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_ffmpeg_clip_with_caption_is_bounded_and_animated(self):
        with tempfile.TemporaryDirectory() as folder:
            source, target = Path(folder) / "video.mp4", Path(folder) / "clip.gif"
            await run_process([imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi",
                "-i", "testsrc2=size=320x180:rate=12", "-t", "3", "-c:v", "libx264", source], timeout=20)
            result = await gif.convert_file(source, target, gif.GifOptions(.5, 1.5, 240, 10, "离线测试字幕"))
            with Image.open(BytesIO(result)) as image:
                self.assertEqual(image.width, 240)
                self.assertEqual(image.height, 135)
                self.assertGreater(image.n_frames, 1)
                self.assertLessEqual(image.n_frames, 15)
                total = 0
                for i in range(image.n_frames):
                    image.seek(i)
                    total += image.info["duration"]
                self.assertEqual(total, 1500)
            self.assertLessEqual(len(result), gif.MAX_OUTPUT)
            output = Path(__file__).resolve().parents[1] / ".community-check/video-clip-demo.gif"
            output.parent.mkdir(exist_ok=True)
            output.write_bytes(result)

    async def test_timeout_and_cancel_reap_process(self):
        with self.assertRaises(TimeoutError):
            await run_process([sys.executable, "-c", "import time; time.sleep(10)"], timeout=.05)
        task = asyncio.create_task(run_process([sys.executable, "-c", "import time; time.sleep(10)"], timeout=20))
        await asyncio.sleep(.05)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task

    async def test_process_output_is_bounded(self):
        with self.assertRaises(ValueError):
            await run_process([sys.executable, "-c", "print('x'*10000)"], max_output=100)

    async def test_large_pipe_and_error_details_do_not_block_cleanup_or_leak_output(self):
        for pipe in ("stdout", "stderr"):
            code = f"import sys; sys.{pipe}.buffer.write(b'x' * 8000000)"
            with self.subTest(pipe=pipe), self.assertRaisesRegex(ValueError, "输出过大"):
                await asyncio.wait_for(run_process([sys.executable, "-c", code], max_output=512), timeout=6)
        code = "import sys; sys.stderr.write('HTTP Error 403: private-example'); sys.exit(1)"
        with self.assertRaisesRegex(ValueError, "拒绝") as caught:
            await run_process([sys.executable, "-c", code])
        self.assertNotIn("private-example", str(caught.exception))

    async def test_private_targets_are_rejected(self):
        # 明确模拟 DNS 返回私网地址，不能让断网本身造成“拒绝成功”的假象。
        loop = asyncio.get_running_loop()
        private = (2, 1, 6, "", ("127.0.0.1", 80))
        public = (2, 1, 6, "", ("8.8.8.8", 443))
        with patch.object(loop, "getaddrinfo", AsyncMock(return_value=[private])) as lookup:
            for url in ("http://127.0.0.1/a", "file:///C:/a", "https://user:secret@example.com/a", "https://localhost/a"):
                with self.assertRaises(ValueError):
                    await gif.public_url(url)
            self.assertEqual(lookup.await_count, 2)
            lookup.return_value = [public, private]
            with self.assertRaises(ValueError):
                await gif.public_url("https://example.test/a")
            lookup.return_value = [public]
            self.assertEqual(await gif.public_url("https://example.test/a"), "https://example.test/a")

    async def test_oversized_download_and_redirect_to_private_are_rejected(self):
        client_class = httpx.AsyncClient
        async def request(req):
            if req.url.path == "/huge":
                return httpx.Response(200, headers={"content-length": str(gif.MAX_INPUT + 1)})
            return httpx.Response(302, headers={"location": "http://127.0.0.1/video"})
        async def validate(url):
            if "127.0.0.1" in url:
                raise ValueError("private")
            return url
        with tempfile.TemporaryDirectory() as folder, patch.object(gif, "public_url", side_effect=validate), \
             patch.object(gif, "first_available_proxy", return_value=""), \
             patch.object(gif.httpx, "AsyncClient", side_effect=lambda **kwargs: client_class(transport=httpx.MockTransport(request), **kwargs)):
            for url in ("https://example.com/huge", "https://example.com/redirect"):
                with self.assertRaises(ValueError):
                    await gif.download_video(url, Path(folder) / "video")

    async def test_extractor_tolerates_missing_format_entries(self):
        link = "https://youtu.be/abcdefghijk"
        video = {"url": "https://cdn/video", "ext": "mp4", "protocol": "https"}
        cases = [
            ({**video, "formats": None}, ""),
            ({"formats": [None, video, {**video, "protocol": "http"}]}, "https"),
        ]
        for data, expected_protocol in cases:
            with (
                self.subTest(data=data),
                patch.object(platforms, "run_process", AsyncMock(return_value=json.dumps(data).encode())),
                patch.object(platforms, "first_available_proxy", return_value=""),
            ):
                result = await platforms.extract_video(link, "youtube")
                self.assertEqual(result.video_url, video["url"])
                self.assertEqual(result.video_protocol, expected_protocol)

    async def test_extractor_uses_separate_process_with_node_and_no_playlist(self):
        raw = json.dumps({"title": "test", "duration": 3, "webpage_url": "https://youtu.be/abcdefghijk",
            "formats": [{"url": "https://example.com/video", "ext": "mp4", "height": 480}]}).encode()
        with patch.object(platforms, "run_process", AsyncMock(return_value=raw)) as process, \
             patch.object(platforms, "first_available_proxy", return_value=""):
            result = await platforms.extract_video("https://youtu.be/abcdefghijk", "youtube")
        args = process.call_args.args[0]
        self.assertIn("--no-playlist", args)
        self.assertIn("node", args)
        self.assertEqual(result.video_url, "https://example.com/video")
