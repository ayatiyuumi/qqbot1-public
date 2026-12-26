"""B 站用户主页解析：验证空间链接识别和公开资料卡。"""

import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, Message, MessageSegment
from nonebot.exception import FinishedException


# 初始化 driver 只为导入插件；不会启动机器人或发送 QQ 消息。
try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.bilibili_parser import handlers, parser  # noqa: E402


class BilibiliSpaceLinkTests(unittest.TestCase):
    def test_space_links_extract_uid(self) -> None:
        samples = [
            "https://space.bilibili.com/2",
            "https://space.bilibili.com/2/video",
            "https://space.bilibili.com/2/dynamic?spm_id_from=333.337.0.0",
            "https://m.bilibili.com/space/2",
            "https://www.bilibili.com/space/2/",
        ]
        for text in samples:
            with self.subTest(text=text):
                self.assertEqual(parser._find_refs(text), [("space", "2")])

    def test_unrelated_text_is_not_a_space(self) -> None:
        for text in (
            "https://space.bilibili.com/favlist",
            "https://example.com/space.bilibili.com/2",
            "https://notspace.bilibili.com/2",
            "https://www.bilibili.com/video/BV1xx411c7mD",
            "https://space.bilibili.com/1234567890123456",
        ):
            with self.subTest(text=text):
                self.assertNotIn(("space", "2"), parser._find_refs(text))
                self.assertFalse(any(kind == "space" for kind, _ in parser._find_refs(text)))

    def test_first_link_keeps_document_order(self) -> None:
        homepage_first = parser._find_refs(
            "https://space.bilibili.com/2 投稿 https://www.bilibili.com/video/BV1xx411c7mD"
        )
        video_first = parser._find_refs(
            "https://www.bilibili.com/video/BV1xx411c7mD 主页 https://space.bilibili.com/2"
        )
        self.assertEqual(homepage_first[0], ("space", "2"))
        self.assertEqual(video_first[0], ("bvid", "BV1xx411c7mD"))

    def test_share_card_keeps_space_url_before_uid(self) -> None:
        card = {"meta": {"detail_1": {"qqdocurl": "https://space.bilibili.com/67890?spm_id_from=333.337.0.0"}}}
        message = Message(MessageSegment.json(json.dumps(card)))
        self.assertEqual(
            parser._find_message_refs(message),
            [("url", "https://space.bilibili.com/67890?spm_id_from=333.337.0.0"), ("space", "67890")],
        )

    def test_video_url_is_not_classified_as_space(self) -> None:
        self.assertEqual(
            parser._classify_url("https://www.bilibili.com/video/BV1xx411c7mD?from=space"),
            ("bvid", "BV1xx411c7mD"),
        )


class BilibiliSpaceResolveTests(unittest.IsolatedAsyncioTestCase):
    async def test_direct_space_url_does_not_request_network(self) -> None:
        with patch.object(parser.httpx, "AsyncClient", side_effect=AssertionError("不应请求网络")):
            result = await parser._resolve_url("https://space.bilibili.com/2/video?spm_id_from=1")
        self.assertEqual(result, ("space", "2"))

    async def test_short_link_landing_on_space_ignores_video_ids_in_body(self) -> None:
        response = Mock(status_code=200)
        response.url = "https://m.bilibili.com/space/9?spm_id_from=333.337.0.0"
        response.text = (
            "推荐 https://www.bilibili.com/video/BV1xx411c7mD "
            "以及 https://space.bilibili.com/999"
        )
        client = AsyncMock()
        client.__aenter__.return_value = client
        client.get.return_value = response

        with patch.object(parser.httpx, "AsyncClient", return_value=client):
            result = await parser._resolve_url("https://b23.tv/AbCdEf")

        self.assertEqual(result, ("space", "9"))

    async def test_body_fallback_still_prefers_video_over_embedded_space(self) -> None:
        response = Mock(status_code=200)
        response.url = "https://www.bilibili.com/blackboard/blank"
        response.text = (
            "UP https://space.bilibili.com/2 "
            "视频 https://www.bilibili.com/video/BV1xx411c7mD"
        )
        client = AsyncMock()
        client.__aenter__.return_value = client
        client.get.return_value = response

        with patch.object(parser.httpx, "AsyncClient", return_value=client):
            result = await parser._resolve_url("https://b23.tv/Video99")

        self.assertEqual(result, ("bvid", "BV1xx411c7mD"))

    async def test_unknown_page_keeps_the_original_error(self) -> None:
        response = Mock(status_code=200)
        response.url = "https://www.bilibili.com/"
        response.text = "<html>空页面</html>"
        client = AsyncMock()
        client.__aenter__.return_value = client
        client.get.return_value = response

        with patch.object(parser.httpx, "AsyncClient", return_value=client):
            with self.assertRaisesRegex(ValueError, "未能从链接中解析出 B 站内容"):
                await parser._resolve_url("https://b23.tv/NoMatch")


class BilibiliSpaceFetchTests(unittest.IsolatedAsyncioTestCase):
    def _response(self, payload):
        response = Mock(status_code=200)
        response.json.return_value = payload
        return response

    async def test_card_becomes_basic_profile(self) -> None:
        payload = {
            "code": 0,
            "data": {
                "card": {
                    "mid": "2",
                    "name": "测试用户",
                    "sex": "男",
                    "face": "//i0.hdslb.com/face.jpg",
                    "sign": "这是签名",
                    "fans": 1,
                    "attention": 430,
                    "level_info": {"current_level": 6},
                    "Official": {"role": 2, "title": "bilibili创始人", "type": 0},
                    "vip": {"status": 1, "label": {"text": "十年大会员"}},
                },
                "follower": 12000,
                "following": False,
                "archive_count": 44,
                "article_count": 3,
                "like_num": 15000,
            },
        }
        client = AsyncMock()
        client.__aenter__.return_value = client
        client.get.return_value = self._response(payload)

        with patch.object(parser.httpx, "AsyncClient", return_value=client):
            result = await parser._fetch_space("2")

        self.assertEqual(result["title"], "测试用户")
        self.assertEqual(result["link"], "https://space.bilibili.com/2")
        self.assertEqual(result["cover"], "https://i0.hdslb.com/face.jpg")
        self.assertEqual(
            result["lines"],
            [
                "UID：2",
                "等级：Lv6　性别：男",
                "粉丝 1.2万　关注 430",
                "投稿 44　专栏 3　获赞 1.5万",
                "认证：bilibili创始人",
                "会员：十年大会员",
            ],
        )
        text = parser._result_to_text(result)
        self.assertIn("B站用户：测试用户", text)
        self.assertIn("签名：这是签名", text)
        self.assertNotIn("UP主", text)
        self.assertNotIn("关注 False", text)
        client.get.assert_awaited_once()
        self.assertEqual(client.get.await_args.kwargs["params"]["mid"], "2")

    async def test_sparse_card_omits_unknown_fields(self) -> None:
        payload = {
            "code": 0,
            "data": {
                "card": {
                    "mid": "8",
                    "name": "新人",
                    "sex": "保密",
                    "sign": "   ",
                    "level_info": {"current_level": 0},
                    "Official": {"type": -1, "title": ""},
                    "vip": {"status": 0, "label": {"text": "大会员"}},
                },
                "follower": 0,
                "archive_count": 0,
                "article_count": 0,
                "like_num": 0,
            },
        }
        client = AsyncMock()
        client.__aenter__.return_value = client
        client.get.return_value = self._response(payload)

        with patch.object(parser.httpx, "AsyncClient", return_value=client):
            result = await parser._fetch_space("8")

        self.assertEqual(result["lines"], ["UID：8", "等级：Lv0", "粉丝 0", "投稿 0　获赞 0"])
        self.assertNotIn("签名", parser._result_to_text(result))
        self.assertNotIn("认证", parser._result_to_text(result))
        self.assertNotIn("会员", parser._result_to_text(result))
        self.assertNotIn("性别", parser._result_to_text(result))

    async def test_missing_user_has_a_clear_message(self) -> None:
        client = AsyncMock()
        client.__aenter__.return_value = client
        client.get.return_value = self._response({"code": -404, "message": "啥都木有", "data": None})

        with patch.object(parser.httpx, "AsyncClient", return_value=client):
            with self.assertRaisesRegex(ValueError, "没有找到这个 B 站用户") as raised:
                await parser._fetch_space("999999999999")

        self.assertNotIn("-404", str(raised.exception))

    async def test_other_api_errors_keep_the_status_text(self) -> None:
        client = AsyncMock()
        client.__aenter__.return_value = client
        client.get.return_value = self._response({"code": -400, "message": "请求错误"})

        with patch.object(parser.httpx, "AsyncClient", return_value=client):
            with self.assertRaisesRegex(ValueError, "请求错误.*code -400"):
                await parser._fetch_space("0")


class BilibiliSpaceHandlerTests(unittest.IsolatedAsyncioTestCase):
    async def test_homepage_message_sends_profile_card(self) -> None:
        message = Message("来看主页 https://space.bilibili.com/424242/video")
        event = SimpleNamespace(get_message=lambda: message, user_id=424242, message_id=9, self_id=1)
        result = {
            "label": "B站用户",
            "title": "测试用户",
            "author": "测试用户",
            "desc": "你好",
            "lines": ["UID：424242", "等级：Lv6"],
            "link": "https://space.bilibili.com/424242",
            "cover": "",
            "images": [],
        }
        matcher = Mock(send=AsyncMock(), finish=AsyncMock(side_effect=FinishedException))

        with patch.object(parser, "_fetch_space", AsyncMock(return_value=result)) as fetch:
            with self.assertRaises(FinishedException):
                await handlers.handle_bilibili(Mock(), event, matcher)

        fetch.assert_awaited_once_with("424242")
        sent = matcher.send.await_args.args[0].extract_plain_text()
        self.assertIn("B站用户：测试用户", sent)
        self.assertIn("UID：424242", sent)
        self.assertNotIn("未能从链接中解析出 B 站内容", sent)

    async def test_cover_and_text_sent_in_one_message(self) -> None:
        message = Message("来看主页 https://space.bilibili.com/424243/video")
        event = SimpleNamespace(get_message=lambda: message, user_id=424243, message_id=10, self_id=1)
        result = {
            "label": "B站用户",
            "title": "测试用户",
            "author": "测试用户",
            "desc": "你好",
            "lines": ["UID：424243"],
            "link": "https://space.bilibili.com/424243",
            "cover": "https://i0.hdslb.com/face.jpg",
            "images": [],
        }
        calls = []

        async def send(payload, **kwargs):
            calls.append(payload)

        matcher = Mock(send=send, finish=AsyncMock(side_effect=FinishedException))
        with (
            patch.object(parser, "_fetch_space", AsyncMock(return_value=result)),
            patch.object(parser, "_download_cover", AsyncMock(return_value=b"face")),
        ):
            with self.assertRaises(FinishedException):
                await handlers.handle_bilibili(Mock(), event, matcher)
        self.assertEqual(len(calls), 1)
        sent = calls[0]
        self.assertIn("测试用户", sent.extract_plain_text())
        self.assertTrue(any(seg.type == "image" for seg in sent))
        self.assertTrue(any(seg.type == "text" for seg in sent))
