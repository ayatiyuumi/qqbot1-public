"""抖音纯文章口令回归：只用合成消息和模拟 QQ，不联网、不读取生产配置。"""

import json
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx
import nonebot
from nonebot.adapters.onebot.v11 import Adapter, Message, MessageSegment
from nonebot.exception import FinishedException


# 导入插件只注册消息响应器；明确关闭 env 文件加载，不启动机器人或外部服务。
try:
    nonebot.get_driver()
except ValueError:
    nonebot.init(_env_file=None)
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.douyin_parser import handlers, parser  # noqa: E402


ARTICLE_TITLE = "城市公园春游指南"
ARTICLE_TOKEN = "DemoTest1234"
ARTICLE_SHARE = (
    "8:/ 01/16 :7pm A@B.xy 【城市公园春游指南】"
    "长按复制打开抖音，即可阅读文章 ➝➝DemoTest1234ˇˇ"
)


def event(message):
    """提供消息提取与处理需要的字段，不建立真实机器人连接。"""
    return SimpleNamespace(get_message=lambda: message, user_id=1, message_id=1)


def article_item(*, body="第一段\n\n第二段", has_more=False):
    """构造文章接口的合成字段；图片只使用测试域名，不请求真实平台。"""
    content = {
        "markdown": body,
        "head_poster_list": {"url_list": ["https://img.example/cover.jpg"]},
    }
    return {
        "aweme_id": "7000000000000000044",
        "aweme_type": 163,
        "article_info": {
            "article_title": "测试文章",
            "has_more": has_more,
            "article_content": json.dumps(content),
            "fe_data": json.dumps({"image_list": [{
                "high_image_url": "https://img.example/high.jpg",
                "markdown_url": "https://img.example/low.jpg",
            }]}),
        },
        "author": {"nickname": "作者"},
    }


class ArticleShareRecognitionTests(unittest.TestCase):
    def test_recognizes_original_share_and_preserves_its_fields(self):
        self.assertEqual(parser._find_article_share_codes(ARTICLE_SHARE), [{
            "title": ARTICLE_TITLE, "token": ARTICLE_TOKEN, "text": ARTICLE_SHARE,
        }])
        # 口令与短链不是同一个地址，不能凭 token 拼出虚假的短链。
        self.assertEqual(parser._find_urls(ARTICLE_SHARE), [])

    def test_recognizes_alternate_brackets_and_multiline_share(self):
        shares = (
            "3:/ 〖文章测试〗长按复制打开抖音，即可阅读文章 ︽︽AbCd1234EfGh︽︽",
            "8:/ 01/16 :7pm A@B.xy\n【文章测试】\n"
            "长按复制打开抖音，即可阅读文章\n➝➝AbCd1234EfGhˇˇ",
        )
        for share in shares:
            with self.subTest(share=share):
                self.assertEqual(parser._find_article_share_codes(share), [{
                    "title": "文章测试", "token": "AbCd1234EfGh", "text": share,
                }])

    def test_accepts_token_length_boundaries(self):
        for length in (8, 32):
            token = "A" * (length - 1) + "1"
            share = f"【文章测试】长按复制打开抖音，即可阅读文章 ➝➝{token}ˇˇ"
            with self.subTest(length=length):
                self.assertEqual(parser._find_article_share_codes(share)[0]["token"], token)

    def test_rejects_regular_chat_bare_tokens_and_video_text(self):
        invalid = (
            ARTICLE_TOKEN,
            "➝➝DemoTest1234ˇˇ",
            "我想阅读文章，你可以复制打开抖音看看吗？",
            "【视频测试】长按复制打开抖音，即可观看视频 ➝➝DemoTest1234ˇˇ",
            "【文章测试】打开抖音，即可阅读文章 ➝➝DemoTest1234ˇˇ",
            "【文章测试】长按复制打开抖音 ➝➝DemoTest1234ˇˇ",
            "【文章测试】长按复制打开抖音，即可阅读文章 DemoTest1234",
            "【文章测试】长按复制打开抖音，即可阅读文章 ➝➝DemoTest1234",
            "【文章测试】长按复制打开抖音，即可阅读文章 DemoTest1234ˇˇ",
            "【文章测试】长按复制打开抖音，即可阅读文章 ➝➝1234567ˇˇ",
            "【文章测试】长按复制打开抖音，即可阅读文章 ➝➝" + "A" * 33 + "ˇˇ",
            "【文章测试】长按复制打开抖音，即可阅读文章 ➝➝AbCd_1234ˇˇ",
            "【文章测试】长按复制打开抖音，即可阅读文章 ➝➝AbCd-1234ˇˇ",
        )
        for text in invalid:
            with self.subTest(text=text):
                self.assertEqual(parser._find_article_share_codes(text), [])
                self.assertFalse(parser._has_douyin(event(Message(text))))

    def test_rule_accepts_article_code_without_url_and_existing_links(self):
        self.assertTrue(parser._has_douyin(event(Message(ARTICLE_SHARE))))
        self.assertTrue(parser._has_douyin(event(Message("https://v.douyin.com/abcdefgh/"))))

    def test_image_post_share_text_keeps_the_short_url(self):
        text = (
            "4.10 复制打开抖音，看看【作者的图文作品】配文 "
            "https://v.douyin.com/DemoVideo01/ a@b.Xy :8pm 01/01 MjP:/"
        )
        self.assertEqual(parser._find_urls(text), ["https://v.douyin.com/DemoVideo01/"])
        self.assertEqual(parser._find_article_share_codes(text), [])
        self.assertTrue(parser._has_douyin(event(Message(text))))

    def test_exact_group_share_with_at_and_trailing_junk(self):
        # 模拟图文分享格式：标题里有 @Grok，短链后面还有口令。
        text = (
            "4.10 复制打开抖音，看看【示例作者的图文作品】@Grok 这张照片怎么样，"
            "周末一起去散步# gro... https://v.douyin.com/DemoVideo01/ "
            "a@b.Xy :8pm 01/01 MjP:/"
        )
        self.assertEqual(parser._find_urls(text), ["https://v.douyin.com/DemoVideo01/"])
        self.assertEqual(parser._find_article_share_codes(text), [])
        self.assertTrue(parser._has_douyin(event(Message(text))))

    def test_short_url_ignores_stuck_junk_and_zero_width_space(self):
        cases = (
            "https://v.douyin.com/DemoVideo01/a@b.Xy",
            "https://v.douyin.com/DemoVideo01/​a@b.Xy",
        )
        for text in cases:
            with self.subTest(text=text):
                self.assertEqual(parser._find_urls(text), ["https://v.douyin.com/DemoVideo01/"])


class ArticleShareMessageTests(unittest.TestCase):
    def test_combines_text_fragments_before_recognition(self):
        # QQ 将分享文本拆开时，提示语或 token 可能跨两个 text 片段。
        pieces = [ARTICLE_SHARE[:31], ARTICLE_SHARE[31:50], ARTICLE_SHARE[50:]]
        message = [SimpleNamespace(type="text", data={"text": value}) for value in pieces]
        self.assertEqual(list(parser._iter_article_share_codes(event(message))), [{
            "title": ARTICLE_TITLE, "token": ARTICLE_TOKEN, "text": ARTICLE_SHARE,
        }])
        self.assertTrue(parser._has_douyin(event(message)))

    def test_reads_decoded_json_strings(self):
        payloads = (
            {"meta": {"news": {"desc": ARTICLE_SHARE}}},
            ARTICLE_SHARE,
        )
        for payload in payloads:
            # 默认 unicode 转义会隐藏“复制打开抖音”，必须先解码 JSON 再扫描。
            raw = json.dumps(payload, ensure_ascii=True)
            message = Message(MessageSegment.json(raw))
            with self.subTest(payload=payload):
                self.assertEqual(list(parser._iter_article_share_codes(event(message))), [{
                    "title": ARTICLE_TITLE, "token": ARTICLE_TOKEN, "text": ARTICLE_SHARE,
                }])
                self.assertTrue(parser._has_douyin(event(message)))

    def test_ignores_image_and_other_segment_data(self):
        message = [
            SimpleNamespace(type="image", data={"file": ARTICLE_SHARE, "url": ARTICLE_SHARE}),
            SimpleNamespace(type="face", data={"id": ARTICLE_SHARE}),
        ]
        self.assertEqual(list(parser._iter_article_share_codes(event(message))), [])
        self.assertFalse(parser._has_douyin(event(message)))

    def _collected_urls(self, message):
        current = event(message)
        seen, urls = set(), []
        for url in parser._iter_card_urls(current):
            url = parser._normalize_found_url(url)
            if parser._is_douyin_url(url) and url not in seen:
                seen.add(url)
                urls.append(url)
        for text in parser._iter_text_values(current):
            for url in parser._find_urls(text):
                url = parser._normalize_found_url(url)
                if url not in seen:
                    seen.add(url)
                    urls.append(url)
        return urls

    def test_reads_xml_and_share_segments(self):
        xml = (
            "<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>"
            "<msg serviceID=\"2\" url=\"https://v.douyin.com/DemoVideo01/\">"
            "<item><title>示例作者的图文作品</title></item></msg>"
        )
        xml_message = Message(MessageSegment.xml(xml))
        self.assertTrue(parser._has_douyin(event(xml_message)))
        self.assertEqual(self._collected_urls(xml_message), ["https://v.douyin.com/DemoVideo01/"])

        share_message = Message(MessageSegment.share(
            "https://v.douyin.com/DemoVideo01/", "示例作者的图文作品",
        ))
        self.assertTrue(parser._has_douyin(event(share_message)))
        self.assertEqual(self._collected_urls(share_message), ["https://v.douyin.com/DemoVideo01/"])

    def test_exact_16_16_share_text_keeps_short_link(self):
        text = (
            "4.10 复制打开抖音，看看【示例作者的图文作品】@Grok 这张照片怎么样，"
            "周末一起去散步# gro… https://v.douyin.com/DemoVideo01/ "
            "a@b.Xy :8pm 01/01 MjP:/"
        )
        self.assertEqual(parser._find_urls(text), ["https://v.douyin.com/DemoVideo01/"])
        self.assertTrue(parser._has_douyin(event(Message(text))))
        self.assertEqual(parser._find_article_share_codes(text), [])

    def test_unwraps_encoded_qq_jump_and_aweme_scheme_cards(self):
        jump = json.dumps({"meta": {"detail_1": {
            "qqdocurl": "https://c.pc.qq.com/middle.html?pfurl="
            "https%3A%2F%2Fv.douyin.com%2FDemoVideo01%2F",
        }}})
        jump_message = Message(MessageSegment.json(jump))
        self.assertTrue(parser._has_douyin(event(jump_message)))
        self.assertEqual(self._collected_urls(jump_message), ["https://v.douyin.com/DemoVideo01/"])

        scheme = json.dumps({"meta": {"detail_1": {
            "url": "snssdk1128://aweme/detail/7000000000000000332",
        }}})
        scheme_message = Message(MessageSegment.json(scheme))
        self.assertTrue(parser._has_douyin(event(scheme_message)))
        self.assertEqual(
            self._collected_urls(scheme_message),
            ["https://www.iesdouyin.com/share/video/7000000000000000332/"],
        )


class ArticleSchemaTests(unittest.TestCase):
    def test_find_item_skips_recommendations_before_requested_article(self):
        target = article_item()
        recommendation = {"aweme_id": "7000000000000000239", "desc": "推荐视频"}
        payload = {"recommendations": [recommendation], "page": {"detail": target}}
        self.assertIs(parser._find_item(payload, target["aweme_id"]), target)

    def test_find_item_without_requested_article_does_not_return_recommendation(self):
        payload = {"recommendations": [{"aweme_id": "7000000000000000239", "desc": "推荐视频"}]}
        self.assertIsNone(parser._find_item(payload, "7000000000000000044"))

    def test_article_fields_preserve_body_cover_and_high_quality_images(self):
        info = parser._parse_item(article_item())
        self.assertTrue(info["is_article"])
        self.assertEqual(info["title"], "测试文章")
        self.assertEqual(info["body"], "第一段\n\n第二段")
        self.assertEqual(info["author"], "作者")
        self.assertEqual(info["images"], ["https://img.example/high.jpg"])
        self.assertEqual(info["cover"], "https://img.example/cover.jpg")
        self.assertFalse(info.get("video_url"))

    def test_article_summary_includes_title_and_start_of_body(self):
        text = handlers._format_info(parser._parse_item(article_item()))
        self.assertIn("抖音文章", text)
        self.assertIn("测试文章", text)
        self.assertIn("第一段", text)
        self.assertIn("作者", text)

    def test_forward_text_keeps_complete_article_markdown(self):
        body = "第一段\n\n第二段\n\n" + "后续正文，不应只留下摘要。" * 100
        text = handlers._build_forward_text(parser._parse_item(article_item(body=body)))
        self.assertIn("测试文章", text)
        self.assertIn(body, text)

    def test_empty_or_malformed_article_content_reports_body_error(self):
        invalid = (None, "", "{broken", "[]", "{}", json.dumps({"markdown": "   "}))
        for content in invalid:
            item = article_item()
            item["article_info"]["article_content"] = content
            with self.subTest(content=content):
                with self.assertRaisesRegex(ValueError, "正文"):
                    parser._parse_item(item)

    def test_article_has_more_is_labeled_as_partial_body(self):
        info = parser._parse_item(article_item(has_more=True))
        self.assertTrue(info["article_partial"])
        self.assertIn("第一段", info["body"])
        self.assertIn("部分正文", handlers._format_info(info))

    def test_article_video_and_note_link_ids_remain_distinct(self):
        aid = "7000000000000000044"
        cases = (
            (f"https://www.douyin.com/article/{aid}", "article"),
            (f"https://www.douyin.com/video/{aid}", "video"),
            (f"https://www.douyin.com/note/{aid}", "note"),
            (f"https://www.iesdouyin.com/share/video/{aid}/", "video"),
            (f"https://www.iesdouyin.com/share/note/{aid}/", "note"),
        )
        for url, kind in cases:
            with self.subTest(url=url):
                self.assertEqual(parser._extract_id_and_type(url), (aid, kind))


class SharePageRecoveryTests(unittest.TestCase):
    def test_login_chrome_does_not_hide_embedded_work(self):
        aid = "7000000000000000044"
        html = (
            "<html>请先登录 验证码"
            "<script>window._ROUTER_DATA = {"
            f'"aweme_id":"{aid}","desc":"图文正文","author":{{"nickname":"作者"}},'
            '"images":[{"url_list":["https://img.example/a.jpg"]}]'
            "}</script></html>"
        )
        item = parser._item_from_share_html(html, aid)
        self.assertEqual(item["desc"], "图文正文")
        self.assertEqual(item["aweme_id"], aid)


class SharePageCookieTests(unittest.IsolatedAsyncioTestCase):
    async def fetch_pages(self, aid, *pages):
        """只替换网络传输，让同一客户端按真实流程接收并携带测试 Cookie。"""
        requests = []

        def respond(request):
            page = pages[len(requests)]
            requests.append(request)
            if isinstance(page, Exception):
                raise page
            return httpx.Response(200, text=page, headers={"set-cookie": "ttwid=anon; Path=/"})

        client = httpx.AsyncClient(transport=httpx.MockTransport(respond), trust_env=False)
        with patch.object(parser.httpx, "AsyncClient", return_value=client):
            item = await parser._fetch_from_share_page(aid, "note")
        return item, requests

    async def test_note_shell_is_reread_after_ttwid(self):
        aid = "7000000000000000332"
        shell = "<html><script>window._ROUTER_DATA = {\"itemId\": \"" + aid + "\"}</script></html>"
        work = (
            "<html><script>window._ROUTER_DATA = {"
            f'"aweme_id":"{aid}","desc":"图文正文","author":{{"nickname":"作者"}},'
            '"images":[{"url_list":["https://img.example/a.jpg"]}]'
            "}</script></html>"
        )
        item, requests = await self.fetch_pages(aid, shell, work)
        self.assertEqual([str(r.url) for r in requests], [f"https://www.iesdouyin.com/share/note/{aid}/"] * 2)
        self.assertIn("ttwid=anon", requests[1].headers["cookie"])
        self.assertEqual(item["desc"], "图文正文")
        self.assertEqual(item["aweme_id"], aid)

    async def test_embedded_work_is_not_requested_twice(self):
        aid = "7000000000000000332"
        work = (
            "<html><script>window._ROUTER_DATA = {"
            f'"aweme_id":"{aid}","desc":"一次就够","author":{{"nickname":"作者"}}'
            "}</script></html>"
        )
        item, requests = await self.fetch_pages(aid, work)
        self.assertEqual([str(r.url) for r in requests], [f"https://www.iesdouyin.com/share/note/{aid}/"])
        self.assertEqual(item["desc"], "一次就够")

    async def test_retry_only_empty_pages_and_stop_after_two_per_address(self):
        for page, attempts in [("作品已删除", 1), (httpx.ReadTimeout("offline"), 1), ("<html></html>", 2)]:
            with self.subTest(page=page):
                item, requests = await self.fetch_pages("123", *([page] * (2 * attempts)))
                self.assertIsNone(item)
                paths = [r.url.path for r in requests]
                self.assertEqual(paths, ["/share/note/123/"] * attempts + ["/share/video/123/"] * attempts)


class ArticleFetchTests(unittest.IsolatedAsyncioTestCase):
    async def test_article_page_preview_without_body_uses_complete_detail(self):
        item = article_item()
        aid = item["aweme_id"]
        preview = {
            "aweme_id": aid,
            "aweme_type": 163,
            "article_info": {"article_title": "只有标题的文章预览"},
            "author": {"nickname": "作者"},
        }
        with (
            patch.object(parser, "_fetch_from_share_page", new_callable=AsyncMock, return_value=preview),
            patch.object(parser, "_fetch_slides_info", new_callable=AsyncMock, return_value=None),
            patch.object(parser, "_fetch_detail_api", new_callable=AsyncMock, return_value=item) as detail,
            patch.object(parser.httpx, "AsyncClient", side_effect=AssertionError("禁止请求真实 HTTP")) as http,
        ):
            info = await parser._fetch_info(f"https://www.douyin.com/article/{aid}")
        detail.assert_awaited_once_with(aid)
        http.assert_not_called()
        self.assertTrue(info["is_article"])
        self.assertEqual(info["title"], "测试文章")
        self.assertEqual(info["body"], "第一段\n\n第二段")

    async def test_article_page_without_data_falls_back_to_matching_detail(self):
        item = article_item()
        aid = item["aweme_id"]
        url = f"https://www.douyin.com/article/{aid}"
        with (
            patch.object(parser, "_fetch_from_share_page", new_callable=AsyncMock, return_value=None) as page,
            patch.object(parser, "_fetch_slides_info", new_callable=AsyncMock, return_value=None),
            patch.object(parser, "_fetch_detail_api", new_callable=AsyncMock, return_value=item) as detail,
            patch.object(parser, "_resolve_share_url", new_callable=AsyncMock) as resolve,
            patch.object(parser.httpx, "AsyncClient", side_effect=AssertionError("禁止请求真实 HTTP")) as http,
        ):
            info = await parser._fetch_info(url)
        page.assert_awaited_once_with(aid, "article")
        detail.assert_awaited_once_with(aid)
        resolve.assert_not_awaited()
        http.assert_not_called()
        self.assertTrue(info["is_article"])
        self.assertEqual(info["aweme_id"], aid)
        self.assertEqual(info["title"], "测试文章")
        self.assertEqual(info["body"], "第一段\n\n第二段")

    async def test_article_detail_for_another_id_is_not_a_success(self):
        aid = "7000000000000000044"
        wrong_item = article_item()
        wrong_item["aweme_id"] = "7000000000000000239"
        with (
            patch.object(parser, "_fetch_from_share_page", new_callable=AsyncMock, return_value=None),
            patch.object(parser, "_fetch_slides_info", new_callable=AsyncMock, return_value=None),
            patch.object(parser, "_fetch_detail_api", new_callable=AsyncMock, return_value=wrong_item),
            patch.object(parser.httpx, "AsyncClient", side_effect=AssertionError("禁止请求真实 HTTP")) as http,
        ):
            with self.assertRaises(ValueError):
                await parser._fetch_info(f"https://www.douyin.com/article/{aid}")
        http.assert_not_called()

    async def test_slidesinfo_supplies_the_note_when_share_page_is_empty(self):
        aid = "7000000000000000044"
        item = {
            "aweme_id": aid,
            "desc": "图文正文",
            "author": {"nickname": "作者"},
            "images": [{"url_list": ["https://img.example/a.jpg"]}],
        }
        with (
            patch.object(parser, "_fetch_from_share_page", new_callable=AsyncMock, return_value=None),
            patch.object(parser, "_fetch_slides_info", new_callable=AsyncMock, return_value=item) as slides,
            patch.object(parser, "_fetch_detail_api", new_callable=AsyncMock) as detail,
            patch.object(parser.httpx, "AsyncClient", side_effect=AssertionError("禁止请求真实 HTTP")) as http,
        ):
            info = await parser._fetch_info(f"https://www.douyin.com/note/{aid}")
        slides.assert_awaited_once_with(aid)
        detail.assert_not_awaited()
        http.assert_not_called()
        self.assertTrue(info["is_images"])
        self.assertEqual(info["desc"], "图文正文")
        self.assertEqual(info["author"], "作者")


class ArticleShareReplyTests(unittest.IsolatedAsyncioTestCase):
    async def test_message_with_article_code_and_real_url_uses_real_url(self):
        item = article_item()
        url = f"https://www.douyin.com/article/{item['aweme_id']}"
        current_event = event(Message(ARTICLE_SHARE + "\n" + url))
        info = parser._parse_item(item)
        matcher = Mock(send=AsyncMock(), finish=AsyncMock(side_effect=FinishedException))
        bot = Mock(self_id="999", call_api=AsyncMock())
        with (
            patch.object(parser, "_fetch_info", new_callable=AsyncMock, return_value=info) as fetch,
            patch.object(handlers, "prepare_result") as prepare,
            patch.object(handlers, "mark_delivered") as delivered,
            patch.object(handlers, "_download_image", new_callable=AsyncMock, return_value=None),
            patch.object(handlers, "_download_to_temp", new_callable=AsyncMock) as video,
            patch.object(handlers, "_send_forward", new_callable=AsyncMock) as forward,
            patch.object(handlers.httpx, "AsyncClient", side_effect=AssertionError("禁止请求真实 HTTP")) as http,
        ):
            with self.assertRaises(FinishedException):
                await handlers.handle_douyin.__wrapped__(current_event, matcher, bot)
        fetch.assert_awaited_once_with(url)
        prepare.assert_called_once_with("douyin", info)
        delivered.assert_called_once_with()
        forward.assert_awaited_once_with(bot, current_event, info)
        matcher.send.assert_not_awaited()
        matcher.finish.assert_awaited_once_with()
        self.assertIn("第一段", handlers._build_forward_text(info))
        self.assertNotIn("暂时无法免费还原", handlers._build_forward_text(info))
        video.assert_not_awaited()
        http.assert_not_called()
        bot.call_api.assert_not_awaited()

    async def test_long_article_forward_preserves_text_without_video_download(self):
        body = "\n\n".join(
            f"第{number}段：" + "这是应当完整保留的文章正文。" * 35
            for number in range(20)
        )
        info = parser._parse_item(article_item(body=body))
        # 某些旧作品字段即使混入视频地址，文章仍只按文章发送。
        info["images"] = []
        info["is_images"] = False
        info["video_url"] = "https://video.example.invalid/unrelated.mp4"
        expected = handlers._build_forward_text(info)
        bot = Mock(self_id="999", call_api=AsyncMock())
        with (
            patch.object(handlers, "_download_image", new_callable=AsyncMock) as image,
            patch.object(handlers, "_download_to_temp", new_callable=AsyncMock) as video,
            patch.object(handlers.httpx, "AsyncClient", side_effect=AssertionError("禁止请求真实 HTTP")) as http,
        ):
            await handlers._send_forward(bot, event(Message("文章测试")), info)
        image.assert_not_awaited()
        video.assert_not_awaited()
        http.assert_not_called()
        bot.call_api.assert_awaited_once()
        self.assertEqual(bot.call_api.await_args.args[0], "send_private_forward_msg")
        self.assertEqual(bot.call_api.await_args.kwargs["user_id"], 1)
        nodes = bot.call_api.await_args.kwargs["messages"]
        self.assertGreater(len(nodes), 1)
        self.assertTrue(all(node.type == "node" for node in nodes))
        # 只检查完整拼接结果，不固定每个片段的边界，便于后续调整安全发送长度。
        text = "".join(str(node.data["content"]) for node in nodes)
        self.assertEqual(text, expected)
        self.assertIn(body, text)

    async def test_video_failure_keeps_text_and_does_not_base64_the_file(self):
        import os
        import tempfile
        from pathlib import Path

        fd, path = tempfile.mkstemp(suffix=".mp4")
        os.close(fd)
        Path(path).write_bytes(b"video-bytes")
        info = {
            "title": "视频标题",
            "author": "作者",
            "url": "https://www.douyin.com/video/1",
            "desc": "",
            "is_images": False,
            "is_article": False,
            "images": [],
            "video_url": "https://video.example.invalid/a.mp4",
        }

        async def call_api(api, **kwargs):
            for node in kwargs["messages"]:
                for segment in node.data["content"]:
                    if segment.type == "video":
                        raise RuntimeError("video rejected")

        bot = Mock(self_id="999", call_api=AsyncMock(side_effect=call_api))
        with patch.object(handlers, "_download_to_temp", new_callable=AsyncMock, return_value=path):
            await handlers._send_forward(bot, event(Message("视频")), info)
        self.assertEqual(bot.call_api.await_count, 2)
        text_call, video_call = bot.call_api.await_args_list
        text = "".join(str(node.data["content"]) for node in text_call.kwargs["messages"])
        self.assertIn("视频标题", text)
        video_segment = video_call.kwargs["messages"][0].data["content"][0]
        self.assertEqual(video_segment.type, "video")
        file_arg = video_segment.data["file"]
        self.assertEqual(file_arg, os.path.abspath(path))
        self.assertNotIn("base64://", file_arg)
        self.assertFalse(file_arg.startswith("file:"))
        self.assertFalse(Path(path).exists())

    async def test_unresolved_article_code_replies_with_title_and_limit(self):
        matcher = Mock(send=AsyncMock(), finish=AsyncMock(side_effect=FinishedException))
        bot = Mock(self_id="999")
        with (
            patch.object(parser, "_fetch_info", new_callable=AsyncMock) as fetch,
            patch.object(handlers.httpx, "AsyncClient", side_effect=AssertionError("禁止请求真实 HTTP")) as http,
            patch.object(handlers, "_download_image", new_callable=AsyncMock) as download,
            patch.object(handlers, "_send_forward", new_callable=AsyncMock) as forward,
            patch.object(handlers, "prepare_result") as prepare,
        ):
            # 绕过去重装饰器，只验证本入口，不创建共享去重或生产运行数据。
            with self.assertRaises(FinishedException):
                await handlers.handle_douyin.__wrapped__(event(Message(ARTICLE_SHARE)), matcher, bot)
        fetch.assert_not_awaited()
        http.assert_not_called()
        download.assert_not_awaited()
        forward.assert_not_awaited()
        prepare.assert_not_called()
        matcher.send.assert_not_awaited()
        matcher.finish.assert_awaited_once()
        reply = str(matcher.finish.await_args.args[0])
        self.assertIn("抖音文章口令", reply)
        self.assertIn(ARTICLE_TITLE, reply)
        self.assertIn("暂时无法免费还原", reply)
        self.assertNotIn("https://v.douyin.com/" + ARTICLE_TOKEN, reply)


if __name__ == "__main__":
    unittest.main()
