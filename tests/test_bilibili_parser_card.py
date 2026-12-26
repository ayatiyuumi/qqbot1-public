"""B 站解析信息卡：封面与文字应合并为一条 QQ 消息。"""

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


class BilibiliCardCombineTests(unittest.IsolatedAsyncioTestCase):
    async def test_video_card_sends_text_and_cover_together(self) -> None:
        message = Message("看这个 https://www.bilibili.com/video/BV1xx411c7mD")
        event = SimpleNamespace(get_message=lambda: message, user_id=1, message_id=2, self_id=1)
        result = {
            "label": "B站视频",
            "title": "测试标题",
            "author": "UP主",
            "desc": "视频简介" * 250,
            "lines": ["分区：生活", "时长：01:23", "播放 1"],
            "link": "https://www.bilibili.com/video/BV1xx411c7mD",
            "cover": "https://i0.hdslb.com/cover.jpg",
            "images": [],
            "article_body": "视频结构误带的长正文" * 100,
            "ai_summary": "旧版保存的摘要不应显示在视频卡片",
        }
        calls = []

        async def send(payload, **kwargs):
            calls.append(payload)

        matcher = Mock(send=send, finish=AsyncMock(side_effect=FinishedException))
        with (
            patch.object(parser, "_fetch_video", AsyncMock(return_value=result)),
            patch.object(parser, "_download_cover", AsyncMock(return_value=b"cover-bytes")),
            patch.object(handlers.content_summary, "summarize_long_article", AsyncMock(return_value="错误摘要")) as summary,
            patch.object(handlers.content_summary, "chat_complete", AsyncMock()) as model,
        ):
            with self.assertRaises(FinishedException):
                await handlers.handle_bilibili(Mock(), event, matcher)

        model.assert_not_awaited()
        summary.assert_not_awaited()
        self.assertEqual(len(calls), 1, "封面与文字应只发一次")
        sent = calls[0]
        plain = sent.extract_plain_text()
        self.assertIn("测试标题", plain)
        self.assertIn("https://www.bilibili.com/video/BV1xx411c7mD", plain)
        self.assertNotIn("AI总结", plain)
        self.assertNotIn("旧版保存的摘要", plain)
        self.assertTrue(any(seg.type == "image" for seg in sent))
        self.assertTrue(any(seg.type == "text" for seg in sent))


    def test_video_formatter_ignores_summary_from_older_results(self) -> None:
        result = {"label": "B站视频", "title": "测试视频", "author": "UP主", "ai_summary": "旧摘要"}
        self.assertNotIn("AI总结", parser._result_to_text(result))
        self.assertNotIn("旧摘要", parser._result_to_text(result))


    def test_exact_share_text_and_qq_jump_card_are_recognized(self) -> None:
        text = "【测试动画第1集 春游-示例视频】 https://b23.tv/DemoB02"
        self.assertEqual(
            parser._find_message_refs(Message(text)),
            [("url", "https://b23.tv/DemoB02")],
        )
        jump = "https://c.pc.qq.com/middle.html?pfurl=" + "https%3A%2F%2Fb23.tv%2FDemoB02"
        card = Message(MessageSegment("json", {"data": json.dumps({
            "meta": {"detail_1": {"qqdocurl": jump, "url": jump}},
        }, ensure_ascii=False)}))
        self.assertEqual(
            parser._find_message_refs(card),
            [("url", "https://b23.tv/DemoB02")],
        )
        event = SimpleNamespace(get_message=lambda: card, get_plaintext=lambda: "", user_id=1, message_id=2, self_id=1, reply=None)
        self.assertTrue(handlers._has_bilibili(event))

    def test_short_link_and_qq_card_segments_are_recognized(self) -> None:
        short = parser._find_message_refs(Message("https://bili2233.cn/AbCd12"))
        self.assertEqual(short, [("url", "https://bili2233.cn/AbCd12")])
        xml = Message(MessageSegment("xml", {"data": '<msg url="https://b23.tv/AbCd12"></msg>'}))
        self.assertEqual(
            parser._find_message_refs(xml),
            [("url", "https://b23.tv/AbCd12")],
        )
        share = Message(MessageSegment("share", {
            "url": "https://www.bilibili.com/video/BV1xx411c7mD",
            "title": "标题",
        }))
        self.assertIn(("bvid", "BV1xx411c7mD"), parser._find_message_refs(share))

    async def test_card_send_failure_falls_back_to_plain_text(self) -> None:
        message = Message("看这个 https://www.bilibili.com/video/BV1zz411c7mG")
        event = SimpleNamespace(get_message=lambda: message, user_id=1, message_id=9, self_id=1)
        result = {
            "label": "B站视频",
            "title": "测试标题",
            "author": "UP主",
            "desc": "简介",
            "lines": ["分区：生活"],
            "link": "https://www.bilibili.com/video/BV1zz411c7mG",
            "cover": "https://i0.hdslb.com/cover.jpg",
            "images": [],
            "ai_summary": "",
        }
        calls = []

        async def send(payload, **kwargs):
            calls.append(payload)
            if len(calls) == 1:
                failed = RuntimeError("send failed")
                failed.info = {"retcode": 1200, "wording": "发送消息失败", "message": "测试标题不要进日志"}
                raise failed

        matcher = Mock(send=send, finish=AsyncMock(side_effect=FinishedException))
        with (
            patch.object(parser, "_fetch_video", AsyncMock(return_value=result)),
            patch.object(parser, "_download_cover", AsyncMock(return_value=b"cover-bytes")),
            patch.object(handlers.content_summary, "summarize_text", AsyncMock(return_value="")),
        ):
            with self.assertRaises(FinishedException):
                await handlers.handle_bilibili(Mock(), event, matcher)

        self.assertEqual(len(calls), 2)
        self.assertIn("测试标题", str(calls[1]))
        self.assertNotIn("cover-bytes", str(calls[1]))

    async def test_missing_cover_still_sends_text_once(self) -> None:
        message = Message("看这个 https://www.bilibili.com/video/BV1yy411c7mE")
        event = SimpleNamespace(get_message=lambda: message, user_id=1, message_id=3, self_id=1)
        result = {
            "label": "B站视频",
            "title": "无封面",
            "author": "UP主",
            "desc": "",
            "lines": ["播放 0"],
            "link": "https://www.bilibili.com/video/BV1yy411c7mE",
            "cover": "",
            "images": [],
            "ai_summary": "",
        }
        calls = []

        async def send(payload, **kwargs):
            calls.append(payload)

        matcher = Mock(send=send, finish=AsyncMock(side_effect=FinishedException))
        with (
            patch.object(parser, "_fetch_video", AsyncMock(return_value=result)),
            patch.object(parser, "_download_cover", AsyncMock(return_value=None)),
            patch.object(handlers.content_summary, "summarize_text", AsyncMock(return_value="")),
        ):
            with self.assertRaises(FinishedException):
                await handlers.handle_bilibili(Mock(), event, matcher)

        self.assertEqual(len(calls), 1)
        self.assertIn("无封面", calls[0].extract_plain_text())
        self.assertFalse(any(seg.type == "image" for seg in calls[0]))

    async def test_image_post_sends_forward_without_summary(self) -> None:
        message = Message("https://t.bilibili.com/123456789012345678")
        event = SimpleNamespace(get_message=lambda: message, user_id=1, message_id=4, self_id=1)
        result = {
            "label": "B站图文动态",
            "title": "图文标题",
            "author": "UP主",
            "desc": "完整正文",
            "lines": [],
            "link": "https://t.bilibili.com/123456789012345678",
            "cover": "https://i0.hdslb.com/cover.jpg",
            "images": ["https://i0.hdslb.com/a.jpg"],
            "ai_summary": "",
        }
        matcher = Mock(send=AsyncMock(), finish=AsyncMock(side_effect=FinishedException))
        with (
            patch.object(parser, "_fetch_dynamic", AsyncMock(return_value=result)),
            patch.object(parser, "_send_forward", AsyncMock(return_value=True)) as forward,
            patch.object(parser, "_download_cover", AsyncMock(return_value=b"cover-bytes")) as cover,
            patch.object(handlers.content_summary, "summarize_text", AsyncMock(return_value="")),
        ):
            with self.assertRaises(FinishedException):
                await handlers.handle_bilibili(Mock(), event, matcher)

        forward.assert_awaited_once()
        matcher.send.assert_not_awaited()
        cover.assert_not_awaited()

    async def test_long_article_includes_summary_in_the_forward(self) -> None:
        url = "https://www.bilibili.com/read/cv765432"
        event = SimpleNamespace(get_message=lambda: Message(url), user_id=1, message_id=12, self_id=1)
        body = "长篇正文" * 210
        result = {"label": "B站专栏", "title": "长文章", "desc": body, "article_body": body, "link": url}
        matcher = Mock(send=AsyncMock(), finish=AsyncMock(side_effect=FinishedException))
        with (
            patch.object(parser, "_fetch_article", AsyncMock(return_value=result)),
            patch.object(parser, "_send_forward", AsyncMock(return_value=True)) as forward,
            patch.object(handlers.content_summary, "chat_complete", AsyncMock(return_value="重点内容")) as model,
        ):
            with self.assertRaises(FinishedException):
                await handlers.handle_bilibili(Mock(), event, matcher)
        model.assert_awaited_once()
        forward.assert_awaited_once()
        self.assertEqual(
            parser._build_forward_text(forward.await_args.args[2]),
            f"长文章\n\nAI总结：重点内容\n\n{body}\n\n{url}",
        )
