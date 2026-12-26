"""实际抓取/发送函数的离线集成：只写临时日志、只调用假 Bot。"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import httpx
import nonebot
from src.bot_core import qq_image
from src.bot_core.json_store import atomic_write_json
try:
    nonebot.get_driver()
except ValueError:
    nonebot.init(_env_file=None)
from src.plugins.bilibili_monitor import config as bc, handlers as bh, forward as bf, api as ba
from src.plugins.twitter_monitor import config as xc, handlers as xh, forward as xf, feed as feed


class TwitterFeedUnicodeTests(unittest.TestCase):
    # 使用合成 RSSHub JSON；不读取真实订阅，不访问网站，也不调用 QQ。
    def test_json_feed_repairs_lone_surrogates_in_all_persisted_text_fields(self):
        data = json.loads(r'''{"item":[{
            "title":"中文😀\ud835末尾", "author":"作者\udc9c",
            "guid":"guid\ud835", "link":"https://x.com/Author/status/11?label=\ud835",
            "description":"<img src=\"https://test.local/image?label=\udc9c\">"
        }]}''')
        item = feed._parse_json_feed(data)[0]
        self.assertEqual(item["title"], "中文😀�末尾")
        self.assertEqual(item["text"], "中文😀�末尾")
        self.assertEqual(item["author"], "作者�")
        self.assertEqual(item["guid"], "guid�")
        self.assertEqual(item["link"], "https://x.com/Author/status/11?label=�")
        self.assertEqual(item["images"], ["https://test.local/image?label=�"])
        self.assertEqual(item["status_id"], "11")
        # 覆盖最终载荷而不是仅检查辅助函数：所有待写 JSON 字段都能严格编码 UTF-8。
        json.dumps(item, ensure_ascii=False).encode("utf-8")

    def test_json_feed_preserves_complete_pairs_chinese_and_emoji(self):
        # 直接构造显式 UTF-16 单元，模拟上游库保留代理对的字符串。
        # 真正 JSON 的合法 \ud835\udc9c 通常已由 json.loads 合并，此输入更严格。
        pair = "\ud835\udc9c"
        data = {"item": [{"title": "中文😀" + pair, "author": "作者" + pair,
                          "guid": "guid" + pair,
                          "link": "https://x.com/Author/status/11?label=" + pair,
                          "description": '<img src="https://test.local/' + pair + '">'}]}
        item = feed._parse_json_feed(data)[0]
        self.assertEqual(item["text"], "中文😀𝒜")
        self.assertEqual(item["author"], "作者𝒜")
        self.assertEqual(item["guid"], "guid𝒜")
        self.assertEqual(item["link"], "https://x.com/Author/status/11?label=𝒜")
        self.assertEqual(item["images"], ["https://test.local/𝒜"])
        json.dumps(item, ensure_ascii=False).encode("utf-8")

    def test_description_fallback_and_author_list_are_repaired(self):
        data = {"item": [{"title": "", "author": [{"name": "作者\ud835"}],
                          "description": "<p>中文😀\ud835\udc9c\udc9c</p>",
                          "link": "https://x.com/Author/status/11"}]}
        item = feed._parse_json_feed(data)[0]
        self.assertEqual(item["text"], "中文😀𝒜�")
        self.assertEqual(item["author"], "作者�")
        json.dumps(item, ensure_ascii=False).encode("utf-8")


class SubscriptionImageTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_bilibili_falls_back_to_direct_download(self):
        client = httpx.AsyncClient
        proxy = "http://proxy.invalid:8888"
        routes = []

        def make_client(**options):
            route = options.get("proxy")
            routes.append(route)
            self.assertFalse(options["trust_env"])
            self.assertTrue(options["follow_redirects"])

            def reply(request):
                self.assertEqual(request.extensions["timeout"]["read"], 20)
                if route:
                    return httpx.Response(200, text="<html>登录</html>", headers={"content-type": "text/html"})
                return httpx.Response(200, content=b"image", headers={"content-type": "image/png"})

            return client(timeout=options["timeout"], transport=httpx.MockTransport(reply))

        with patch.object(httpx, "AsyncClient", side_effect=make_client):
            url = "https://example.invalid/photo.png"
            self.assertEqual(await bf._download_image(url, proxy), b"image")
            self.assertEqual(routes, [proxy, None])
            routes.clear()
            self.assertIsNone(await xf._download_image(url, proxy))
            self.assertEqual(routes, [proxy])

    async def test_unusable_image_is_skipped_without_request_or_large_allocation(self):
        client = httpx.AsyncClient
        transport = httpx.MockTransport(lambda request: httpx.Response(200, content=b"1234"))
        with patch.object(qq_image, "MAX_DOWNLOAD_BYTES", 3), patch.object(
            httpx, "AsyncClient", return_value=client(transport=transport),
        ) as make_client:
            for url in (None, {}, "httpbroken", "file:///image"):
                self.assertIsNone(await bf._download_image(url))
                self.assertIsNone(await xf._download_image(url))
            make_client.assert_not_called()
            self.assertIsNone(await xf._download_image("https://example.invalid/photo"))
            make_client.assert_called_once()

    async def test_empty_error_and_json_are_not_forwarded_as_images(self):
        client = httpx.AsyncClient
        for response in (httpx.Response(200), httpx.Response(503, content=b"busy"), httpx.Response(200, json={"error": 1})):
            with self.subTest(status=response.status_code, body=response.content):
                transport = httpx.MockTransport(lambda request: response)
                with patch.object(httpx, "AsyncClient", return_value=client(transport=transport)):
                    self.assertIsNone(await xf._download_image("https://example.invalid/photo"))


class DeliveryIntegrationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        for settings in (bc, xc):
            self.enterContext(patch.object(settings, "_proxy", return_value=""))
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.bcfg = {"subscriptions": [{"uid": "123", "name": "作者", "groups": [1, 2]}]}
        self.xcfg = {"subscriptions": [{"screen_name": "Author", "feed_url": "https://test.local/feed", "groups": [1, 2]}]}
        # 此组验证旧版逐条投递；摘要合并由独立测试覆盖。
        self.bcfg["digest_groups"] = self.xcfg["digest_groups"] = {"1": False, "2": False}
        self.bot = Mock(self_id="11", send_group_msg=AsyncMock(), call_api=AsyncMock())
        for config, cfg, prefix, forward in [(bc, self.bcfg, "b", bf), (xc, self.xcfg, "x", xf)]:
            patches = [patch.object(config, "DELIVERY_FILE", root / (prefix + "-delivery.json")),
                       patch.object(config, "STATE_FILE", root / (prefix + "-state.json")),
                       patch.object(config, "_load_config", return_value=cfg),
                       patch.object(forward, "_get_bot", return_value=self.bot),
                       patch.object(forward, "_download_image", AsyncMock(return_value=b"image"))]
            for p in patches:
                p.start()
                self.addCleanup(p.stop)
        quiet = patch("src.bot_core.subscription_queue.should_skip_push", return_value=False)
        quiet.start()
        self.addCleanup(quiet.stop)
        # 队列构造时已保存回调引用，不能只替换 forward 模块的同名函数。
        for queue in (bh._queue, xh._queue):
            p = patch.object(queue, "bot_provider", return_value=self.bot)
            p.start()
            self.addCleanup(p.stop)

    async def test_bili_first_baseline_does_not_enqueue_history(self):
        with patch.object(ba, "_fetch_dynamics", AsyncMock(return_value=[{"guid": "10", "text": "old"}])):
            await bh._fetch_once()
        self.assertEqual(bc._load_state()["last_guid"]["123"], "10")
        self.assertEqual(bc._load_state()["events"], [])
        self.bot.send_group_msg.assert_not_awaited()

    async def test_bili_text_is_not_repeated_when_forward_fails_then_recovers(self):
        atomic_write_json(bc.STATE_FILE, {"last_guid": {"123": "10"}})
        with patch.object(ba, "_fetch_dynamics", AsyncMock(return_value=[
                {"guid": "11", "text": "new", "images": ["https://test.local/image"]}, {"guid": "10"}])):
            await bh._fetch_once()
        self.assertEqual(bc._load_state()["last_guid"]["123"], "11")
        self.assertEqual(len(bc._load_state()["events"]), 1)
        self.bot.send_group_msg.assert_not_awaited()
        async def forward(api, **kwargs):
            if kwargs["group_id"] == 1:
                raise TimeoutError("first group")
        self.bot.call_api.side_effect = forward
        await bh._queue.drain()
        self.assertEqual(self.bot.send_group_msg.await_count, 2)
        state = bc._load_state()
        targets = state["events"][0]["targets"]
        self.assertEqual(targets[0]["cursor"], 1)
        self.assertTrue(targets[1]["done"])
        targets[0]["next_attempt_at"] = 0
        bc._save_state(state)
        self.bot.call_api.side_effect = None
        await bh._queue.drain()
        self.assertEqual(self.bot.send_group_msg.await_count, 2)
        self.assertEqual(self.bot.call_api.await_count, 3)

    async def test_twitter_keeps_image_only_filter_and_queues_before_sending(self):
        atomic_write_json(xc.STATE_FILE, {"last_id": {"Author": "10"}})
        with patch.object(feed, "_fetch_feed", AsyncMock(return_value=[
                {"status_id": "11", "text": "plain", "images": []},
                {"status_id": "12", "text": "image", "images": ["https://test.local/image"]}])):
            await xh._fetch_once()
        state = xc._load_state()
        self.assertEqual(state["last_id"]["Author"], "12")
        self.assertEqual(len(state["events"]), 1)
        self.assertEqual(state["events"][0]["item"]["text"], "image")
        self.bot.call_api.assert_not_awaited()
        await xh._queue.drain()
        self.assertEqual(self.bot.call_api.await_count, 2)

    async def test_twitter_repairs_unicode_before_queue_save_and_forward_confirmation(self):
        atomic_write_json(xc.STATE_FILE, {"last_id": {"Author": "10"}})
        data = json.loads(r'''{"item":[{
            "title":"中文😀\ud835\udc9c和\ud835", "author":"作者\udc9c",
            "link":"https://x.com/Author/status/11",
            "description":"<img src=\"https://test.local/image\">"
        }]}''')
        items = feed._parse_json_feed(data)
        sent = []

        async def check_persisted_before_send(api, **kwargs):
            self.assertEqual(api, "send_group_forward_msg")
            state = xc._load_state()
            self.assertEqual(state["last_id"]["Author"], "11")
            self.assertEqual(state["events"][0]["item"]["text"], "中文😀𝒜和�")
            target = next(t for t in state["events"][0]["targets"]
                          if int(t["gid"]) == kwargs["group_id"])
            self.assertEqual(target["cursor"], 0)
            self.assertFalse(target["done"])
            # 假 QQ 接口同样拒绝无法编码的昵称与正文，防止只修复写盘却把坏字符传给 QQ。
            texts = []
            for node in kwargs["messages"]:
                node.data["nickname"].encode("utf-8")
                for segment in node.data["content"]:
                    if segment.type == "text":
                        segment.data["text"].encode("utf-8")
                        texts.append(segment.data["text"])
            sent.append((kwargs["group_id"], texts))

        self.bot.call_api.side_effect = check_persisted_before_send
        with patch.object(feed, "_fetch_feed", AsyncMock(return_value=items)):
            await xh._fetch_once()
        self.bot.call_api.assert_not_awaited()
        state = xc._load_state()
        self.assertEqual(state["last_id"]["Author"], "11")
        self.assertEqual(len(state["events"]), 1)
        await xh._queue.drain()
        self.assertEqual([gid for gid, texts in sent], [1, 2])
        self.assertTrue(all("中文😀𝒜和�" in texts[0] for gid, texts in sent))
        targets = xc._load_state()["events"][0]["targets"]
        self.assertTrue(all(t["cursor"] == 1 and t["done"] and t["attempts"] == 0
                            for t in targets))

    async def test_subscription_removed_during_image_download_is_not_sent(self):
        async def download(url, proxy):
            self.xcfg["subscriptions"][0]["groups"].clear()
            return b"image"
        atomic_write_json(xc.STATE_FILE, {"last_id": {"Author": "10"}})
        with patch.object(feed, "_fetch_feed", AsyncMock(return_value=[
                {"status_id": "11", "images": ["https://test.local/image"]}])):
            await xh._fetch_once()
        with patch.object(xf, "_download_image", download):
            await xh._queue.drain()
        self.bot.call_api.assert_not_awaited()
