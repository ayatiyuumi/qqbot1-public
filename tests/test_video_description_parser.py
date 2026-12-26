"""离线验证两类分享的识别、简介提取和降级回复。"""

import json
import unittest
from unittest.mock import patch

import httpx
import nonebot
from nonebot.adapters.onebot.v11 import Message, MessageSegment

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()

from src.plugins.video_description_parser import parser


class VideoDescriptionTests(unittest.TestCase):
    def test_qq_card_uses_description_and_not_title(self):
        payload = {
            "meta": {"detail_1": {
                "title": "分享的视频标题",
                "desc": "视频真正的简介 #测试",
                "qqdocurl": "https://s.xsj.qq.com/AbCd1234",
            }}
        }
        message = Message(MessageSegment.json(json.dumps(payload, ensure_ascii=False)))
        share = parser.find_share(message)
        self.assertEqual(share.platform, "qq")
        self.assertEqual(share.card_description, "视频真正的简介 #测试")

        del payload["meta"]["detail_1"]["desc"]
        message = Message(MessageSegment.json(json.dumps(payload, ensure_ascii=False)))
        share = parser.find_share(message)
        self.assertEqual(share.card_description, "")

    def test_wechat_share_and_unrelated_link(self):
        message = Message("https://weixin.qq.com/sph/AbCd1234")
        self.assertEqual(parser.find_share(message).platform, "wechat")
        self.assertIsNone(parser.find_share(Message("https://weixin.qq.com/other/page")))
        self.assertIsNone(parser.find_share(Message("https://weixin.qq.com.evil.test/sph/abc")))

    def test_homepage_is_not_a_video(self):
        text = "〖QQ短视频〗某人的主页https://s.xsj.qq.com/AbCd1234"
        self.assertIsNone(parser.find_share(Message(text)))

    def test_page_metadata_is_preferred_over_share_title(self):
        page = (
            '<meta property="og:title" content="只是标题">'
            '<meta property="og:description" content="页面上的完整简介">'
        )
        self.assertEqual(parser.description_from_html(page), "页面上的完整简介")
        self.assertEqual(parser.description_from_html("<title>只是标题</title>"), "")
        self.assertEqual(parser.format_reply(""), "暂时无法获取这条视频的简介。")

    def test_long_description_splits_and_keeps_cq_as_text(self):
        from src.plugins.video_description_parser import handlers

        body = "[CQ:at,qq=all]\n" + ("简介内容。" * 500)
        messages = handlers.description_messages(parser.format_reply(body), reply_to=123)
        self.assertGreater(len(messages), 1)
        self.assertEqual(messages[0][0].type, "reply")
        self.assertEqual(str(messages[0][0].data["id"]), "123")
        texts = []
        for message in messages:
            for seg in message:
                self.assertNotEqual(seg.type, "at")
                if seg.type == "text":
                    self.assertLessEqual(len(seg.data["text"]), 2200)
                    texts.append(seg.data["text"])
        joined = "".join(texts)
        self.assertIn("[CQ:at,qq=all]", joined)
        self.assertIn("简介内容。", joined)
        self.assertEqual(messages[1][0].type, "text")
        short = handlers.description_messages(parser.format_reply("短简介"), reply_to=None)
        self.assertEqual(len(short), 1)
        self.assertEqual(short[0][0].type, "text")

    def test_rejects_untrusted_redirect_destination(self):
        self.assertTrue(parser._allowed_fetch_url("https://h5.qzone.qq.com/page"))
        self.assertFalse(parser._allowed_fetch_url("https://qq.com.evil.test/page"))
        self.assertFalse(parser._allowed_fetch_url("http://127.0.0.1/private"))


class PublicPageTests(unittest.IsolatedAsyncioTestCase):
    async def test_reads_description_after_safe_redirect(self):
        def respond(request):
            if request.url.host == "s.xsj.qq.com":
                return httpx.Response(302, headers={"location": "https://h5.qzone.qq.com/v2/wezone/jump"})
            return httpx.Response(
                200,
                headers={"content-type": "text/html; charset=utf-8"},
                text='<meta property="og:description" content="作品完整简介">',
            )

        original_client = httpx.AsyncClient
        transport = httpx.MockTransport(respond)
        with patch.object(parser.httpx, "AsyncClient", side_effect=lambda **kw: original_client(transport=transport, **kw)):
            result = await parser.fetch_public_description("https://s.xsj.qq.com/AbCd1234")
        self.assertEqual(result, "作品完整简介")

    async def test_does_not_follow_redirect_to_other_host(self):
        requested = []

        def respond(request):
            requested.append(request.url.host)
            return httpx.Response(302, headers={"location": "http://127.0.0.1/private"})

        original_client = httpx.AsyncClient
        transport = httpx.MockTransport(respond)
        with patch.object(parser.httpx, "AsyncClient", side_effect=lambda **kw: original_client(transport=transport, **kw)):
            result = await parser.fetch_public_description("https://s.xsj.qq.com/AbCd1234")
        self.assertEqual(result, "")
        self.assertEqual(requested, ["s.xsj.qq.com"])


if __name__ == "__main__":
    unittest.main()
