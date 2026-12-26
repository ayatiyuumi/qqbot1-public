"""闲鱼解析：识别分享口令、短链还原、接口整理和回复文字。不联网、不发 QQ。"""

import hashlib
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, Message, MessageSegment

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.bot_core import parsed_share as shared  # noqa: E402
from src.plugins.xianyu_parser import handlers, parser  # noqa: E402


SHARE_TEXT = (
    "【闲鱼】https://m.tb.cn/h.Demo123?tk=DemoKey1234 CZ007 "
    "「快来捡漏【【可直拍】示例棉花娃娃20cm】」\n"
    "点击链接直接打开"
)

SHORT_HTML = """
<html><script>
var url = 'https://h5.m.goofish.com/item?itemId=1000000000123&id=1000000000123&hitNativeDetail=true';
</script></html>
"""

ITEM_INFO = {
    "itemId": 1000000000123,
    "title": "【可直拍】示例棉花娃娃20cm",
    "description": "全新未拆封 示例商品棉花娃娃",
    "reservePrice": "137.00",
    "originalPrice": "0.00",
    "prov": "上海",
    "city": "上海",
    "area": "闵行区",
    "gmtCreate": "2026-10-20 18:48:05",
    "online": True,
    "canBuy": True,
    "delete": False,
    "sellerPayPostfee": True,
    "attributeMap": {"freeShipping": "1"},
    "itemLableExtList": [
        {"text": "棉花娃娃"},
        {"text": "全新未拆封"},
        {"text": "10cm"},
    ],
    "absoluteMajorPicture": "http://img.alicdn.com/bao/uploaded/cover.jpg",
    "imageInfos": [
        {"major": True, "url": "http://img.alicdn.com/bao/uploaded/cover.jpg"},
        {"major": False, "url": "http://img.alicdn.com/bao/uploaded/two.jpg"},
    ],
}

ITEM_DETAIL = {
    "itemDO": {"wantCnt": 9, "browseCnt": 120, "collectCnt": 3, "desc": ""},
    "sellerDO": {"nick": "示***家", "desensitizationNick": "示***家"},
}


def event(message):
    return SimpleNamespace(get_message=lambda: message, user_id=1, message_id=1, get_plaintext=lambda: str(message))


class RecognitionTests(unittest.TestCase):
    def test_share_text_and_goofish_item_are_detected(self):
        self.assertTrue(parser._looks_xianyu(SHARE_TEXT))
        self.assertEqual(
            parser._find_urls(SHARE_TEXT),
            ["https://m.tb.cn/h.Demo123?tk=DemoKey1234"],
        )
        self.assertTrue(handlers._has_xianyu(event(Message(SHARE_TEXT))))
        self.assertTrue(
            handlers._has_xianyu(event(Message("https://www.goofish.com/item?id=1000000000123")))
        )

    def test_taobao_short_link_without_xianyu_keyword_is_ignored(self):
        text = "【淘宝】https://m.tb.cn/h.Demo123?tk=DemoKey1234 点我购买"
        self.assertFalse(parser._looks_xianyu(text))
        self.assertFalse(handlers._has_xianyu(event(Message(text))))

    def test_item_id_from_query_and_short_html(self):
        self.assertEqual(
            parser._extract_item_id("https://h5.m.goofish.com/item?itemId=1000000000123&id=1000000000123"),
            "1000000000123",
        )
        self.assertEqual(
            parser._extract_item_id("https://2.taobao.com/item.htm?id=1234567890"),
            "1234567890",
        )
        self.assertEqual(
            parser._extract_item_id(parser._extract_short_target(SHORT_HTML)),
            "1000000000123",
        )

    def test_unusual_card_metadata_does_not_break_link_rules(self):
        cards = ({"meta": ["unrelated"]}, {"meta": {"detail_1": "unrelated"}},
                 {"meta": {"news": ["unrelated"]}})
        for card in cards:
            self.assertEqual(list(parser._extract_card_urls_from(json.dumps(card))), [])

    def test_mtop_sign_matches_md5_formula(self):
        data = '{"itemId":"1"}'
        expected = hashlib.md5("tok&123&12574478&".encode("utf-8") + data.encode("utf-8")).hexdigest()
        self.assertEqual(parser._mtop_sign("tok", "123", "12574478", data), expected)


class ParseAndFormatTests(unittest.TestCase):
    def test_item_info_keeps_price_images_and_https(self):
        info = parser._parse_item_info(ITEM_INFO, "1000000000123")
        parser._merge_detail(info, ITEM_DETAIL)
        self.assertEqual(info["title"], "【可直拍】示例棉花娃娃20cm")
        self.assertEqual(info["price"], "137")
        self.assertEqual(info["author"], "示***家")
        self.assertEqual(info["want"], "9")
        self.assertEqual(info["location"], "上海 闵行区")
        self.assertTrue(info["free_shipping"])
        self.assertEqual(info["images"][0], "https://img.alicdn.com/bao/uploaded/cover.jpg")
        self.assertIn("棉花娃娃", info["labels"])
        text = parser._format_info(info)
        self.assertIn("【闲鱼】", text)
        self.assertIn("¥137", text)
        self.assertIn("包邮", text)
        self.assertIn("https://www.goofish.com/item?id=1000000000123", text)

    def test_canonical_goofish_urls_share_identity(self):
        left = "https://www.goofish.com/item?id=1000000000123&utm_source=qq"
        right = "https://h5.m.goofish.com/item?itemId=1000000000123"
        self.assertEqual(shared.canonical_url(left), shared.canonical_url(right))
        self.assertEqual(shared.canonical_url(left), "xianyu:1000000000123")


class FetchTests(unittest.IsolatedAsyncioTestCase):
    async def test_fetch_item_uses_short_html_then_item_info(self):
        calls = []

        async def fake_resolve(url):
            calls.append(("resolve", url))
            return parser._extract_short_target(SHORT_HTML)

        async def fake_mtop(api, version, payload):
            calls.append((api, payload))
            if api == "mtop.taobao.idle.item.info":
                return ITEM_INFO
            if api == "mtop.taobao.idle.awesome.detail":
                return ITEM_DETAIL
            raise AssertionError(api)

        with patch.object(parser, "_resolve_url", new=fake_resolve), \
                patch.object(parser, "_mtop_call", new=fake_mtop):
            info = await parser._fetch_item("https://m.tb.cn/h.Demo123?tk=DemoKey1234")
        self.assertEqual(info["item_id"], "1000000000123")
        self.assertEqual(info["price"], "137")
        self.assertEqual(info["author"], "示***家")
        self.assertEqual(calls[0][0], "resolve")
        self.assertEqual(calls[1][0], "mtop.taobao.idle.item.info")

    async def test_deleted_item_raises_friendly_error(self):
        async def fake_mtop(*_args, **_kwargs):
            raise ValueError("这个闲鱼商品已删除、下架或不存在")

        with patch.object(parser, "_resolve_url", new=AsyncMock(return_value="https://www.goofish.com/item?id=1")), \
                patch.object(parser, "_mtop_call", new=fake_mtop):
            with self.assertRaisesRegex(ValueError, "已删除"):
                await parser._fetch_item("https://www.goofish.com/item?id=1")

    async def test_protocol_relative_cover_is_downloaded(self):
        client = AsyncMock()
        client.__aenter__.return_value = client
        client.get.return_value = Mock(status_code=200, content=b"test-image")
        with patch.object(parser.httpx, "AsyncClient", return_value=client):
            self.assertEqual(await parser._download_image("//img.alicdn.com/bao/uploaded/a.jpg"), b"test-image")
        client.get.assert_awaited_once()
        args, kwargs = client.get.await_args
        self.assertEqual(args[0], "https://img.alicdn.com/bao/uploaded/a.jpg")

    async def test_mtop_handshake_signs_second_request(self):
        first = Mock()
        first.json.return_value = {
            "ret": ["FAIL_SYS_TOKEN_EMPTY::令牌为空"],
            "c": "abcdef0123456789abcdef0123456789_1;enc",
        }
        second = Mock()
        second.json.return_value = {"ret": ["SUCCESS::调用成功"], "data": {"title": "ok"}}
        second.status_code = 200

        class FakeCookies(dict):
            def get(self, key, default=None):
                return super().get(key, default)

        class FakeClient:
            def __init__(self):
                self.cookies = FakeCookies()
                self.calls = []

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                return False

            async def get(self, url, params=None, headers=None):
                self.calls.append(dict(params or {}))
                if len(self.calls) == 1:
                    self.cookies["_m_h5_tk"] = "abcdef0123456789abcdef0123456789_1"
                    self.cookies["_m_h5_tk_enc"] = "enc"
                    return first
                return second

        fake = FakeClient()
        with patch.object(parser.httpx, "AsyncClient", return_value=fake), \
                patch.object(parser.time, "time", return_value=1000.0):
            data = await parser._mtop_call("mtop.taobao.idle.item.info", "1.0", {"itemId": "1"})
        self.assertEqual(data["title"], "ok")
        self.assertEqual(fake.calls[0]["sign"], "0")
        expected = parser._mtop_sign(
            "abcdef0123456789abcdef0123456789",
            str(int(1000.0 * 1000)),
            "12574478",
            '{"itemId":"1"}',
        )
        self.assertEqual(fake.calls[1]["sign"], expected)
