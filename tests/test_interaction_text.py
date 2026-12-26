"""可爱文案的原文保留与撤回结果分支检查，不加载生产配置或连接 QQ。"""

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from src.bot_core import interaction_text



class InteractionTextTests(unittest.TestCase):
    def setUp(self):
        self.previous = interaction_text._last_phrase.copy()
        interaction_text._last_phrase.clear()

    def tearDown(self):
        interaction_text._last_phrase.clear()
        interaction_text._last_phrase.update(self.previous)

    def test_every_variant_preserves_commands_numbers_paths_and_braces(self):
        original = (
            "失败原因：HTTP 403；成功 2 张，失败 1 张。\n"
            "/提醒 明天9点 开会\n/忘记 42\n"
            "文件保存在：D:\\图片\\{名字}.zip\n"
            "原定时间：2026-10-07 20:30；[CQ:at,qq=123]"
        )
        for tone, phrases in interaction_text._PHRASES.items():
            for phrase in phrases:
                filled = interaction_text.fill_self_name(phrase)
                with self.subTest(tone=tone, phrase=phrase), patch.object(
                    interaction_text.random, "choice", return_value=phrase,
                ):
                    result = interaction_text.cute_reply(original, tone)
                    self.assertEqual(result.partition("\n" + filled)[0], original)
                    self.assertTrue(result.startswith(original + "\n"))
                    self.assertNotIn("\n", filled)
                    self.assertNotIn("{name}", result)

    def test_same_tone_does_not_repeat_the_previous_phrase(self):
        with patch.object(interaction_text.random, "choice", side_effect=lambda pool: pool[0]):
            first = interaction_text.cute_reply("原文", "waiting")
            second = interaction_text.cute_reply("原文", "waiting")
        self.assertNotEqual(first, second)
        self.assertEqual(len(interaction_text._last_phrase), 1)

    def test_literal_message_keeps_cq_as_text(self):
        message = interaction_text.literal_message("注意 [CQ:at,qq=all] [CQ:image,file=https://example.invalid/a.png]")
        self.assertEqual(len(message), 1)
        self.assertEqual(message[0].type, "text")
        self.assertIn("[CQ:at,qq=all]", message[0].data["text"])
        self.assertIn("[CQ:image,", message[0].data["text"])

    def test_empty_text_does_not_create_a_message(self):
        for text in ("", " ", "\n\t"):
            self.assertEqual(interaction_text.cute_reply(text), text)
        self.assertEqual(interaction_text._last_phrase, {})

    def test_random_phrase_uses_current_self_name(self):
        with patch.object(interaction_text, "fill_self_name", side_effect=lambda text, **_k: text.replace("{name}", "纸鸢")), \
             patch.object(interaction_text.random, "choice", return_value="{name}把情况写在这里啦～ (๑•ᴗ•๑)"):
            result = interaction_text.cute_reply("原文", "info")
        self.assertEqual(result, "原文\n纸鸢把情况写在这里啦～ (๑•ᴗ•๑)")
        self.assertNotIn("千花", result)


class _Finished(Exception):
    pass


class RecallOutcomeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        import nonebot
        from nonebot.adapters.onebot.v11 import Adapter

        try:
            nonebot.get_driver()
        except ValueError:
            nonebot.init(_env_file=None)
            nonebot.get_driver().register_adapter(Adapter)
        from src.plugins import shut_up

        self.plugin = shut_up
        self.config = {
            "whitelist": [123], "replies": ["撤回成功"],
            "retry_replies": ["撤回失败"], "defiant_replies": ["没有撤回权限"],
        }
        self.reader = self.enterContext(patch.object(shut_up, "_load_config", return_value=self.config))
        self.enterContext(patch.object(shut_up, "fill_self_name", side_effect=lambda text, **kw: text))
        self.event = SimpleNamespace(user_id=123, reply=SimpleNamespace(message_id=7))
        self.bot = SimpleNamespace(delete_msg=AsyncMock())
        self.matcher = SimpleNamespace(finish=AsyncMock(side_effect=_Finished))

    async def invoke(self):
        with self.assertRaises(_Finished):
            await self.plugin.handle_shut_up(self.event, self.bot, self.matcher)
        self.reader.assert_called_once_with()

    async def test_success_uses_only_the_success_pool(self):
        await self.invoke()
        self.bot.delete_msg.assert_awaited_once_with(message_id="7")
        self.matcher.finish.assert_awaited_once_with("撤回成功")

    async def test_failed_recall_never_claims_success(self):
        self.bot.delete_msg.side_effect = OSError("synthetic failure")
        await self.invoke()
        self.bot.delete_msg.assert_awaited_once_with(message_id="7")
        self.matcher.finish.assert_awaited_once_with("撤回失败")

    async def test_unlisted_user_never_calls_recall(self):
        self.event.user_id = 456
        await self.invoke()
        self.bot.delete_msg.assert_not_awaited()
        self.matcher.finish.assert_awaited_once_with("没有撤回权限")

    async def test_malformed_whitelist_is_not_authorization(self):
        self.config["whitelist"] = "123"
        self.config["defiant_replies"] = [" ", " 拒绝 "]
        await self.invoke()
        self.bot.delete_msg.assert_not_awaited()
        self.matcher.finish.assert_awaited_once_with("拒绝")
