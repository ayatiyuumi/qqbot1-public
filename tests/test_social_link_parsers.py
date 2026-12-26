"""三个社交链接解析器的关键行为：识别、数据整理和登录页降级。"""

import json
import unittest
from unittest.mock import AsyncMock, Mock, patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, Message, MessageSegment


# 导入插件会注册消息响应器；只初始化 driver，不启动机器人或外部服务。
try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.bot_core.share_preview import Share, find_share, message_values  # noqa: E402
from src.plugins.x_parser import parser as x_parser  # noqa: E402
from src.plugins.weibo_parser import parser as weibo_parser  # noqa: E402
from src.plugins.zhihu_parser import parser as zhihu_parser  # noqa: E402


class SocialLinkRecognitionTests(unittest.TestCase):
    def test_plain_chat_skips_link_work_but_escaped_links_still_match(self):
        with patch("src.bot_core.share_preview._URL_RE") as pattern:
            self.assertIsNone(find_share(Message("这是一句普通聊天"), x_parser.classify))
            pattern.finditer.assert_not_called()
        self.assertIsNone(find_share(Message("https://x.com/test/status/12345"), x_parser.classify))
        for text in (r"https:\/\/x.com\/test\/status\/123456789012", "https&colon;&#47;&#47;x.com/test/status/123456789012"):
            with self.subTest(text=text):
                self.assertEqual(find_share(Message(text), x_parser.classify).value, "123456789012")

    def test_broken_segments_do_not_hide_a_later_card_or_change_its_title(self):
        url = "https://x.com/test/status/123456789012"
        message = [
            None, {"type": "text", "data": None}, {"type": "json", "data": {"data": "{"}},
            {"type": "image", "data": {"url": "https://x.com/test/status/888888888888"}},
            {"type": "json", "data": {"data": json.dumps({"meta": {"news": {"jumpUrl": url, "title": "A &amp; B"}}})}},
        ]
        share = find_share(message, x_parser.classify)
        self.assertEqual((share.url, share.card_title), (url, "A & B"))
        self.assertIn(url, message_values(message))

    def test_x_single_post_and_qq_card(self) -> None:
        card = {
            "meta": {"detail_1": {
                "qqdocurl": "https://x.com/XDevelopers/status/2102578091424100503",
                "title": "X 帖子", "desc": "卡片中的正文",
            }}
        }
        message = Message(MessageSegment.json(json.dumps(card)))
        share = find_share(message, x_parser.classify)
        self.assertIsNotNone(share)
        self.assertEqual(share.value, "2102578091424100503")
        self.assertEqual(share.card_description, "卡片中的正文")
        self.assertEqual(
            x_parser.classify("https://twitter.com/i/web/status/2102578091424100503"),
            ("post", "2102578091424100503"),
        )
        self.assertIsNone(x_parser.classify("https://x.com/XDevelopers"))

    def test_weibo_and_zhihu_distinguish_content_from_profile(self) -> None:
        self.assertEqual(weibo_parser.classify("https://m.weibo.cn/status/5335046584270917"), ("post", "5335046584270917"))
        self.assertIsNone(weibo_parser.classify("https://weibo.com/breakingnews"))
        self.assertEqual(zhihu_parser.classify("https://www.zhihu.com/question/123/answer/456"), ("answer", "456"))
        self.assertEqual(zhihu_parser.classify("https://zhuanlan.zhihu.com/p/789"), ("article", "789"))
        self.assertIsNone(zhihu_parser.classify("https://www.zhihu.com/people/example"))

    def test_weibo_json_marks_original_author(self) -> None:
        result = weibo_parser._from_json({
            "text": "转发微博", "user": {"screen_name": "转发者"},
            "retweeted_status": {"text": "原文内容", "user": {"screen_name": "原作者"}},
        })
        self.assertIn("转发自 @原作者：原文内容", result["text"])

    def test_zhihu_answer_uses_question_title_and_answer_body(self) -> None:
        result = zhihu_parser._from_json("answer", {
            "question": {"title": "为什么？"},
            "content": "<p>因为这样。</p>",
            "author": {"name": "答主"},
        })
        self.assertEqual(result["title"], "为什么？")
        self.assertEqual(result["body"], "因为这样。")
        self.assertEqual(result["author"], "答主")


class SocialSourceFallbackTests(unittest.IsolatedAsyncioTestCase):
    async def test_x_recent_rsshub_post_is_read(self) -> None:
        response = Mock(status_code=200)
        response.json.return_value = {"item": [{
            "link": "https://x.com/XDevelopers/status/2102578091424100503",
            "title": "帖子正文", "description": '<p>正文</p><img src="https://pbs.twimg.com/media/a.jpg">',
            "author": "开发者",
        }]}
        client = AsyncMock()
        client.__aenter__.return_value = client
        client.get.return_value = response
        with patch.object(x_parser.httpx, "AsyncClient", return_value=client):
            result = await x_parser._from_rsshub("XDevelopers", "2102578091424100503")
        self.assertEqual(result["text"], "帖子正文")
        self.assertEqual(result["images"], ["https://pbs.twimg.com/media/a.jpg"])

    def test_login_graphql_parses_text_photos_and_visibility_wrap(self) -> None:
        photo = "https://pbs.twimg.com/media/a.jpg"
        nested = "https://pbs.twimg.com/media/rt.jpg"
        body = {"data": {"tweetResult": {"result": {
            "__typename": "TweetWithVisibilityResults",
            "tweet": {
                "__typename": "Tweet",
                "core": {"user_results": {"result": {
                    "__typename": "User",
                    "core": {"name": "Su", "screen_name": "example"},
                }}},
                "legacy": {
                    "full_text": "hello",
                    "created_at": "Sat Sep 19 12:08:26 +0000 2026",
                    "extended_entities": {"media": [
                        {"type": "photo", "media_url_https": photo},
                    ]},
                    "retweeted_status_result": {"result": {"__typename": "Tweet", "legacy": {
                        "extended_entities": {"media": [
                            {"type": "photo", "media_url_https": nested},
                        ]},
                    }}},
                },
            },
        }}}}
        parsed = x_parser._parse_tweet_result(body)
        self.assertEqual(parsed["text"], "hello")
        self.assertEqual(parsed["author"], "Su")
        self.assertEqual(parsed["username"], "example")
        self.assertEqual(parsed["source"], "login")
        self.assertEqual(parsed["images"], [photo, nested])
        self.assertTrue(parsed["time"])
        with self.assertRaisesRegex(ValueError, "未返回"):
            x_parser._parse_tweet_result({"data": {"tweetResult": {"result": {
                "__typename": "TweetTombstone", "tombstone": {"text": "deleted"},
            }}}})

    def test_visibility_wrappers_and_invalid_type(self) -> None:
        node = {"__typename": "Tweet", "legacy": {"full_text": "示例"}}
        for _ in range(1500):
            node = {"__typename": "TweetWithVisibilityResults", "tweet": node}
        self.assertEqual(x_parser._unwrap_tweet(node)["legacy"]["full_text"], "示例")
        node["tweet"] = node
        self.assertIsNone(x_parser._unwrap_tweet(node))
        for malformed in ({"__typename": []}, {"__typename": {}}, node):
            body = {"data": {"tweetResult": {"result": malformed}}}
            with self.assertRaisesRegex(ValueError, "未返回这条帖子"):
                x_parser._parse_tweet_result(body)

    async def test_fetch_post_uses_login_session_before_rsshub(self) -> None:
        share = Share("https://x.com/demo_author/status/10000000000000007", "post", "10000000000000007")
        login = {
            "text": "按 ID 读到的正文", "author": "Test Author", "username": "demo_author",
            "time": "2026-10-27 12:00", "images": ["https://pbs.twimg.com/media/a.jpg"],
            "source": "login",
        }
        with (
            patch.object(x_parser, "setting", return_value=""),
            patch.object(x_parser, "first_available_proxy", return_value=""),
            patch.object(x_parser, "_from_login", new=AsyncMock(return_value=login)),
            patch.object(x_parser, "_from_rsshub", new=AsyncMock(side_effect=AssertionError("no rsshub"))),
        ):
            result = await x_parser.fetch_post(share)
        self.assertEqual(result["source"], "login")
        self.assertEqual(result["text"], "按 ID 读到的正文")

    async def test_login_graphql_request_stays_on_x_com(self) -> None:
        x_parser._metadata.clear()
        tweet_body = {"data": {"tweetResult": {"result": {
            "__typename": "Tweet",
            "core": {"user_results": {"result": {"core": {"name": "Su", "screen_name": "example"}}}},
            "legacy": {"full_text": "from login", "created_at": "Sat Sep 19 12:08:26 +0000 2026"},
        }}}}
        meta = Mock(status_code=200)
        meta.json.return_value = {
            "header": {"authorization": "Bearer public-test-token"},
            "graphql": {
                "TweetResultByRestId": {
                    "queryId": "tweet_query_id",
                    "url": "https://untrusted.invalid/tweet",
                    "features": {},
                },
            },
        }
        home = Mock(status_code=200)
        tweet = Mock(status_code=200)
        tweet.json.return_value = tweet_body
        client = AsyncMock()
        client.__aenter__.return_value = client
        client.cookies = Mock(jar=[])
        client.get.side_effect = [meta, home, tweet]
        with patch.object(x_parser, "twitter_auth_token", return_value="test-login-cookie"), patch.object(
            x_parser.httpx, "AsyncClient", return_value=client
        ):
            result = await x_parser._from_login("10000000000000007", "")
        graphql_url = client.get.await_args_list[2].args[0]
        self.assertEqual(graphql_url, "https://x.com/i/api/graphql/tweet_query_id/TweetResultByRestId")
        self.assertEqual(result["source"], "login")
        self.assertEqual(result["text"], "from login")

    async def test_zhihu_login_page_is_not_used_as_content(self) -> None:
        share = Share("https://www.zhihu.com/question/123", "question", "123")
        with (
            patch.object(zhihu_parser, "_from_api", new=AsyncMock(side_effect=ValueError("403"))),
            patch.object(zhihu_parser, "fetch_html", new=AsyncMock(return_value=("<title>知乎 - 登录</title>", share.url))),
        ):
            with self.assertRaisesRegex(ValueError, "无法取得"):
                await zhihu_parser.fetch_content(share)

    async def test_weibo_uses_card_description_when_page_is_blocked(self) -> None:
        share = Share("https://m.weibo.cn/status/5335046584270917", "post", "5335046584270917", card_description="卡片里的微博内容")
        with (
            patch.object(weibo_parser, "_from_mobile", new=AsyncMock(side_effect=ValueError("visitor"))),
            patch.object(weibo_parser, "fetch_html", new=AsyncMock(side_effect=ValueError("redirect"))),
        ):
            result = await weibo_parser.fetch_post(share)
        self.assertEqual(result["source"], "card")
        self.assertIn("分享卡片提供的简介", weibo_parser.format_post(share, result))
