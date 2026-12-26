"""卡片字段、文本深度和分享地址的纯函数回归。"""

from datetime import datetime
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from src.bot_core.share_card import (
    card_payload, card_urls, first_reference, format_publish_time, message_card_urls, preview_strings, strings_in,
)
from src.bot_core.share_identity import canonical_url


class ShareCardTests(unittest.TestCase):
    def test_skip_non_object_card_values_without_decoding(self):
        with patch("src.bot_core.share_card.json.loads") as decode:
            for value in ("普通标题", "https://example.invalid/a", " []", "", "  "):
                self.assertEqual(card_payload(value), {})
            decode.assert_not_called()
        self.assertEqual(card_payload('  {"title":"标题"}'), {"title": "标题"})

    def test_card_priority_skips_unrelated_and_stops_after_first_hit(self):
        def texts():
            raise AssertionError("命中卡片后不应继续读取文字")
            yield "unused"

        ref = first_reference(["other", "url", "later"], texts(), lambda u: u if u == "url" else None, str.split)
        self.assertEqual(ref, "url")
        self.assertEqual(first_reference([], ["", "first second"], str, str.split), "first")
        self.assertIsNone(first_reference([], [], str, str.split))

    def test_each_platform_selects_its_own_segment_types_and_expansion_order(self):
        card = {"meta": {"news": {"jumpUrl": "inner"}}}
        packet = {"meta": {"news": {"jumpUrl": "outer"}}, "data": json.dumps(card)}
        segments = [
            SimpleNamespace(type="json", data=packet),
            {"type": "json", "data": None},
            {"type": "text", "data": card},
            {"type": "xml", "data": {"source": ["xml"]}},
            SimpleNamespace(type="share", data={"url": "share"}),
        ]
        json_only = ["outer", "inner"]
        self.assertEqual(list(message_card_urls(segments, card_urls)), json_only)
        self.assertEqual(list(message_card_urls(segments, card_urls, all_segments=True)), [*json_only, "inner"])
        urls = message_card_urls(segments, card_urls, expand=lambda value: [value, "extra"])
        self.assertEqual(list(urls), [*json_only, "xml", "extra", "share", "extra"])

    def test_publish_time_preserves_local_timezone_and_platform_zero_rules(self):
        for stamp in ("0", 1, "1712345678", 1712345678.7):
            expected = datetime.fromtimestamp(int(stamp)).strftime("%Y-%m-%d %H:%M")
            self.assertEqual(format_publish_time(stamp), expected)
            self.assertEqual(format_publish_time(stamp, positive_only=True), expected if int(stamp) else "未知")
        for invalid in (None, "", "broken", 10**50, float("inf"), float("nan")):
            self.assertEqual(format_publish_time(invalid), "未知")
        self.assertEqual(format_publish_time(-1, positive_only=True), "未知")

    def test_preserves_field_order_and_original_url(self):
        payload = {"meta": {"news": {"jumpUrl": "3"}, "detail_1": {"url": "2", "qqdocurl": " 1 "}}}
        for data in (payload, json.dumps(payload)):
            self.assertEqual(list(card_urls(data)), [" 1 ", "2", "3"])
        payload["meta"]["detail_1"] = 123
        self.assertEqual(list(card_urls(payload)), ["3"])
        for broken in ("{", "[]", None, {"meta": []}):
            self.assertEqual(list(card_urls(broken)), [])

    def test_depth_limit_only_for_preview(self):
        value = ["八层", ["九层"]]
        for _ in range(7):
            value = {"忽略字段名": value}
        self.assertEqual(list(preview_strings(value)), ["八层"])
        self.assertEqual(list(strings_in(value)), ["八层", "九层"])

    def test_deep_or_cyclic_values_and_repeated_shared_nodes(self):
        deep = ["正文"]
        for _ in range(2000):
            deep = [deep]
        self.assertEqual(list(strings_in(deep)), ["正文"])
        shared = {"text": "两次"}
        cyclic = [shared]
        cyclic.extend([cyclic, shared])
        self.assertEqual(list(strings_in(cyclic)), ["两次", "两次"])

    def test_identity_preserves_content_and_repeated_values(self):
        self.assertEqual(canonical_url("http://example.test/a/?z=1&v=b&utm_source=x&v=a&from=chat"),
                         "https://example.test/a?v=b&v=a&z=1")
        self.assertEqual(canonical_url("https://bbs.byr.cn/#!article/News/101"), "byr:News:101")
        self.assertEqual(canonical_url("https://www.bilibili.com/opus/42"), "bilibili:dynamic:42")
        self.assertEqual(canonical_url("https://www.bilibili.com/42"), "https://www.bilibili.com/42")
        self.assertEqual(canonical_url("https://[invalid"), "https://[invalid")
