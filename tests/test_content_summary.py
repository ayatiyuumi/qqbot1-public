"""共用 AI 总结：开关/短文跳过、模型失败静默、以及知乎卡片集成。"""

from __future__ import annotations

import unittest
from types import ModuleType
from unittest.mock import AsyncMock, patch

import httpx
import nonebot
from nonebot.adapters.onebot.v11 import Adapter

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.bot_core import content_summary
from src.bot_core.share_preview import Share
from src.plugins.weibo_parser import parser as weibo_parser
from src.plugins.xiaohongshu_parser import parser as xhs_parser
from src.plugins.zhihu_parser import parser as zhihu_parser


class ContentSummaryHelperTests(unittest.IsolatedAsyncioTestCase):
    async def test_update_drops_stale_summary_when_disabled_short_or_failed(self):
        settings = ModuleType("test_settings")
        settings.SUMMARY_MODEL_COMMAND = "test"
        for enabled, length, expected_calls in ((False, 800, 0), (True, 799, 0), (True, 800, 1)):
            data = {"article_body": " ".join("甲" * length), "ai_summary": "旧摘要"}
            settings.ENABLE_AI_SUMMARY = enabled
            with self.subTest(enabled=enabled, length=length), patch.object(
                content_summary, "chat_complete", new=AsyncMock(return_value=None)
            ) as complete:
                await content_summary.update_article_summary(data, settings, platform="测试", log_tag="test")
                self.assertIsNone(data["ai_summary"])
                self.assertEqual(complete.await_count, expected_calls)
                if expected_calls:
                    self.assertEqual(complete.await_args.kwargs["model_command"], "test")

    async def test_long_articles_count_non_whitespace_and_cap_summary(self):
        body = "正文" * 400
        with patch.object(content_summary, "chat_complete", new=AsyncMock(return_value="摘" * 120)) as complete:
            self.assertIsNone(await content_summary.summarize_long_article(" ".join(body[:-1])))
            self.assertIsNone(await content_summary.summarize_long_article(body, enabled=False))
            complete.assert_not_awaited()

            result = await content_summary.summarize_long_article(body, platform="知乎")
            self.assertEqual(result, "摘" * 99 + "…")
            complete.assert_awaited_once()

    async def test_default_retries_in_chat_order_and_stops_on_success(self):
        order = ["grok", "wbflash", "deepseek"]
        models = [
            {"command": name, "base_url": "https://model.invalid", "model": name, "api_key": "fixture"}
            for name in reversed(order)
        ]
        with (
            patch.object(content_summary, "load_models", return_value=models),
            patch.object(content_summary, "_chat_complete_once", new=AsyncMock(side_effect=[None, "答案"])) as complete,
        ):
            self.assertEqual(await content_summary.chat_complete([]), "答案")
        self.assertEqual([call.args[0]["command"] for call in complete.await_args_list], order[:2])

    def test_malformed_entries_and_blank_keys_never_displace_the_first_ready_command(self):
        from src.bot_core import search_model
        usable = dict(command="grok", api_key="fake", base_url="https://example.invalid", model="test")
        other = dict(usable, command="deepseek")
        invalid = [
            None, 3, [], dict(usable, command=[]), dict(usable, model="   "),
            dict(usable, api_key=" "), dict(usable, api_key=["not-text"]), dict(usable, base_url=True),
        ]
        self.assertEqual(search_model.ordered_models([*invalid, other, usable]), [usable, other])
        self.assertEqual(search_model.ordered_models([*invalid, other], "wbflash"), [])
        self.assertIs(search_model.ordered_models([*invalid, usable, dict(usable)])[0], usable)

    def test_invalid_model_file_logs_only_the_error_type(self):
        from src.bot_core import search_model
        with (
            patch.object(search_model, "load_json", side_effect=ValueError("example-secret")),
            patch.object(content_summary.logger, "warning") as warn,
        ):
            self.assertEqual(content_summary.load_models(), [])
        warn.assert_called_once()
        self.assertNotIn("example-secret", str(warn.call_args))
        self.assertIn("ValueError", str(warn.call_args))

    def test_default_selects_grok_even_when_other_models_come_first(self):
        other = {"command": "deepseek", "api_key": "other-test", "base_url": "https://old.invalid", "model": "old"}
        grok = {"command": "grok", "api_key": "grok-test", "base_url": "https://new.invalid", "model": "new"}
        with patch.object(content_summary, "load_models", return_value=[other, grok]):
            self.assertIs(content_summary.get_summary_model(), grok)
            self.assertIs(content_summary.get_summary_model("deepseek"), other)

    async def test_disabled_or_short_skips_model(self):
        with patch.object(content_summary, "chat_complete", new=AsyncMock()) as mock_chat:
            self.assertIsNone(
                await content_summary.summarize_text("足够长的正文" * 20, enabled=False)
            )
            self.assertIsNone(await content_summary.summarize_text("太短了", min_chars=80))
            mock_chat.assert_not_called()

    async def test_summarize_text_truncates_and_returns(self):
        async def fake_complete(messages, **kwargs):
            user = messages[1]["content"]
            self.assertIn("正文：", user)
            self.assertIn("平台：知乎", user)
            self.assertTrue(user.endswith("…") or "…" in user)
            return "这是一段摘要"

        long_body = "这是一段很长的正文内容，用来触发截断。" * 200
        with patch.object(
            content_summary, "chat_complete", new=AsyncMock(side_effect=fake_complete)
        ):
            result = await content_summary.summarize_text(
                long_body,
                max_chars=100,
                title="标题",
                platform="知乎",
                min_chars=10,
            )
        self.assertEqual(result, "这是一段摘要")

    async def test_chat_complete_http_error_returns_none(self):
        model = {
            "command": "deepseek",
            "base_url": "https://example.invalid/v1",
            "model": "demo",
            "api_key": "sk-test",
        }
        with (
            patch.object(content_summary, "load_models", return_value=[model]),
            patch.object(
                content_summary.httpx,
                "AsyncClient",
                side_effect=httpx.ConnectError("boom"),
            ),
        ):
            self.assertIsNone(
                await content_summary.chat_complete(
                    [{"role": "user", "content": "hi"}],
                    log_tag="test",
                )
            )

    def test_format_ai_summary_line(self):
        self.assertEqual(content_summary.format_ai_summary_line("你好"), "AI总结：你好")
        self.assertEqual(content_summary.format_ai_summary_line("  "), "")
        self.assertEqual(content_summary.format_ai_summary_line(None), "")
        line = content_summary.format_ai_summary_line("甲" * 500)
        self.assertTrue(line.startswith("AI总结："))
        self.assertTrue(line.endswith("…"))
        self.assertLessEqual(len(line), len("AI总结：") + content_summary.SUMMARY_LINE_MAX + 1)
        self.assertNotIn("甲" * (content_summary.SUMMARY_LINE_MAX + 1), line)


class ZhihuAiSummaryIntegrationTests(unittest.TestCase):
    def test_only_articles_and_answers_with_actual_body_are_eligible(self):
        long_body = "正文" * 400
        for kind, data in (
            ("question", {"detail": long_body}),
            ("article", {"excerpt": long_body}),
            ("answer", {"excerpt": long_body}),
        ):
            with self.subTest(kind=kind, fields=list(data)):
                self.assertEqual(zhihu_parser._from_json(kind, data)["article_body"], "")
        for kind in ("article", "answer"):
            self.assertEqual(zhihu_parser._from_json(kind, {"content": long_body})["article_body"], long_body)

    def test_format_content_appends_ai_summary(self):
        share = Share("https://www.zhihu.com/question/1/answer/2", "answer", "2")
        data = {
            "title": "为什么？",
            "author": "答主",
            "body": "因为这样。" * 30,
            "time": "",
            "source": "api",
            "ai_summary": "作者解释了原因。",
        }
        text = zhihu_parser.format_content(share, data)
        self.assertIn("AI总结：作者解释了原因。", text)
        self.assertIn("因为这样。", text)
        # 无总结时不出现标签
        data2 = {**data, "ai_summary": None}
        self.assertNotIn("AI总结：", zhihu_parser.format_content(share, data2))


class SocialArticleSourceTests(unittest.TestCase):
    def test_xiaohongshu_video_and_page_description_are_not_article_body(self):
        long_body = "正文" * 400
        self.assertEqual(xhs_parser._parse_note({"type": "video", "desc": long_body})["article_body"], "")
        self.assertEqual(xhs_parser._parse_note({"type": "normal", "desc": long_body})["article_body"], long_body)
        meta = f'<meta property="og:description" content="{long_body}">'
        self.assertEqual(xhs_parser._parse_meta_fallback(meta)["article_body"], "")

    def test_weibo_long_post_uses_expanded_body_and_skips_truncated_copy(self):
        long_body = "正文" * 400
        preview = {"isLongText": True, "text_raw": long_body}
        self.assertEqual(weibo_parser._from_json(preview)["article_body"], "")
        expanded = {"isLongText": True, "text_raw": "短预览", "longTextContent": long_body}
        self.assertEqual(weibo_parser._from_json(expanded)["article_body"], long_body)


class GithubSummaryRefactorTests(unittest.IsolatedAsyncioTestCase):
    async def test_no_evidence_still_skips(self):
        from src.plugins.github_parser import summary as github_summary

        with patch.object(github_summary, "_get_summary_model") as model:
            self.assertIsNone(await github_summary._summarize_repo("a", "b", None, None))
            self.assertIsNone(
                await github_summary._summarize_repo(
                    "a", "b", "仓库 a/b 不存在，或为私有仓库", None
                )
            )
            model.assert_not_called()


if __name__ == "__main__":
    unittest.main()
