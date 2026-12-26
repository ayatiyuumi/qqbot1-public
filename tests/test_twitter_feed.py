"""twitter RSS 错误信息：确认日志能写出 RSSHub 的具体原因。"""

from __future__ import annotations

import unittest

import httpx
import nonebot
from nonebot.adapters.onebot.v11 import Adapter

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.twitter_monitor import feed


class TwitterFeedErrorTests(unittest.TestCase):
    def test_age_restricted_is_translated(self) -> None:
        resp = httpx.Response(503, json={"error": {"message": "User is age-restricted"}})
        detail = feed._http_error_detail(resp)
        self.assertIn("年龄限制", detail)
        self.assertIn("登录凭证", detail)

    def test_other_json_error_is_kept(self) -> None:
        resp = httpx.Response(503, json={"error": {"message": "Rate exceeded"}})
        self.assertIn("Rate exceeded", feed._http_error_detail(resp))

    def test_untrusted_text_is_not_copied_to_diagnostics(self) -> None:
        raw = "token=private-test example.invalid/hidden"
        self.assertEqual(feed._http_error_detail(httpx.Response(503, json={"error": {"message": raw}})), "")
        self.assertEqual(feed.error_summary(ValueError(f"HTTP 502 {raw}")), "RSS 服务返回 HTTP 502")
        self.assertNotIn(raw, feed.error_summary(httpx.ReadTimeout(raw)))

    def test_rss_atom_and_package_keep_different_sources_for_body_and_image_base(self):
        title = "标题"
        body = '真实正文<img src="/sample.png">'
        xml = f"<title>{title}</title><link>https://x.com/name/status/123</link>"
        rss = f"<rss><channel><item>{xml}<description><![CDATA[{body}]]></description></item></channel></rss>"
        atom = f"<feed><entry>{xml}<content><![CDATA[{body}]]></content></entry></feed>"
        for source in (rss, atom):
            item = feed._parse_feed(source, "https://feed.invalid/rss")[0]
            self.assertEqual(item["text"], "真实正文")
            self.assertEqual(item["images"], ["https://feed.invalid/sample.png"])
        items = feed._parse_json_feed({"item": [
            None, {"title": [], "description": {}, "author": 1, "pubDate": 123},
            {"title": title, "description": body, "author": [{"name": "张三"}],
             "link": "https://x.com/name/status/123"},
        ]})
        self.assertEqual(items[-1]["author"], "张三")
        self.assertEqual(items[-1]["text"], title)
        self.assertEqual(items[-1]["images"], ["https://x.com/sample.png"])

    def test_non_json_error_has_no_detail(self) -> None:
        resp = httpx.Response(502, text="bad gateway")
        self.assertEqual(feed._http_error_detail(resp), "")


class FeedErrorLogTests(unittest.TestCase):
    def setUp(self) -> None:
        from src.plugins.twitter_monitor import handlers

        self.handlers = handlers
        handlers._feed_fail_streak.clear()
        handlers._feed_retry_after.clear()

    def test_timeout_logs_first_and_every_tenth(self) -> None:
        from unittest.mock import patch

        with patch.object(self.handlers.logger, "warning") as warning:
            for _ in range(9):
                self.handlers._log_feed_error("someone", httpx.ReadTimeout(""))
            self.assertEqual(warning.call_count, 1)
            self.handlers._log_feed_error("someone", httpx.ReadTimeout(""))
            self.assertEqual(warning.call_count, 2)
            self.assertIn("连续 10 次", warning.call_args.args[0])

    def test_age_restriction_pauses_that_account(self) -> None:
        import time
        from unittest.mock import patch

        exc = ValueError("请求 RSS 失败（HTTP 503）：该账号有年龄限制，登录凭证看不到")
        with patch.object(self.handlers.logger, "warning") as warning:
            self.handlers._log_feed_error("demo_author", exc)
        self.assertGreater(self.handlers._feed_retry_after["demo_author"], time.time())
        self.assertIn("30 分钟内不再请求", warning.call_args.args[0])
        self.handlers._note_feed_ok("demo_author")
        self.assertNotIn("demo_author", self.handlers._feed_retry_after)


if __name__ == "__main__":
    unittest.main()
