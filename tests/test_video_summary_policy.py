"""使用合成帖子和模拟发送，检查各平台的图文摘要参数与视频跳过规则。"""

import json
import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, Message
from nonebot.exception import FinishedException

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.bot_core import content_summary, parsed_share
from src.bot_core.share_preview import Share, page_metadata
from src.plugins.bilibili_parser import handlers as bili_handlers, parser as bili_parser
from src.plugins.weibo_parser import handlers as weibo_handlers, parser as weibo_parser
from src.plugins.xiaohongshu_parser import handlers as xhs_handlers, parser as xhs_parser
from src.plugins.xiaoheihe_parser import handlers as heybox_handlers, parser as heybox_parser
from src.plugins.zhihu_parser import handlers as zhihu_handlers, parser as zhihu_parser


BODY = "这是视频附带的长篇说明。" * 100


def video_result(url, **fields):
    return {
        "title": "视频作品", "author": "作者", "label": "B站视频", "is_video": True,
        "article_body": BODY, "desc": BODY, "text": BODY, "body": BODY,
        "link": url, "url": url, "type": "video", "images": [], "lines": [],
        "ai_summary": "旧的模型摘要",
        **fields,
    }


class VideoSourceTests(unittest.TestCase):
    def test_weibo_video_and_retweeted_video_have_no_article_body(self):
        cases = [
            {"text_raw": BODY, "page_info": {"type": "video"}},
            {"text_raw": BODY, "page_info": {"media_info": {"stream_url_hd": "https://video.invalid/file.mp4"}}},
            {"text_raw": "转发", "retweeted_status": {"text_raw": BODY, "page_info": {"type": "video"}}},
        ]
        for source in cases:
            with self.subTest(source=source.keys()):
                data = weibo_parser._from_json(source)
                self.assertTrue(data["is_video"])
                self.assertEqual(data["article_body"], "")
                self.assertIn(BODY, data["text"])

    def test_video_metadata_survives_arrays_graphs_and_preserves_original_description(self):
        documents = [
            '<meta property="og:type" content="video.other">',
            '<meta property="og:video" content="https://video.invalid/file.mp4">',
            '<video src="https://video.invalid/file.mp4"></video>',
            '<div class="video-box" data-video-id="123"></div>',
        ]
        video_node = {"@type": "VideoObject", "name": "视频", "text": BODY}
        for payload in (video_node, [{"@type": "WebSite"}, video_node], {"@graph": [{"@type": "Article", "text": BODY}, video_node]}):
            documents.append('<script type="application/ld+json">' + json.dumps(payload) + '</script>')
        for document in documents:
            with self.subTest(document=document[:65]):
                meta = page_metadata(document + '<meta name="description" content="平台原始简介">')
                self.assertTrue(meta["is_video"])
                self.assertEqual(meta["description"], "平台原始简介")
                parsed = xhs_parser._parse_meta_fallback(document)
                self.assertTrue(parsed["is_video"])
                self.assertEqual(parsed["article_body"], "")
                self.assertEqual(parsed["type"], "video")

    def test_xiaohongshu_and_zhihu_video_sources_are_ineligible(self):
        for source in ({"type": "video", "desc": BODY}, {"video": {"duration": 120}, "desc": BODY}):
            self.assertEqual(xhs_parser._parse_note(source)["article_body"], "")
        for source in (
            {"content": BODY + '<video src="https://video.invalid/file.mp4"></video>'},
            {"content": BODY + '<div class="video-box" data-video-id="123"></div>'},
            {"content": BODY, "attachment": {"type": "video"}},
        ):
            self.assertEqual(zhihu_parser._from_json("answer", source)["article_body"], "")
        self.assertEqual(zhihu_parser._from_json("answer", {"content": BODY})["article_body"], BODY)

    def test_formatters_hide_old_summary_for_video_results(self):
        data = video_result("https://example.invalid/video", label="B站图文动态")
        rendered = [
            bili_parser._result_to_text(data), bili_parser._build_forward_text(data),
            xhs_parser._format_info(data), xhs_parser._build_forward_text(data),
            heybox_parser._result_to_text(data), heybox_parser._build_forward_text(data),
            weibo_parser.format_post(Share(data["url"], "post", "1234567890"), data),
            zhihu_parser.format_content(Share(data["url"], "answer", "123"), data),
        ]
        for text in rendered:
            self.assertNotIn("AI总结", text)
            self.assertNotIn("旧的模型摘要", text)
        legacy_video = {**data, "is_video": False, "lines": ["帖子含视频，本插件暂不支持转发视频"]}
        self.assertNotIn("AI总结", heybox_parser._result_to_text(legacy_video))
        self.assertNotIn("AI总结", heybox_parser._build_forward_text(legacy_video))


class VideoHandlerTests(unittest.IsolatedAsyncioTestCase):
    async def test_weibo_and_zhihu_video_page_fallbacks_keep_description_without_article_body(self):
        document = '<script type="application/ld+json">' + json.dumps({
            "@type": "VideoObject", "text": BODY,
        }) + '</script><title>视频标题</title>'
        cases = [
            (weibo_parser, weibo_parser.fetch_post, "_from_mobile", Share("https://m.weibo.cn/status/1234567890", "post", "1234567890")),
            (zhihu_parser, zhihu_parser.fetch_content, "_from_api", Share("https://www.zhihu.com/question/1/answer/2", "answer", "2")),
        ]
        for parser, fetch, api_name, share in cases:
            with (
                self.subTest(parser=parser.__name__),
                patch.object(parser, api_name, side_effect=ValueError("用网页回退")),
                patch.object(parser, "setting", return_value=""),
                patch.object(parser, "fetch_html", return_value=(document, share.url)),
            ):
                result = await fetch(share)
            self.assertTrue(result["is_video"])
            self.assertEqual(result["article_body"], "")
            self.assertIn(BODY, result.get("body") or result.get("text"))

    _post_cases = (
        ("微博", weibo_parser, weibo_handlers.handle_weibo, "fetch_post", "https://m.weibo.cn/status/1234567890123"),
        ("知乎", zhihu_parser, zhihu_handlers.handle_zhihu, "fetch_content", "https://www.zhihu.com/question/1/answer/2"),
        ("小红书", xhs_parser, xhs_handlers.handle_xiaohongshu, "_fetch_note", "https://xhslink.com/AbCd12"),
        ("小黑盒", heybox_parser, heybox_handlers.handle_xiaoheihe, "_fetch_post", "https://www.xiaoheihe.cn/app/bbs/link/123456"),
    )

    async def _run_handler(self, parser, handler, fetch_name, data):
        url = data["url"]
        message = Message(url)
        event = SimpleNamespace(get_message=lambda: message, user_id=100, self_id=999,
                                message_id=200, get_plaintext=lambda: url)
        matcher = SimpleNamespace(send=AsyncMock(), finish=AsyncMock(side_effect=FinishedException))
        with ExitStack() as stack:
            stack.enter_context(patch.object(parsed_share, "cache", parsed_share.ShareCache()))
            stack.enter_context(patch("httpx.AsyncClient", side_effect=AssertionError("unexpected network request")))
            stack.enter_context(patch.object(parser, fetch_name, return_value=data))
            for name in ("_download_cover", "_download_image"):
                if hasattr(parser, name):
                    stack.enter_context(patch.object(parser, name, return_value=None))
            if hasattr(parser, "_send_forward"):
                stack.enter_context(patch.object(parser, "_send_forward", return_value=False))
            for module in (weibo_handlers, zhihu_handlers):
                stack.enter_context(patch.object(module, "download_images", return_value=[]))
            summary = stack.enter_context(patch.object(content_summary, "summarize_long_article", return_value="新的摘要"))
            model = stack.enter_context(patch.object(content_summary, "chat_complete", new_callable=AsyncMock))
            args = {"event": event, "matcher": matcher}
            if parser in (bili_parser, xhs_parser, heybox_parser):
                args["bot"] = object()
            with self.assertRaises(FinishedException):
                await handler(**args)
        model.assert_not_awaited()
        matcher.send.assert_awaited()
        return summary, str(matcher.send.await_args.args[0])

    async def test_video_handlers_skip_ai_even_with_long_body_and_old_summary(self):
        cases = [
            ("B站视频", bili_parser, bili_handlers.handle_bilibili, "_fetch_video", "https://www.bilibili.com/video/BV1xx411c7mD"),
            *self._post_cases,
        ]
        for platform, parser, handler, fetch_name, url in cases:
            for with_images in (False, True):
                with self.subTest(platform=platform, with_images=with_images):
                    data = video_result(url, images=["https://example.invalid/cover.jpg"] if with_images else [])
                    summary, text = await self._run_handler(parser, handler, fetch_name, data)
                    summary.assert_not_awaited()
                    self.assertNotIn("ai_summary", data)
                    self.assertNotIn("AI总结", text)

    async def test_platform_video_hints_skip_summary_without_shared_flag(self):
        hints = {
            weibo_parser: {"page_info": {"media_info": {"stream_url_hd": "https://example.invalid/v.mp4"}}},
            xhs_parser: {"type": "视频"},
            heybox_parser: {"lines": ["帖子含视频"]},
        }
        for platform, parser, handler, fetch_name, url in self._post_cases:
            if parser not in hints:
                continue
            with self.subTest(platform=platform):
                data = video_result(url, label=platform, type="normal", is_video=False)
                data.update(hints[parser])
                summary, text = await self._run_handler(parser, handler, fetch_name, data)
                summary.assert_not_awaited()
                self.assertNotIn("ai_summary", data)
                self.assertNotIn("旧的模型摘要", text)

    async def test_article_handlers_pass_platform_specific_body_title_and_timeout(self):
        cases = [
            ("B站专栏", bili_parser, bili_handlers.handle_bilibili, "_fetch_article", "https://www.bilibili.com/read/cv123456"),
            ("B站图文动态", bili_parser, bili_handlers.handle_bilibili, "_fetch_dynamic", "https://t.bilibili.com/123456789"),
            *self._post_cases,
        ]
        for platform, parser, handler, fetch_name, url in cases:
            with self.subTest(platform=platform):
                data = video_result(url, is_video=False, type="normal", label=platform, title="文章标题",
                                    article_body="完整文章" * 250, desc="帖子内容" * 250)
                summary, text = await self._run_handler(parser, handler, fetch_name, data)
                summary.assert_awaited_once()
                body = data["desc"] if parser is heybox_parser else data["article_body"]
                self.assertEqual(summary.await_args.args[0], body)
                options = summary.await_args.kwargs
                self.assertEqual(options["title"], "" if parser is weibo_parser else "文章标题")
                self.assertEqual(options["platform"], platform)
                self.assertEqual(options.get("timeout", 60), 8 if parser is bili_parser else 60)
                self.assertEqual(data["ai_summary"], "新的摘要")
                self.assertIn("新的摘要", text)
