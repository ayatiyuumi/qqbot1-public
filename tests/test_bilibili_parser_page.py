"""B 站活动页、专题页走通用解析：标题、封面和链接。"""

from types import SimpleNamespace
import json
import unittest
from unittest.mock import AsyncMock, Mock, patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, Message, MessageSegment
from nonebot.exception import FinishedException

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.bilibili_parser import handlers, parser  # noqa: E402


# 模拟活动页新闻卡片，保留 JSON 和中文标题的解析边界。
_ACTIVITY_CARD = {
    "app": "com.tencent.tuwen.lua",
    "meta": {
        "news": {
            "desc": "哔哩哔哩弹幕视频网 - ( ´- `)つロ 乾杯~ ",
            "jumpUrl": "https://b23.tv/DemoA01",
            "preview": "https://pic.ugcimg.cn/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/jpg1",
            "tag": "哔哩哔哩",
            "title": "春季活动 领取纪念卡",
        }
    },
}
_ACTIVITY_PAGE = "https://www.bilibili.com/blackboard/era/DemoActivity0001.html"
_ACTIVITY_HTML = "<html><head><title>春季活动 领取纪念卡</title></head><body></body></html>"


def _news_card() -> Message:
    return Message(MessageSegment("json", {"data": json.dumps(_ACTIVITY_CARD, ensure_ascii=False)}))


class BilibiliActivityPageTests(unittest.IsolatedAsyncioTestCase):
    def test_news_card_and_blackboard_url_are_recognized(self) -> None:
        self.assertEqual(
            parser._find_message_refs(_news_card()),
            [("url", "https://b23.tv/DemoA01")],
        )
        self.assertEqual(
            parser._find_message_refs(Message(_ACTIVITY_PAGE)),
            [("url", _ACTIVITY_PAGE)],
        )
        event = SimpleNamespace(
            get_message=lambda: _news_card(),
            get_plaintext=lambda: "",
            user_id=1,
            message_id=2,
            self_id=1,
            reply=None,
        )
        self.assertTrue(handlers._has_bilibili(event))

    def test_card_hints_keep_title_and_cover_but_drop_slogan(self) -> None:
        hint = parser._card_hints_from_message(_news_card())
        self.assertEqual(hint["title"], "春季活动 领取纪念卡")
        self.assertEqual(
            hint["cover"],
            "https://pic.ugcimg.cn/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/jpg1",
        )
        self.assertEqual(hint["desc"], "")

    def test_json_str_keeps_unicode_and_decodes_escapes(self) -> None:
        self.assertEqual(
            parser._json_str('{"shareTitle":"春季活动 领取纪念卡"}', "shareTitle"),
            "春季活动 领取纪念卡",
        )
        self.assertEqual(
            parser._json_str(
                '{"shareTitle":"\\u6625\\u5b63\\u6d3b\\u52a8 \\u9886\\u53d6\\u7eaa\\u5ff5\\u5361"}',
                "shareTitle",
            ),
            "春季活动 领取纪念卡",
        )

    def test_video_url_is_still_classified_as_bvid(self) -> None:
        self.assertEqual(
            parser._classify_url("https://www.bilibili.com/video/BV1xx411c7mD"),
            ("bvid", "BV1xx411c7mD"),
        )
        self.assertFalse(parser._is_generic_bili_page("https://b23.tv/DemoA01"))
        self.assertTrue(parser._is_generic_bili_page(_ACTIVITY_PAGE))
        self.assertFalse(parser._is_generic_bili_page("https://www.bilibili.com/"))

    async def test_resolve_short_link_falls_back_to_activity_page(self) -> None:
        response = Mock(status_code=200, text="<html><title>春季活动 领取纪念卡</title></html>")
        response.url = _ACTIVITY_PAGE + "?share_from=h5_activity&unique_k=DemoA01"
        client = AsyncMock()
        client.__aenter__.return_value = client
        client.get.return_value = response
        with patch.object(parser.httpx, "AsyncClient", return_value=client):
            kind, value = await parser._resolve_url("https://b23.tv/DemoA01")
        self.assertEqual(kind, "page")
        self.assertIn("/blackboard/era/", value)

    async def test_resolve_existing_activity_url_does_not_fetch(self) -> None:
        with patch.object(parser.httpx, "AsyncClient") as client_cls:
            kind, value = await parser._resolve_url(_ACTIVITY_PAGE)
        self.assertEqual((kind, value), ("page", _ACTIVITY_PAGE))
        client_cls.assert_not_called()

    async def test_fetch_page_uses_html_title_and_card_cover(self) -> None:
        response = Mock(status_code=200, text=_ACTIVITY_HTML)
        response.url = _ACTIVITY_PAGE + "?share_from=h5_activity&unique_k=DemoA01"
        client = AsyncMock()
        client.__aenter__.return_value = client
        client.get.return_value = response
        hint = parser._card_hints_from_message(_news_card())
        with patch.object(parser.httpx, "AsyncClient", return_value=client):
            result = await parser._fetch_page("https://b23.tv/DemoA01", hint=hint)
        self.assertEqual(result["label"], "B站活动")
        self.assertEqual(result["title"], "春季活动 领取纪念卡")
        self.assertEqual(result["author"], "")
        self.assertEqual(result["cover"], hint["cover"])
        self.assertEqual(result["link"], _ACTIVITY_PAGE)
        self.assertNotIn("UP主", parser._result_to_text(result))
        self.assertIn("春季活动 领取纪念卡", parser._result_to_text(result))

    async def test_quoted_card_matches_its_own_hints_only_with_parse_intent(self) -> None:
        event = SimpleNamespace(
            get_message=lambda: Message("解析"), get_plaintext=lambda: "解析",
            user_id=96881, message_id=15, self_id=1, reply=SimpleNamespace(message=_news_card()),
        )
        self.assertTrue(handlers._has_bilibili(event))
        with (
            patch.object(parser, "_resolve_url", AsyncMock(return_value=("page", _ACTIVITY_PAGE))),
            patch.object(parser, "_fetch_page", AsyncMock(return_value=None)) as fetch,
        ):
            for message, hint in (("解析", _news_card()), ("解析 " + _ACTIVITY_PAGE, Message(_ACTIVITY_PAGE))):
                event.get_message = lambda: Message(message)
                matcher = Mock(finish=AsyncMock(side_effect=FinishedException))
                with self.assertRaises(FinishedException):
                    await handlers.handle_bilibili(Mock(), event, matcher)
                fetch.assert_awaited_once_with(_ACTIVITY_PAGE, hint=parser._card_hints_from_message(hint))
                fetch.reset_mock()
        event.get_message = lambda: Message("这是什么")
        event.get_plaintext = lambda: "这是什么"
        self.assertFalse(handlers._has_bilibili(event))

    async def test_activity_redirect_ignores_recommended_videos_and_error_pages(self) -> None:
        response = Mock(status_code=200, text=_ACTIVITY_HTML + "推荐 BV1xx411c7mD", url=_ACTIVITY_PAGE)
        client = AsyncMock()
        client.__aenter__.return_value = client
        client.get.return_value = response
        with patch.object(parser.httpx, "AsyncClient", return_value=client):
            self.assertEqual(await parser._resolve_url("https://b23.tv/fixture"), ("page", _ACTIVITY_PAGE))
            response.status_code = 503
            response.text = "<title>Bad Gateway</title>"
            with self.assertRaisesRegex(ValueError, "重试"):
                await parser._fetch_page(_ACTIVITY_PAGE)
            result = await parser._fetch_page(_ACTIVITY_PAGE, hint=parser._card_hints_from_message(_news_card()))
            self.assertEqual(result["title"], _ACTIVITY_CARD["meta"]["news"]["title"])

    async def test_handle_activity_card_sends_title_and_cover(self) -> None:
        event = SimpleNamespace(
            get_message=lambda: _news_card(),
            user_id=1,
            message_id=11,
            self_id=1,
        )
        result = {
            "label": "B站活动",
            "title": "春季活动 领取纪念卡",
            "author": "",
            "desc": "",
            "lines": [],
            "link": _ACTIVITY_PAGE,
            "cover": "https://pic.ugcimg.cn/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/jpg1",
            "images": ["https://pic.ugcimg.cn/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/jpg1"],
            "ai_summary": "",
        }
        calls = []

        async def send(payload, **kwargs):
            calls.append(payload)

        matcher = Mock(send=send, finish=AsyncMock(side_effect=FinishedException))
        with (
            patch.object(parser, "_resolve_url", AsyncMock(return_value=("page", _ACTIVITY_PAGE))),
            patch.object(parser, "_fetch_page", AsyncMock(return_value=result)),
            patch.object(parser, "_download_cover", AsyncMock(return_value=b"cover-bytes")),
            patch.object(handlers.content_summary, "summarize_text", AsyncMock(return_value="")),
        ):
            with self.assertRaises(FinishedException):
                await handlers.handle_bilibili(Mock(), event, matcher)

        self.assertEqual(len(calls), 1)
        plain = calls[0].extract_plain_text()
        self.assertIn("春季活动 领取纪念卡", plain)
        self.assertIn(_ACTIVITY_PAGE, plain)
        self.assertIn("B站活动", plain)
        self.assertNotIn("UP主", plain)
        self.assertTrue(any(seg.type == "image" for seg in calls[0]))
