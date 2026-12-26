"""Pixiv 页面截图 OCR 回退；识图和详情均为替身，不访问外网。"""

import unittest
from unittest.mock import AsyncMock, Mock, patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, GroupMessageEvent, Message, MessageSegment
from nonebot.exception import FinishedException

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.pixiv_parser import page_clues, parser, search, search_handlers
from src.plugins.pixiv_parser import image_search as pixiv_image_search


def group_event(*, with_image=True):
    message = Message("/pixivai")
    if with_image:
        message += MessageSegment.image("https://example.invalid/shot.jpg")
    return GroupMessageEvent(
        time=0, self_id=999, post_type="message", sub_type="normal",
        user_id=1, message_type="group", group_id=100, message_id=7,
        message=message, original_message=message.copy(), raw_message="/pixivai",
        font=0, sender={"user_id": 1}, to_me=True,
    )


class ClueParseTests(unittest.TestCase):
    def test_json_inside_markdown_fence_is_accepted(self):
        raw = '```json\n{"id":"12345678","title":"风景","author":"画师"}\n```'
        got = page_clues.parse_vision_json(raw)
        self.assertEqual(got.id, "12345678")
        self.assertEqual(got.title, "风景")
        self.assertEqual(got.author, "画师")

    def test_artwork_path_rescues_invalid_id_field(self):
        got = page_clues.parse_vision_json(
            '{"id":"不是编号","title":"看看 https://www.pixiv.net/artworks/87654321","author":""}'
        )
        self.assertEqual(got.id, "87654321")

    def test_illust_id_query_is_accepted(self):
        got = page_clues.parse_vision_json(
            "旧页 member_illust.php?illust_id=11223344 标题在这"
        )
        self.assertEqual(got.id, "11223344")

    def test_search_queries_prefer_title_then_author(self):
        got = page_clues.search_queries(page_clues.Clues(title="风景", author="画师"))
        self.assertEqual(got, ["风景", "风景 画师", "画师"])

    def test_fatal_image_errors_are_the_unreadable_ones(self):
        self.assertTrue(page_clues.is_fatal_image_error(ValueError("图片太大，请发送小于 15 MB 的单张图片。")))
        self.assertTrue(page_clues.is_fatal_image_error(ValueError("无法获取图片内容，请重新发送图片后重试。")))
        self.assertTrue(page_clues.is_fatal_image_error(ValueError("图片无法读取，请换一张 JPG、PNG 或 WebP 图片。")))
        self.assertTrue(page_clues.is_fatal_image_error(ValueError("图片分辨率太高，请缩小后重试。")))
        self.assertFalse(page_clues.is_fatal_image_error(ValueError("图片反查尚未配置：请在 .env.prod 中设置 SAUCENAO_API_KEY 并重启机器人。")))
        self.assertFalse(page_clues.is_fatal_image_error(ValueError("图片检索接口已限流，请稍后重试。")))
        self.assertFalse(page_clues.is_fatal_image_error(RuntimeError("boom")))


class PixivaiOcrFallbackTests(unittest.IsolatedAsyncioTestCase):
    async def test_empty_saucenao_reads_page_id(self):
        event = group_event()
        matcher = Mock(send=AsyncMock(), finish=AsyncMock(side_effect=FinishedException))
        info = {"id": "87654321", "title": "截图作品", "images": []}
        with patch.object(pixiv_image_search, "search_by_image", new_callable=AsyncMock, return_value=[]), \
                patch.object(page_clues, "extract_clues", new_callable=AsyncMock,
                             return_value=page_clues.Clues(id="87654321", title="截图作品")), \
                patch.object(parser, "fetch_illust", new_callable=AsyncMock, return_value=info) as fetch, \
                patch.object(parser, "send_forward", new_callable=AsyncMock) as send:
            with self.assertRaises(FinishedException):
                await search_handlers.handle_pixivai(Mock(), event, matcher, Message())
        fetch.assert_awaited_once_with("87654321")
        send.assert_awaited_once()
        matcher.send.assert_not_awaited()
        lead = send.await_args.kwargs["lead"]
        self.assertIn("画面里的作品", lead)
        self.assertIn("87654321", lead)

    async def test_missing_saucenao_key_falls_through_to_ocr(self):
        event = group_event()
        matcher = Mock(send=AsyncMock(), finish=AsyncMock(side_effect=FinishedException))
        info = {"id": "10000001", "title": "密钥缺失也能读截图", "images": []}
        with patch.object(
            pixiv_image_search, "search_by_image", new_callable=AsyncMock,
            side_effect=ValueError("图片反查尚未配置：请在 .env.prod 中设置 SAUCENAO_API_KEY 并重启机器人。"),
        ), patch.object(page_clues, "extract_clues", new_callable=AsyncMock,
                        return_value=page_clues.Clues(id="10000001")), \
                patch.object(parser, "fetch_illust", new_callable=AsyncMock, return_value=info), \
                patch.object(parser, "send_forward", new_callable=AsyncMock) as send:
            with self.assertRaises(FinishedException):
                await search_handlers.handle_pixivai(Mock(), event, matcher, Message())
        send.assert_awaited_once()
        matcher.send.assert_not_awaited()

    async def test_unreadable_image_does_not_call_ocr(self):
        event = group_event()
        matcher = Mock(send=AsyncMock(), finish=AsyncMock(side_effect=FinishedException))
        with patch.object(
            pixiv_image_search, "search_by_image", new_callable=AsyncMock,
            side_effect=ValueError("图片太大，请发送小于 15 MB 的单张图片。"),
        ), patch.object(page_clues, "extract_clues", new_callable=AsyncMock) as ocr:
            with self.assertRaises(FinishedException):
                await search_handlers.handle_pixivai(Mock(), event, matcher, Message())
        ocr.assert_not_awaited()
        matcher.finish.assert_awaited()
        self.assertIn("太大", matcher.finish.await_args.args[0])

    async def test_title_from_screenshot_runs_tag_search(self):
        event = group_event()
        matcher = Mock(send=AsyncMock(), finish=AsyncMock(side_effect=FinishedException))
        works = [{"id": "1", "title": "风景", "author": "画师", "tags": ["风景"], "url": "https://www.pixiv.net/artworks/1"}]
        with patch.object(pixiv_image_search, "search_by_image", new_callable=AsyncMock, return_value=[]), \
                patch.object(page_clues, "extract_clues", new_callable=AsyncMock,
                             return_value=page_clues.Clues(title="风景", author="画师")), \
                patch.object(search, "search_artworks", new_callable=AsyncMock, return_value=works) as run:
            with self.assertRaises(FinishedException):
                await search_handlers.handle_pixivai(Mock(), event, matcher, Message())
        run.assert_awaited_once()
        self.assertEqual(run.await_args.args[0], "风景")
        self.assertIn("风景", matcher.finish.await_args.args[0])

    async def test_restricted_saucenao_hit_still_tries_page_id(self):
        event = group_event()
        matcher = Mock(send=AsyncMock(), finish=AsyncMock(side_effect=FinishedException))
        info = {"id": "22222222", "title": "页面编号", "images": []}
        with patch.object(pixiv_image_search, "search_by_image", new_callable=AsyncMock,
                          return_value=[("11111111", 99.0)]), \
                patch.object(parser, "fetch_illust", new_callable=AsyncMock,
                             side_effect=[ValueError("受限"), info]) as fetch, \
                patch.object(page_clues, "extract_clues", new_callable=AsyncMock,
                             return_value=page_clues.Clues(id="22222222")), \
                patch.object(parser, "send_forward", new_callable=AsyncMock):
            with self.assertRaises(FinishedException):
                await search_handlers.handle_pixivai(Mock(), event, matcher, Message())
        self.assertEqual(fetch.await_count, 2)
