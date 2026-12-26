"""用真实消息和公共处理链验证新平台预览；不请求网站、不发送 QQ 消息。"""

import json
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, Message, MessageSegment
from nonebot.exception import FinishedException

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init(_env_file=None)
    nonebot.get_driver().register_adapter(Adapter)

from src.bot_core import content_summary, parsed_share, platform_handlers, platform_media
from src.bot_core.share_preview import find_share
from src.plugins.x_parser import parser as x_parser


LINKS = {
    "youtube": "https://www.youtube.com/watch?v=abcdefghijk",
    "acfun": "https://www.acfun.cn/v/ac123",
    "kuaishou": "https://v.kuaishou.com/Abc123",
}


def event_for(message):
    """保留真实 Message，只替换本轮不需要的 QQ 事件字段。"""
    return SimpleNamespace(
        self_id=10001, user_id=10002, group_id=10003, reply=None,
        get_message=lambda: message, get_plaintext=message.extract_plain_text,
    )


class PlatformPreviewRecognitionTests(unittest.TestCase):
    def test_similar_names_are_not_links_and_uppercase_urls_are_recognized(self):
        from src.plugins.douyin_parser import parser as douyin
        from src.plugins.xiaohongshu_parser import handlers as xhs

        for check, domain, path in (
            (douyin._has_douyin, "douyin.com", "video/1234567890123456789"),
            (xhs._has_xiaohongshu, "xiaohongshu.com", "explore/65aabbccddeeff1234567890"),
        ):
            for raw in (f"想聊聊 {domain}", f"https://bad{domain}/{path}", f"https://{domain}.invalid/{path}"):
                with self.subTest(text=raw):
                    self.assertFalse(check(event_for(Message(raw))))
            self.assertTrue(check(event_for(Message(f"HTTPS://WWW.{domain.upper()}/{path}"))))

    def test_public_handler_find_accepts_each_media_classifier(self):
        for platform, url in LINKS.items():
            with self.subTest(platform=platform):
                share = platform_handlers.find(event_for(Message(url)), platform)
                self.assertIsNotNone(share)
                self.assertEqual(share.url, url)
                self.assertEqual(share.kind, "video")
                self.assertEqual(share.value, platform_media.classify(platform, url).value)

    def test_json_card_metadata_survives_classifier_adapter(self):
        for platform, url in LINKS.items():
            with self.subTest(platform=platform):
                card = {"meta": {"detail_1": {
                    "qqdocurl": url, "title": "卡片标题", "desc": "卡片简介",
                    "preview": "https://example.com/cover.jpg",
                }}}
                message = Message(MessageSegment.json(json.dumps(card)))
                share = platform_handlers.find(event_for(message), platform)
                self.assertEqual(share.card_title, "卡片标题")
                self.assertEqual(share.card_description, "卡片简介")
                self.assertEqual(share.card_image, "https://example.com/cover.jpg")

    def test_unrelated_message_does_not_match(self):
        event = event_for(Message("https://example.com/watch?v=abcdefghijk"))
        for platform in LINKS:
            with self.subTest(platform=platform):
                self.assertIsNone(platform_handlers.find(event, platform))

    def test_credentials_are_rejected_even_when_username_is_empty(self):
        for platform, url in LINKS.items():
            for userinfo in ("user:password@", ":password@", "@"):
                with self.subTest(platform=platform, userinfo=userinfo):
                    supplied = url.replace("https://", "https://" + userinfo, 1)
                    self.assertIsNone(platform_media.classify(platform, supplied))

    def test_malformed_url_does_not_hide_valid_social_share(self):
        url = "https://x.com/XDevelopers/status/2102578091424100503"
        message = Message("https://[broken " + url)
        share = find_share(message, x_parser.classify)
        self.assertEqual(share.url, url)
        self.assertEqual(share.value, "2102578091424100503")

    def test_malformed_url_does_not_break_dedup_seed(self):
        message = Message("https://[broken " + LINKS["youtube"])
        seed = parsed_share.seed_for(event_for(message), "youtube")
        self.assertEqual(seed, "youtube:youtube:abcdefghijk")

    def test_classifier_programming_error_still_propagates(self):
        def broken_classifier(url):
            raise TypeError("invalid classifier contract")

        with self.assertRaisesRegex(TypeError, "classifier contract"):
            find_share(Message(LINKS["youtube"]), broken_classifier)

    def test_youtube_channel_search_and_playlist_are_not_videos(self):
        for path in ("/playlist", "/channel/example", "/results", "/shorts/abcdefghijk/extra"):
            url = "https://www.youtube.com" + path + "?v=abcdefghijk&list=example"
            with self.subTest(path=path):
                self.assertIsNone(platform_media.classify("youtube", url))
                self.assertFalse(parsed_share.canonical_url(url).startswith("youtube:"))

    def test_supported_youtube_video_paths_keep_the_same_identity(self):
        for url in (
            LINKS["youtube"], "https://youtu.be/abcdefghijk",
            "https://www.youtube.com/shorts/abcdefghijk",
            "https://www.youtube.com/embed/abcdefghijk",
            "https://www.youtube.com/live/abcdefghijk",
        ):
            with self.subTest(url=url):
                self.assertEqual(parsed_share.canonical_url(url), "youtube:abcdefghijk")
                self.assertIsNotNone(platform_media.classify("youtube", url))


class PlatformPreviewFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_local_extractor_unavailable_preserves_a_retryable_link(self):
        for platform in ("acfun", "youtube"):
            url = LINKS[platform]
            matcher = SimpleNamespace(send=AsyncMock(), finish=AsyncMock(side_effect=FinishedException))
            with self.subTest(platform=platform), \
                    patch.object(platform_media, "fetch", side_effect=FileNotFoundError("local_path")), \
                    self.assertRaises(FinishedException):
                await platform_handlers.handle(platform, event_for(Message(url)), matcher)
            reply = str(matcher.finish.await_args.args[0])
            self.assertIn(url, reply)
            self.assertNotIn("local_path", reply)

    async def test_valid_link_reaches_fetch_and_successful_reply(self):
        for platform, url in LINKS.items():
            with self.subTest(platform=platform):
                result = parsed_share.ParsedShare(platform, url, title="作品标题", description="平台视频简介" * 200)
                matcher = SimpleNamespace(
                    send=AsyncMock(), finish=AsyncMock(side_effect=FinishedException),
                )
                with (
                    patch.object(platform_media, "fetch", AsyncMock(return_value=result)) as fetch,
                    patch.object(platform_handlers, "download_images", AsyncMock(return_value=[])),
                    patch.object(platform_handlers, "first_available_proxy", return_value=""),
                    patch.object(content_summary, "chat_complete", new_callable=AsyncMock) as model,
                ):
                    with self.assertRaises(FinishedException):
                        await platform_handlers.handle(platform, event_for(Message(url)), matcher)
                fetch.assert_awaited_once_with(platform, url)
                matcher.send.assert_awaited_once()
                self.assertIn("作品标题", str(matcher.send.call_args.args[0]))
                self.assertNotIn("AI总结", str(matcher.send.call_args.args[0]))
                model.assert_not_awaited()

    async def test_invalid_image_url_does_not_prevent_text_preview(self):
        url = LINKS["youtube"]
        result = parsed_share.ParsedShare(
            "youtube", url, title="作品标题",
            images=("https://[broken", "https://i.ytimg.com/cover.jpg"),
        )
        matcher = SimpleNamespace(send=AsyncMock(), finish=AsyncMock(side_effect=FinishedException))
        with (
            patch.object(platform_media, "fetch", AsyncMock(return_value=result)),
            patch.object(platform_handlers, "download_images", AsyncMock(return_value=[])) as download,
            patch.object(platform_handlers, "first_available_proxy", return_value=""),
        ):
            with self.assertRaises(FinishedException):
                await platform_handlers.handle("youtube", event_for(Message(url)), matcher)
        self.assertEqual(download.call_args.args[1], {"i.ytimg.com"})
        matcher.send.assert_awaited_once()

    async def test_rejected_cover_still_sends_the_text(self):
        url = LINKS["youtube"]
        result = parsed_share.ParsedShare("youtube", url, title="作品标题")
        calls = []

        async def send(message, **kwargs):
            calls.append(message)
            if len(calls) > 1:
                raise OSError("image rejected")

        matcher = SimpleNamespace(send=send, finish=AsyncMock(side_effect=FinishedException))
        with (
            patch.object(platform_media, "fetch", AsyncMock(return_value=result)),
            patch.object(platform_handlers, "download_images", AsyncMock(return_value=[b"img", b""])),
            patch.object(platform_handlers, "first_available_proxy", return_value=""),
        ):
            with self.assertRaises(FinishedException):
                await platform_handlers.handle("youtube", event_for(Message(url)), matcher)
        self.assertIn("作品标题", str(calls[0]))
        self.assertEqual(calls[1].type, "image")
        self.assertEqual(len(calls), 2)
