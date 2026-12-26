"""解析插件审查回归：只使用合成卡片、模拟 HTTP 和临时文件，不联网、不发 QQ。"""

import asyncio
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx
import nonebot
from nonebot.adapters.onebot.v11 import Adapter, Message, MessageSegment
from nonebot.exception import FinishedException

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init(_env_file=None)
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.bilibili_parser import parser as bili
from src.plugins.douyin_parser import handlers as douyin_handlers, parser as douyin
from src.plugins.github_parser import handlers as github, summary as github_summary
from src.plugins.pixiv_parser import image_search as pixiv_image_search, parser as pixiv
from src.plugins.xiaohongshu_parser import parser as xhs
from src.plugins.xianyu_parser import parser as xianyu
from src.plugins.xiaoheihe_parser import handlers as heybox_handlers, parser as heybox


def event(message):
    """提供本组辅助函数需要的消息字段；不建立任何真实机器人连接。"""
    return SimpleNamespace(get_message=lambda: message, user_id=1, message_id=1)


class LinkRecognitionTests(unittest.TestCase):
    def test_github_decodes_escaped_json_card(self):
        raw = json.dumps({"meta": {"news": {"jumpUrl": "https://github.com/example/project"}}}).replace("/", "\\/")
        self.assertEqual(github._first_github_url(event(Message(MessageSegment.json(raw)))),
                         "https://github.com/example/project")

    def test_github_skips_reserved_link_before_real_repo(self):
        message = Message("https://github.com/settings/profile https://github.com/example/project")
        self.assertEqual(github._first_github_url(event(message)), "https://github.com/example/project")

    def test_github_trailing_punctuation_and_empty_clone_name(self):
        self.assertEqual(github._parse_repo("https://github.com/example/project.git."),
                         ("example", "project", "https://github.com/example/project"))
        self.assertIsNone(github._parse_repo("https://github.com/example/.git"))

    def test_bilibili_preserves_first_reference_order(self):
        refs = bili._find_refs("https://www.bilibili.com/video/BV1xx411c7mD 然后 https://t.bilibili.com/123456789")
        self.assertEqual(refs[0], ("bvid", "BV1xx411c7mD"))

    def test_unusual_card_metadata_does_not_break_link_rules(self):
        modules = (bili, douyin, xhs, xianyu, heybox)
        cards = ({"meta": ["unrelated"]}, {"meta": {"detail_1": "unrelated"}},
                 {"meta": {"news": ["unrelated"]}})
        for module in modules:
            for card in cards:
                with self.subTest(plugin=module.__name__, card=card):
                    self.assertEqual(list(module._extract_card_urls_from(json.dumps(card))), [])


class ShareDisplayTests(unittest.TestCase):
    def test_counts_keep_platform_defaults_and_units(self):
        for parser, missing in ((bili, "未知"), (douyin_handlers, "0"), (heybox, ""), (xhs, "0")):
            with self.subTest(parser=parser.__name__):
                self.assertEqual(parser._fmt_count(None), missing)
                self.assertEqual(parser._fmt_count(0), "0")
                self.assertEqual(parser._fmt_count(9999), "9999")
                self.assertEqual(parser._fmt_count(10_000), "1.0万")
                self.assertEqual(parser._fmt_count(120_000_000), "1.2亿")
                self.assertEqual(parser._fmt_count(float("inf")), "" if parser is heybox else "未知")
        self.assertEqual(xhs._fmt_count(" 1.2万 "), "1.2万")
        self.assertEqual(xhs._fmt_count("12345.6"), "1.2万")
        self.assertEqual(xhs._fmt_count("NaN"), "未知")
        self.assertEqual(bili._fmt_count("  "), "未知")
        self.assertEqual(bili._fmt_count("已隐藏"), "已隐藏")

    def test_duration_keeps_zero_policy_and_rejects_negative_time(self):
        self.assertEqual(bili._fmt_duration(0), "00:00")
        self.assertEqual(douyin_handlers._fmt_duration(0), "未知")
        for parser in (bili, douyin_handlers):
            self.assertEqual(parser._fmt_duration(-1), "未知")
            self.assertEqual(parser._fmt_duration(61), "01:01")
            self.assertEqual(parser._fmt_duration(3661), "1:01:01")


class EmbeddedJsonTests(unittest.TestCase):
    def test_embedded_page_objects_keep_quotes_and_stop_before_the_next_script(self):
        fields = {"title": '引号 " 和 }、\\', "nested": {"value": "undefined"}}
        page = "window.__INITIAL_STATE__=" + json.dumps(fields) + ";next={}"
        self.assertEqual(douyin._extract_js_object(page, "__INITIAL_STATE__"), fields)
        self.assertEqual(xhs._extract_initial_state(page), fields)
        fallback = 'window.__INITIAL_STATE__={bad};window.__INITIAL_DATA__={"id":1}'
        self.assertEqual(xhs._extract_initial_state(fallback), {"id": 1})
        self.assertIsNone(douyin._extract_js_object("x={", "x="))

    def test_javascript_null_tokens_do_not_rewrite_user_strings(self):
        # 用合法的 JSON 文本再替换一个实际值，避免引号转义影响测试目标。
        text = json.dumps({"desc": 'undefined NaN Infinity -Infinity "NaN"', "missing": None,
                           "bad": None, "huge": None}).replace('"missing": null', '"missing": undefined').replace('"bad": null', '"bad": NaN').replace('"huge": null', '"huge": Infinity')
        for module in (douyin, xhs):
            with self.subTest(plugin=module.__name__):
                parsed = module._safe_json_loads(text)
                self.assertEqual(parsed["desc"], 'undefined NaN Infinity -Infinity "NaN"')
                self.assertIsNone(parsed["missing"])
                self.assertIsNone(parsed["bad"])
                self.assertIsNone(parsed["huge"])

    def test_douyin_malformed_optional_fields_still_allow_lower_quality_video(self):
        item = {
            "aweme_id": "77", "desc": "文字", "statistics": 1, "author": ["坏字段"], "music": False,
            "video": {
                "play_addr": "意外字段", "duration": float("inf"), "cover": [], "origin_cover": True,
                "bit_rate": [42, {"play_addr": [1]}, {"play_addr": {"url_list": ["https://example.invalid/video"]}}],
            },
        }
        result = douyin._parse_item(item)
        self.assertEqual(result["duration"], 0)
        self.assertEqual(result["author"], "")
        self.assertEqual(result["video_url"], "https://example.invalid/video")
        self.assertEqual(result["url"], "https://www.douyin.com/video/77")

    def test_heybox_non_object_and_invalid_user(self):
        resp = Mock(status_code=200)
        resp.json.return_value = ["错误"]
        with self.assertRaisesRegex(ValueError, "格式异常"):
            heybox._response_link(resp)
        self.assertEqual(heybox._post_details("1", {"user": ["缺失"]})["author"], "未知作者")

    def test_note_search_preserves_layer_order_and_can_stop_on_cycles(self):
        first = {"noteId": "a", "title": "浅层", "desc": "A"}
        second = {"noteId": "b", "title": "深层", "desc": "B"}
        state = {"older": {"records": [second]}, "newer": first}
        state["again"] = state
        self.assertIs(xhs._find_note(state, ""), first)
        self.assertIs(xhs._find_note(state, "b"), second)
        self.assertIsNone(xhs._find_note(state, "missing"))
        wrapped = {}
        wrapped["_value"] = wrapped
        self.assertIsNone(xhs._find_note(wrapped, "b"))

    def test_pixiv_source_candidates_require_finite_similarity(self):
        def candidate(score, work_id):
            return {"header": {"index_id": 5, "similarity": score}, "data": {"pixiv_id": work_id}}

        payload = {"results": [candidate("NaN", "1"), candidate("Infinity", "2"),
                               candidate("-Infinity", "3"), candidate("95", "4")]}
        self.assertEqual(pixiv_image_search.pixiv_candidates(payload), [("4", 95.0)])


class ResourceAndFallbackTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancelled_douyin_download_removes_partial_file(self):
        entered = asyncio.Event()

        class Response:
            status_code = 200

            async def aiter_bytes(self):
                yield b"partial-video"
                entered.set()
                await asyncio.Event().wait()

        class Stream:
            async def __aenter__(self):
                return Response()

            async def __aexit__(self, *_):
                return False

        client = AsyncMock()
        client.__aenter__.return_value = client
        client.stream = Mock(return_value=Stream())
        real_mkstemp = tempfile.mkstemp
        with tempfile.TemporaryDirectory() as folder:
            def make_temp(**kwargs):
                return real_mkstemp(dir=folder, **kwargs)

            with patch.object(douyin_handlers.httpx, "AsyncClient", return_value=client), \
                    patch.object(douyin_handlers.tempfile, "mkstemp", side_effect=make_temp):
                task = asyncio.create_task(douyin_handlers._download_to_temp("https://video.example.invalid/a.mp4"))
                await asyncio.wait_for(entered.wait(), timeout=2)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            self.assertEqual(list(Path(folder).iterdir()), [])

    async def test_successful_douyin_download_keeps_file_for_sender(self):
        real_client = httpx.AsyncClient
        transport = httpx.MockTransport(lambda request: httpx.Response(200, content=b"test-video"))
        with tempfile.TemporaryDirectory() as folder:
            real_mkstemp = tempfile.mkstemp
            with patch.object(douyin_handlers.httpx, "AsyncClient", side_effect=lambda **kwargs: real_client(transport=transport, **kwargs)), \
                    patch.object(douyin_handlers.tempfile, "mkstemp", side_effect=lambda **kwargs: real_mkstemp(dir=folder, **kwargs)):
                path = await douyin_handlers._download_to_temp("https://video.example.invalid/a.mp4")
            self.assertEqual(Path(path).read_bytes(), b"test-video")

    async def test_xiaohongshu_protocol_relative_cover_is_downloaded(self):
        client = AsyncMock()
        client.__aenter__.return_value = client
        client.get.return_value = Mock(status_code=200, content=b"test-image")
        with patch.object(xhs.httpx, "AsyncClient", return_value=client):
            self.assertEqual(await xhs._download_image("//image.example.invalid/a.jpg"), b"test-image")
        client.get.assert_awaited_once_with("https://image.example.invalid/a.jpg", headers=xhs.config._HEADERS)

    async def test_xiaoheihe_skips_unrelated_share_card(self):
        raw = json.dumps({"meta": {"detail_1": {"qqdocurl": "https://example.invalid/other"}}})
        message = Message(MessageSegment.json(raw)) + Message("https://www.xiaoheihe.cn/app/bbs/link/123456")
        matcher = Mock(send=AsyncMock(), finish=AsyncMock(side_effect=FinishedException))
        result = {"label": "小黑盒帖子", "title": "测试", "author": "测试", "link": "https://www.xiaoheihe.cn/app/bbs/link/123456"}
        with patch.object(heybox, "_resolve_url", new_callable=AsyncMock, side_effect=ValueError("unexpected unrelated URL")) as resolve, \
                patch.object(heybox, "_fetch_post", new_callable=AsyncMock, return_value=result) as fetch, \
                patch.object(heybox, "_download_image", new_callable=AsyncMock, return_value=None), \
                patch.object(heybox, "_send_forward", new_callable=AsyncMock):
            with self.assertRaises(FinishedException):
                await heybox_handlers.handle_xiaoheihe.__wrapped__(Mock(self_id="999"), event(message), matcher)
        resolve.assert_not_awaited()
        fetch.assert_awaited_once_with("123456")

    async def test_github_does_not_summarize_without_repository_evidence(self):
        with patch.object(github_summary, "_get_summary_model", return_value=None) as model:
            self.assertIsNone(await github_summary._summarize_repo("example", "missing", None, None))
            self.assertIsNone(await github_summary._summarize_repo("example", "missing", "仓库 example/missing 不存在，或为私有仓库", None))
        model.assert_not_called()

    async def test_github_null_summary_does_not_abort_other_results(self):
        model = {"api_key": "synthetic-test", "base_url": "https://model.example.invalid/v1", "model": "test"}
        with patch.object(github_summary, "_get_summary_model", return_value=model), \
                patch.object(github_summary.content_summary, "chat_complete", new_callable=AsyncMock, return_value=None):
            self.assertIsNone(await github_summary._summarize_repo("example", "project", "实际仓库信息", None))


class PixivPagesTests(unittest.IsolatedAsyncioTestCase):
    def mock_client(self, handler):
        real_client = httpx.AsyncClient
        transport = httpx.MockTransport(handler)
        return patch.object(pixiv.httpx, "AsyncClient", side_effect=lambda **kwargs: real_client(transport=transport, **kwargs))

    async def test_multi_page_uses_page_urls_in_platform_order(self):
        requests = []
        pages = [{"urls": {"original": f"https://i.pximg.net/12345_p{page}.jpg"}} for page in range(3)]

        def handler(request):
            requests.append(request.url.path)
            if request.url.path.endswith("/pages"):
                return httpx.Response(200, json={"error": False, "body": pages})
            return httpx.Response(200, json={"error": False, "body": {"illustId": "12345", "xRestrict": 0,
                                  "pageCount": 3, "urls": {"original": pages[0]["urls"]["original"]}}})

        with self.mock_client(handler), patch.object(pixiv, "_proxy_kwargs", return_value={}):
            info = await pixiv.fetch_illust("12345")
        self.assertEqual(info["images"], [page["urls"]["original"] for page in pages])
        self.assertEqual(requests, ["/ajax/illust/12345", "/ajax/illust/12345/pages"])

    async def test_restricted_multi_page_never_requests_page_urls(self):
        requests = []

        def handler(request):
            requests.append(request.url.path)
            return httpx.Response(200, json={"error": False, "body": {"xRestrict": 1, "pageCount": 3}})

        with self.mock_client(handler), patch.object(pixiv, "_proxy_kwargs", return_value={}):
            with self.assertRaisesRegex(ValueError, "受限制"):
                await pixiv.fetch_illust("12345")
        self.assertEqual(requests, ["/ajax/illust/12345"])

    async def test_unknown_restriction_stops_before_pages(self):
        body = {"pageCount": 3}
        with (
            self.mock_client(lambda request: httpx.Response(200, json={"body": body})),
            patch.object(pixiv, "_proxy_kwargs", return_value={}),
            patch.object(pixiv, "_fetch_image_pages", new_callable=AsyncMock, return_value=[]) as pages,
        ):
            for value in (None, False, 0.5, "0.5", {}, [], ""):
                if value is not None:
                    body["xRestrict"] = value
                with self.subTest(value=value), self.assertRaisesRegex(ValueError, "受限制"):
                    await pixiv.fetch_illust("12345")
            pages.assert_not_awaited()
            body["xRestrict"] = "0"
            info = await pixiv.fetch_illust("12345")
            self.assertEqual(info["page_count"], 3)
            pages.assert_awaited_once_with("12345")

    async def test_multi_page_failure_still_returns_first_image(self):
        def handler(request):
            if request.url.path.endswith("/pages"):
                return httpx.Response(403)
            return httpx.Response(200, json={"error": False, "body": {"xRestrict": 0,
                                  "pageCount": 3, "urls": {"original": "https://i.pximg.net/12345_p0.jpg"}}})

        with self.mock_client(handler), patch.object(pixiv, "_proxy_kwargs", return_value={}):
            info = await pixiv.fetch_illust("12345")
        self.assertEqual(info["images"], ["https://i.pximg.net/12345_p0.jpg"])

    async def test_invalid_detail_payload_reports_readable_format_error(self):
        with self.mock_client(lambda request: httpx.Response(200, json=[])), \
                patch.object(pixiv, "_proxy_kwargs", return_value={}):
            with self.assertRaisesRegex(ValueError, "格式异常"):
                await pixiv.fetch_illust("12345")


if __name__ == "__main__":
    unittest.main()
