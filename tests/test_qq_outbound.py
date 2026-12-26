"""合并转发长正文分段：不连 QQ，也不初始化 NoneBot。"""

import unittest

from unittest.mock import AsyncMock, Mock

from nonebot.adapters.onebot.v11 import GroupMessageEvent, PrivateMessageEvent
from src.bot_core.qq_outbound import resend_at, send_article_forward, text_nodes


class ArticleForwardTests(unittest.IsolatedAsyncioTestCase):
    async def test_group_keeps_image_order_and_caps_before_download(self):
        event = Mock(spec=GroupMessageEvent, group_id=123)
        bot = Mock(self_id="7", call_api=AsyncMock())
        download = AsyncMock(side_effect=[b"a", None, b"b"] + [None] * 6)
        result = {"label": "标题", "images": [str(i) for i in range(15)]}
        self.assertTrue(await send_article_forward(bot, event, result, "正文", download))
        self.assertEqual([call.args[0] for call in download.await_args_list], [str(i) for i in range(9)])
        call = bot.call_api.await_args
        self.assertEqual(call.args, ("send_group_forward_msg",))
        self.assertEqual(call.kwargs["group_id"], 123)
        nodes = call.kwargs["messages"]
        self.assertEqual([node.data["content"][0].type for node in nodes], ["text", "image", "image"])
        self.assertEqual([node.data["nickname"] for node in nodes], ["标题"] * 3)

    async def test_empty_downloads_without_label_do_not_produce_empty_nodes(self):
        bot = Mock(self_id="7", call_api=AsyncMock())
        event = Mock(spec=PrivateMessageEvent, user_id=1)
        fetch = AsyncMock(return_value=None)
        result = {"images": ["one", "two"]}
        self.assertFalse(await send_article_forward(bot, event, result, "", fetch))
        self.assertEqual(fetch.await_count, 2)
        bot.call_api.assert_not_awaited()
        self.assertTrue(await send_article_forward(bot, event, result, "保留正文", fetch))
        nodes = bot.call_api.await_args.kwargs["messages"]
        self.assertEqual(len(nodes), 1)
        self.assertEqual(nodes[0].data["nickname"], "分享")
        self.assertEqual(str(nodes[0].data["content"]), "保留正文")

    async def test_no_content_skips_send_and_private_error_is_not_retried(self):
        bot = Mock(self_id="7", call_api=AsyncMock(side_effect=TimeoutError))
        event = Mock(spec=PrivateMessageEvent, user_id=456)
        self.assertFalse(await send_article_forward(bot, event, {}, "", AsyncMock()))
        bot.call_api.assert_not_awaited()
        with self.assertRaises(TimeoutError):
            await send_article_forward(bot, event, {"author": "作者"}, "正文", AsyncMock())
        bot.call_api.assert_awaited_once()
        self.assertEqual(bot.call_api.await_args.args, ("send_private_forward_msg",))
        self.assertEqual(bot.call_api.await_args.kwargs["user_id"], 456)


class TextNodeTests(unittest.TestCase):
    def test_long_forward_text_splits_and_keeps_cq_as_text(self):
        original = "注意 [CQ:at,qq=all]\n" + ("文" * 3000)
        nodes = text_nodes(7, "作者", original)
        parts = [node.data["content"][0].data["text"] for node in nodes]
        self.assertGreater(len(nodes), 1)
        self.assertEqual("".join(parts), original)
        self.assertTrue(all(node.data["content"][0].type == "text" for node in nodes))
        self.assertIn("[CQ:at,qq=all]", "".join(parts))

    def test_empty_text_adds_no_node(self):
        self.assertEqual(text_nodes(7, "作者", ""), [])


class ResendAtTests(unittest.TestCase):
    def test_at_all_becomes_text_and_a_person_stays_at(self):
        everyone = resend_at("all")
        self.assertEqual(everyone.type, "text")
        self.assertEqual(everyone.data["text"], "@全体成员")
        person = resend_at(12345)
        self.assertEqual(person.type, "at")
        self.assertEqual(str(person.data["qq"]), "12345")
        self.assertIsNone(resend_at("  "))


class ForwardImageCapTests(unittest.TestCase):
    def test_keeps_nine_images_and_drops_the_rest(self):
        from src.bot_core.qq_outbound import capped_images

        urls = [f"https://example.invalid/{index}.png" for index in range(12)]
        urls.insert(3, "")
        kept = capped_images(urls)
        self.assertEqual(len(kept), 9)
        self.assertNotIn("", kept)
        self.assertEqual(kept[0], "https://example.invalid/0.png")
        self.assertEqual(capped_images(None), [])
