"""离线验证链接、Gitee 响应格式和失败降级，不调用模型或发送 QQ 消息。"""

import base64
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import nonebot
from nonebot.adapters.onebot.v11 import Message, MessageSegment

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()

from src.plugins.gitee_parser import api, config, handlers, summary


class GiteeLinksTests(unittest.TestCase):
    def test_repo_and_subpages(self):
        for suffix in ("", ".git", "/tree/master", "/blob/master/README.md", "?from=qq", "."):
            self.assertEqual(
                handlers._parse_repo("https://gitee.com/oschina/git-osc" + suffix),
                ("oschina", "git-osc", "https://gitee.com/oschina/git-osc"),
            )
        self.assertIsNotNone(handlers._parse_repo("https://www.gitee.com/a/b"))
        for url in ("https://gitee.com/api/v5", "https://gitee.com/explore/all", "https://gitee.com/a/.git", "https://gitee.com.evil/a/b"):
            self.assertIsNone(handlers._parse_repo(url))

    def test_skip_reserved_link_and_decode_card(self):
        text = "https://gitee.com/api/v5 然后 https://gitee.com/a/b"
        event = SimpleNamespace(get_message=lambda: Message(text))
        self.assertEqual(handlers._first_gitee_url(event), "https://gitee.com/a/b")
        card = json.dumps({"meta": {"url": "https://gitee.com/a/b"}}).replace("/", "\\/")
        event = SimpleNamespace(get_message=lambda: Message(MessageSegment.json(card)))
        self.assertEqual(handlers._first_gitee_url(event), "https://gitee.com/a/b")


class GiteeApiTests(unittest.IsolatedAsyncioTestCase):
    async def test_readme_decoding_and_bad_responses(self):
        raw = "中文说明" * 2000
        encoded = base64.b64encode(raw.encode()).decode()
        cases = [
            ({"encoding": "base64", "content": encoded[:12] + "\n" + encoded[12:]}, raw[:config.README_MAX_CHARS]),
            ({"encoding": "base64", "content": "%%%"}, None),
            ({"encoding": "unknown", "content": "abc"}, None),
            ([], None),
            ({"content": ""}, None),
        ]
        for payload, expected in cases:
            with patch.object(api, "_request", AsyncMock(return_value=httpx.Response(200, json=payload))):
                self.assertEqual(await api._fetch_readme("a", "b"), expected)

    async def test_info_license_and_failures(self):
        for license_value in ("MIT", {"spdx_id": "MIT"}):
            with patch.object(api, "_request", AsyncMock(return_value=httpx.Response(200, json={"full_name": "a/b", "license": license_value} ))):
                self.assertIn("MIT", await api._fetch_repo_info("a", "b"))
        for status in (403, 429, 500):
            with patch.object(api, "_request", AsyncMock(return_value=httpx.Response(status))):
                self.assertIsNone(await api._fetch_repo_info("a", "b"))
                self.assertIsNone(await api._fetch_readme("a", "b"))
        with patch.object(api, "_request", AsyncMock(return_value=httpx.Response(404))):
            self.assertIn("不存在", await api._fetch_repo_info("a", "b"))

    async def test_no_evidence_skips_model(self):
        with patch.object(summary, "_get_summary_model") as model:
            self.assertIsNone(await summary._summarize_repo("a", "b", None, None))
            self.assertIsNone(await summary._summarize_repo("a", "b", "仓库 a/b 不存在，或为私有仓库", None))
            model.assert_not_called()


if __name__ == "__main__":
    unittest.main()
