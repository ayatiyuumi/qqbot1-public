"""转 GIF 的消息、链接和最近视频选择。只调用模拟解析器，不下载或转码。"""

import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, Message, MessageSegment

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init(_env_file=None)
    nonebot.get_driver().register_adapter(Adapter)

from src.bot_core.parsed_share import ParsedShare
from src.plugins.video_gif import handlers


def source(message="", reply=None):
    event = SimpleNamespace(
        group_id=10, user_id=20, self_id=30, get_message=lambda: Message(message),
        reply=None if reply is None else SimpleNamespace(message=Message(reply)),
    )
    return handlers.video_source(event)


class VideoSourceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cache = self.enterContext(patch.object(handlers.parsed_share.cache, "video", return_value=None))
        self.bili = self.enterContext(patch.object(handlers, "bili_video"))
        self.bili.return_value = ParsedShare("bilibili", "example", video_url="play", duration=5)
        self.fetch = self.enterContext(patch.object(handlers.platform_media, "fetch"))

    async def test_trailing_delimiters_and_chinese_around_video_id(self):
        url = "https://www.youtube.com/watch?v=01234567890"
        self.fetch.return_value = ParsedShare("youtube", url, video_url="ok")
        self.assertEqual((await source("推荐 [" + url + "]。"))[0], "ok")
        self.fetch.assert_awaited_once_with("youtube", url)
        self.assertEqual((await source("看一下BV17x411w7KC这段"))[0], "play")
        self.bili.assert_awaited_once_with("https://www.bilibili.com/video/BV17x411w7KC")

    async def test_unsafe_qq_addresses_and_unrelated_bili_posts_do_not_fall_back(self):
        for url in ("https://x@media.qq.com/a", "https://qpic.cn:8080/a"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                await source(reply=MessageSegment.video(url))
        with self.assertRaises(ValueError):
            await source(reply="https://t.bilibili.com/12345")
        self.bili.assert_not_awaited()

    async def test_qq_video_beats_current_text_and_direct_foreign_address_is_rejected(self):
        url = "https://media.qq.com/sample.mp4"
        self.assertEqual(await source("av123", MessageSegment.video(url)), (url, None, "", ""))
        for invalid in ("file:///path", "https://qq.com.invalid/x", "https://notqq.com/a"):
            with self.assertRaises(ValueError):
                await source("av123", MessageSegment.video(invalid))
        self.cache.assert_not_called()
        self.bili.assert_not_awaited()

    async def test_unknown_explicit_reference_never_uses_a_different_recent_video(self):
        with self.assertRaises(ValueError):
            await source("av123", "无视频")
        self.cache.assert_not_called()
        with self.assertRaises(ValueError):
            await source("https://example.invalid/unrelated")
        self.cache.assert_called_once_with(("30", "group", "10"), "https://example.invalid/unrelated")
        self.fetch.assert_not_awaited()

    async def test_cached_bilibili_link_is_resolved_on_demand(self):
        url = "https://www.bilibili.com/video/BV1xx411c7mD"
        self.cache.return_value = ParsedShare("bilibili", url)
        card = MessageSegment.json(json.dumps({"meta": {"url": url}}))
        self.assertEqual(await source(reply=card), ("play", 5, "bilibili", ""))
        self.bili.assert_awaited_once_with(url)
        self.cache.assert_called_once_with(("30", "group", "10"), url)

    async def test_recent_only_without_reference_and_unadorned_id_takes_priority(self):
        self.cache.return_value = ParsedShare("youtube", "example", video_url="recent", video_protocol="hls")
        self.assertEqual(await source("av123"), ("play", 5, "bilibili", ""))
        self.cache.assert_not_called()
        self.assertEqual(await source("/转gif"), ("recent", None, "youtube", "hls"))
        self.cache.assert_called_once_with(("30", "group", "10"))

    async def test_recognized_platform_without_video_does_not_silently_pick_other_media(self):
        url = "https://www.youtube.com/watch?v=01234567890"
        self.fetch.return_value = ParsedShare("youtube", url)
        with self.assertRaisesRegex(ValueError, "下载"):
            await source(url)
        self.fetch.assert_awaited_once_with("youtube", url)
