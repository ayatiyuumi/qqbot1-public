"""离线检查 GitHub 和 Gitee 的仓库摘要、截图和最终 QQ 回复。"""
import sys
import unittest
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import nonebot
from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message, MessageSegment, PrivateMessageEvent
from nonebot.exception import FinishedException
from PIL import Image

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init(_env_file=None)

from src.bot_core import content_summary
from src.plugins.github_parser import handlers as github
from src.plugins.gitee_parser import handlers as gitee


PLATFORMS = (("github", github, github.handle_github), ("gitee", gitee, gitee.handle_gitee))
PNG = b"test screenshot"


class RepositorySourceTests(unittest.IsolatedAsyncioTestCase):
    async def test_summary_uses_site_settings_and_requires_evidence(self):
        for platform, module, _ in PLATFORMS:
            with (
                self.subTest(platform=platform),
                patch.object(content_summary, "chat_complete", new=AsyncMock(return_value="用途")) as complete,
                patch.multiple(module.config, ENABLE_AI_SUMMARY=True, SUMMARY_MODEL_COMMAND="test-model",
                               SUMMARY_SYSTEM_PROMPT="测试提示"),
            ):
                summarize = module.summary._summarize_repo
                self.assertIsNone(await summarize("org", "repo", None, None))
                with patch.object(module.config, "ENABLE_AI_SUMMARY", False):
                    self.assertIsNone(await summarize("org", "repo", "介绍", "说明"))
                complete.assert_not_awaited()

                self.assertEqual(await summarize("org", "repo", "介绍", "说明"), "用途")
                complete.assert_awaited_once()
                messages = complete.await_args.args[0]
                self.assertEqual(messages[0], {"role": "system", "content": "测试提示"})
                self.assertIn(f"{platform} 仓库：org/repo", messages[1]["content"].lower())
                self.assertIn("介绍", messages[1]["content"])
                self.assertIn("说明", messages[1]["content"])
                self.assertEqual(complete.await_args.kwargs["model_command"], "test-model")
                self.assertEqual(complete.await_args.kwargs["log_tag"], platform)

    async def test_screenshot_scales_and_closes_browser_even_on_navigation_error(self):
        original = BytesIO()
        Image.new("RGB", (20, 40)).save(original, format="PNG")
        for platform, module, _ in PLATFORMS:
            url = f"https://{platform}.com/org/repo"
            browser = AsyncMock()
            page = browser.new_page.return_value
            page.screenshot.return_value = original.getvalue()
            launch = AsyncMock(return_value=browser)
            playwright = MagicMock()
            playwright.return_value.__aenter__.return_value.chromium.launch = launch
            api = SimpleNamespace(async_playwright=playwright)
            with (
                self.subTest(platform=platform),
                patch.dict(sys.modules, {"playwright.async_api": api}),
                patch.multiple(module.config, BROWSER_CHANNEL="test-browser", SCREENSHOT_MAX_HEIGHT=10,
                               NAV_TIMEOUT_MS=321, WAIT_MS=12),
            ):
                png = await module.screenshot._take_screenshot(url)
                with Image.open(BytesIO(png)) as image:
                    self.assertEqual(image.size, (5, 10))
                launch.assert_awaited_once_with(channel="test-browser", headless=True)
                page.goto.assert_awaited_once_with(url, wait_until="load", timeout=321)
                page.wait_for_timeout.assert_awaited_once_with(12)
                page.screenshot.assert_awaited_once_with(full_page=True, type="png")
                browser.close.assert_awaited_once()

                browser.close.reset_mock()
                page.goto.side_effect = TimeoutError("模拟导航超时")
                self.assertIsNone(await module.screenshot._take_screenshot(url))
                browser.close.assert_awaited_once()
                self.assertEqual(page.screenshot.await_count, 1)


class RepositoryPreviewTests(unittest.IsolatedAsyncioTestCase):
    async def preview(self, platform, module, handle, repo, *, info=None, summary=None, png=None, group=True):
        url = f"https://{platform}.com/example/{repo}"
        fields = dict(time=0, self_id=11, post_type="message", message_id=42, user_id=123,
                      message=url, original_message=url, raw_message=url, font=0, sender={})
        if group:
            event = GroupMessageEvent.model_validate(dict(fields, message_type="group", sub_type="normal", group_id=99))
        else:
            event = PrivateMessageEvent.model_validate(dict(fields, message_type="private", sub_type="friend"))
        messages = []

        async def send(message):
            messages.append(Message(message))

        async def finish(message=None):
            if message is not None:
                await send(message)
            raise FinishedException()

        with (
            patch.object(module.api, "_fetch_repo_info", new=AsyncMock(return_value=info)),
            patch.object(module.api, "_fetch_readme", new=AsyncMock(return_value="README")),
            patch.object(module.summary, "_summarize_repo", new=AsyncMock(return_value=summary)),
            patch.object(module.screenshot, "_take_screenshot", new=AsyncMock(return_value=png)),
            self.assertRaises(FinishedException),
        ):
            await handle(event, SimpleNamespace(send=send, finish=finish))
        self.assertIn("正在解析仓库", messages[0].extract_plain_text())
        return messages[1:]

    async def test_group_sends_text_before_separate_screenshot(self):
        for platform, module, handle in PLATFORMS:
            with self.subTest(platform=platform):
                text, image = await self.preview(platform, module, handle, "complete", info="仓库资料", summary="项目用途", png=PNG)
                self.assertEqual(text[0], MessageSegment.reply(42))
                self.assertFalse(text["image"])
                self.assertIn("仓库资料", text.extract_plain_text())
                self.assertIn("项目用途", text.extract_plain_text())
                self.assertEqual(image, Message(MessageSegment.image(PNG)))

    async def test_group_sends_screenshot_alone(self):
        for platform, module, handle in PLATFORMS:
            with self.subTest(platform=platform):
                (result,) = await self.preview(platform, module, handle, "image-only", png=PNG)
                self.assertEqual(result, Message([MessageSegment.reply(42), MessageSegment.image(PNG)]))

    async def test_private_text_survives_missing_screenshot(self):
        for platform, module, handle in PLATFORMS:
            with self.subTest(platform=platform):
                (result,) = await self.preview(platform, module, handle, "summary-only", summary="项目用途", group=False)
                self.assertTrue(all(segment.type == "text" for segment in result))
                self.assertIn("项目用途", result.extract_plain_text())
                self.assertIn("截图失败", result.extract_plain_text())

    async def test_all_sources_empty_send_failure_notice(self):
        for platform, module, handle in PLATFORMS:
            with self.subTest(platform=platform):
                (result,) = await self.preview(platform, module, handle, "empty")
                self.assertTrue(all(segment.type == "text" for segment in result))
                self.assertIn("解析失败", result.extract_plain_text())
                self.assertIn("重试", result.extract_plain_text())
                self.assertNotIn("pip install", result.extract_plain_text())
