"""论坛解析关键回归：首篇提取、GBK、登录失效和凭证发送范围。"""

import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import nonebot
from nonebot.adapters.onebot.v11 import Adapter, Message, MessageSegment

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.bot_core.share_preview import Share, find_share  # noqa: E402
from src.plugins.byr_parser import handlers, parser  # noqa: E402


URL = "https://bbs.byr.cn/article/Food/123456"
SHARE = Share(URL, "article", "Food/123456")
# 使用论坛的文章表格结构，而非只有标题和摘要的通用网页。
PAGE = '''<div class="b-head corner"><span class="n-left">文章主题: 食堂推荐</span></div>
<table class="article"><tr><td><span class="a-u-name"><a href="/user/query/tester">tester</a></span>
<div class="a-u-img"><img src="/face/tester"></div></td><td><div class="a-content-wrap">
发信人: tester (测试用户), 信区: Food<br>标  题: 食堂推荐<br>
发信站: 北邮人论坛 (Tue Sep 29 12:00:00 2026), 站内<br><br>
第一行 &amp; 饭菜<br>第二行<img src="/att/Food/123456/0">
<img src="http://bbs.byr.cn/att/Food/123456/0"><img src="https://evil.example/a.jpg">
<br>--<br>我的签名<br>※ 来源: 北邮人论坛
</div></td></tr></table>
<table class="article"><tr><td><span class="a-u-name">replyer</span>
<div class="a-content-wrap">回复的内容<img src="/att/Food/528226/0"></div></td></tr></table>'''
LOGIN = '<div class="error"><h5>产生错误的可能原因：</h5><ul><li>您未登录,请登录后继续操作</li></ul></div>'


class ByrPageTests(unittest.TestCase):
    def test_links_plain_hash_and_qq_card(self):
        for url in [URL, URL + '?p=3', URL.replace('https:', 'http:'),
                    'https://bbs.byr.cn/#!article/Food/123456?p=2',
                    'https://bbs.byr.cn/#!/article/Food/123456']:
            self.assertEqual(parser.classify(url), ('article', 'Food/123456'))
        card = Message(MessageSegment.json(json.dumps({'meta': {'news': {'jumpUrl': URL, 'desc': '卡片摘要'}}})))
        self.assertEqual(find_share(card, parser.classify).card_description, '卡片摘要')
        self.assertEqual(find_share(Message(URL + '。'), parser.classify).url, URL)
        for url in ['https://bbs.byr.cn/board/Food', 'https://bbs.byr.cn.evil.example/article/Food/123456',
                    'https://evil.example/#!article/Food/123456', URL + '/evil',
                    'https://name:secret@bbs.byr.cn/article/Food/123456',
                    'https://bbs.byr.cn:1234/article/Food/123456', 'https://bbs.byr.cn:bad/article/Food/123456']:
            self.assertIsNone(parser.classify(url))

    def test_first_article_excludes_reply_signature_avatar_and_external_images(self):
        data = parser.parse_page(PAGE, URL)
        self.assertEqual(data['title'], '食堂推荐')
        self.assertEqual(data['author'], 'tester')
        self.assertEqual(data['time'], 'Tue Sep 29 12:00:00 2026')
        self.assertEqual(data['body'], '第一行 & 饭菜\n第二行')
        self.assertEqual(data['images'], ['https://bbs.byr.cn/att/Food/123456/0'])

    def test_gbk_and_utf8_decoding(self):
        for encoding in ['gbk', 'utf-8']:
            self.assertEqual(parser._decode_page(PAGE.encode(encoding), encoding), PAGE)

    def test_login_deleted_or_shell_page_is_not_an_article(self):
        with self.assertRaisesRegex(ValueError, 'login_cookies.py'):
            parser.parse_page(LOGIN, URL)
        with self.assertRaisesRegex(ValueError, '删除'):
            parser.parse_page('<div class="error">文章不存在</div>', URL)
        with self.assertRaisesRegex(ValueError, '正文'):
            parser.parse_page('<title>北邮人论坛</title><div>导航</div>', URL)

    def test_image_only_article_and_header_fallback(self):
        page = '<div class="b-head"><span>文章主题: 图片</span></div><table class="article"><tr><td><div class="a-content-wrap"><img src="/att/Food/123456/0"></div></td></tr></table>'
        data = parser.parse_page(page, URL)
        self.assertEqual(data['title'], '图片')
        self.assertEqual(data['body'], '')
        self.assertEqual(len(data['images']), 1)

    def test_format_limits_body_and_removes_original_query(self):
        share = Share(URL + '?p=3&next=https://evil.example', 'article', SHARE.value)
        text = parser.format_article(share, {'body': '长' * 900})
        self.assertEqual(text.count('长'), 500)
        self.assertIn('更多内容', text)
        self.assertTrue(text.endswith(URL))
        self.assertNotIn('evil.example', text)


class ByrNetworkTests(unittest.IsolatedAsyncioTestCase):
    def client_patch(self, responder):
        original = httpx.AsyncClient
        transport = httpx.MockTransport(responder)
        return patch.object(parser.httpx, 'AsyncClient', side_effect=lambda **kwargs: original(transport=transport, **kwargs))

    async def test_request_uses_ajax_cookie_and_gbk(self):
        def respond(request):
            self.assertEqual(str(request.url), URL)
            self.assertEqual(request.headers['X-Requested-With'], 'XMLHttpRequest')
            self.assertEqual(request.headers['Cookie'], 'fake_session=test')
            return httpx.Response(200, headers={'content-type': 'text/html;charset=GBK'}, content=PAGE.encode('gbk'))
        with self.client_patch(respond), patch.object(parser, 'setting', return_value='fake_session=test'):
            data = await parser.fetch_article(SHARE)
        self.assertEqual(data['title'], '食堂推荐')

    async def test_redirect_does_not_forward_cookie(self):
        calls = []
        def respond(request):
            calls.append(str(request.url))
            return httpx.Response(302, headers={'location': 'https://evil.example/login'})
        with self.client_patch(respond), patch.object(parser, 'setting', return_value='fake_session=test'):
            with self.assertRaisesRegex(ValueError, 'login_cookies.py'):
                await parser.fetch_article(SHARE)
        self.assertEqual(calls, [URL])

    async def test_login_card_fallback_is_explicitly_labeled(self):
        share = Share(URL, 'article', SHARE.value, '食堂推荐', '卡片里的摘要')
        with self.client_patch(lambda request: httpx.Response(200, text=LOGIN)):
            data = await parser.fetch_article(share)
        self.assertEqual(data['source'], 'card')
        self.assertIn('未读取到论坛正文', parser.format_article(share, data))

    async def test_page_size_limit(self):
        with self.client_patch(lambda request: httpx.Response(200, content=b'x' * 2_000_001)):
            with self.assertRaisesRegex(ValueError, '过大'):
                await parser.fetch_article(SHARE)

    async def test_image_failures_redirect_and_size_limit_do_not_abort_text(self):
        calls = []
        def respond(request):
            calls.append(str(request.url))
            self.assertEqual(request.url.host, 'bbs.byr.cn')
            self.assertEqual(request.headers['Cookie'], 'fake_session=test')
            index = request.url.path.rsplit('/', 1)[1]
            if index == '0':
                return httpx.Response(200, headers={'content-type': 'image/png'}, content=b'fake-image')
            if index == '1':
                return httpx.Response(302, headers={'location': 'https://evil.example/image'})
            if index == '2':
                return httpx.Response(200, headers={'content-type': 'image/png'}, content=b'x' * 4_000_001)
            raise httpx.ReadTimeout('timeout', request=request)
        urls = ['https://evil.example/image'] + [f'https://bbs.byr.cn/att/Food/123456/{i}' for i in range(4)]
        with self.client_patch(respond), patch.object(parser, 'setting', return_value='fake_session=test'):
            images = await parser.download_images(urls, URL)
            # 单独验证请求超时分支；前面的候选数量已经达到四张限制。
            self.assertEqual(await parser.download_images([urls[-1]], URL), [])
        self.assertEqual(images, [b'fake-image'])
        self.assertEqual(len(calls), 4)

    async def test_handler_login_failure_sends_clear_hint_and_skips_images(self):
        event = SimpleNamespace(get_message=lambda: Message(URL))
        matcher = SimpleNamespace(finish=AsyncMock())
        with (patch.object(parser, 'fetch_article', new=AsyncMock(side_effect=ValueError(parser._LOGIN_HINT))),
              patch.object(parser, 'download_images', new=AsyncMock()) as images):
            await handlers.handle_byr(event, matcher)
        text = str(matcher.finish.await_args.args[0])
        self.assertIn('login_cookies.py', text)
        self.assertIn(URL, text)
        images.assert_not_awaited()
