"""截图搜 X 原帖的离线回归；识图、SauceNAO 和取帖均为替身。"""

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

from src.plugins.x_parser import parser, shot, shot_handlers


POST_ID = "1234567890123456789"


def group_event(*, with_image=True):
    message = Message("/搜X")
    if with_image:
        message += MessageSegment.image("https://example.invalid/shot.jpg")
    event = GroupMessageEvent(
        time=0, self_id=999, post_type="message", sub_type="normal",
        user_id=1, message_type="group", group_id=100, message_id=7,
        message=message, original_message=message.copy(), raw_message="/搜X",
        font=0, sender={"user_id": 1}, to_me=True,
    )
    return event


class ClueParseTests(unittest.TestCase):
    def test_json_inside_markdown_fence_is_accepted(self):
        raw = '```json\n{"status_id":"1234567890123456789","handle":"alice","tweet_text":"hello"}\n```'
        got = shot.parse_vision_json(raw)
        self.assertEqual(got.status_id, POST_ID)
        self.assertEqual(got.handle, "alice")
        self.assertEqual(got.tweet_text, "hello")

    def test_status_url_rescues_invalid_id(self):
        got = shot.parse_vision_json(
            '{"status_id":"短","handle":"","tweet_text":"https://x.com/bob/status/1234567890123456789"}'
        )
        self.assertEqual(got.status_id, POST_ID)
        self.assertEqual(got.handle, "bob")

    def test_plain_ocr_extracts_handle_and_status(self):
        got = shot.parse_vision_json("@carol 发了 https://twitter.com/carol/status/1234567890123456789")
        self.assertEqual(got.status_id, POST_ID)
        self.assertEqual(got.handle, "carol")

    def test_twitter_candidates_only_accept_index_41(self):
        payload = {"results": [
            {"header": {"index_id": 41, "similarity": "88.5"}, "data": {"tweet_id": POST_ID, "twitter_user_handle": "alice"}},
            {"header": {"index_id": 5, "similarity": "99"}, "data": {"tweet_id": "999", "pixiv_id": 1}},
            {"header": {"index_id": 41, "similarity": "60"}, "data": {"tweet_id": "1111111111111111111"}},
        ]}
        self.assertEqual(shot.twitter_candidates(payload), [(POST_ID, "alice", 88.5)])


class ShotPipelineTests(unittest.IsolatedAsyncioTestCase):
    async def test_status_id_fetches_post_first(self):
        data = {"text": "正文", "author": "Alice", "username": "alice", "time": "", "images": [], "source": "login"}
        with patch.object(shot, "extract_clues", new_callable=AsyncMock,
                          return_value=shot.Clues(status_id=POST_ID, handle="alice")), \
                patch.object(shot, "search_by_image", new_callable=AsyncMock, return_value=[]), \
                patch.object(shot, "search_timeline", new_callable=AsyncMock, return_value=[]) as timeline, \
                patch.object(parser, "fetch_post", new_callable=AsyncMock, return_value=data) as fetch:
            result = await shot.find_posts(b"jpeg")
        fetch.assert_awaited_once()
        timeline.assert_not_awaited()
        self.assertEqual(len(result.hits), 1)
        self.assertEqual(result.hits[0].post_id, POST_ID)
        self.assertIn("正文", shot.format_result(result))

    async def test_saucenao_fills_when_no_id(self):
        data = {"text": "来源图", "author": "Bob", "username": "bob", "time": "", "images": [], "source": "api"}
        with patch.object(shot, "extract_clues", new_callable=AsyncMock,
                          return_value=shot.Clues(tweet_text="来源图")), \
                patch.object(shot, "search_by_image", new_callable=AsyncMock,
                             return_value=[(POST_ID, "bob", 91.0)]), \
                patch.object(shot, "search_timeline", new_callable=AsyncMock, return_value=[]), \
                patch.object(parser, "fetch_post", new_callable=AsyncMock, return_value=data):
            result = await shot.find_posts(b"jpeg")
        self.assertEqual(result.hits[0].source, "SauceNAO Twitter")

    async def test_no_image_finishes_with_usage(self):
        event = group_event(with_image=False)
        matcher = Mock(send=AsyncMock(), finish=AsyncMock(side_effect=FinishedException))
        with self.assertRaises(FinishedException):
            await shot_handlers.handle_shot(Mock(), event, matcher)
        self.assertIn("用法", matcher.finish.await_args.args[0])
