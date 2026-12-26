"""命令聊天把原图交给对应模型，不再先用 DeepSeek 识图。全部使用合成数据。"""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, Message, MessageSegment
from nonebot.exception import FinishedException
from nonebot.matcher import matchers
from nonebot.rule import TrieRule


try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src import admin_console  # noqa: E402
from tests.model_fixtures import model_fixtures

with model_fixtures():
    from src.plugins.ai_chat import config, group_context, handlers, message_parser  # noqa: E402
from tests.test_ai_chat_mentions import group_event, member_bot  # noqa: E402


class CommandImageAttachTests(unittest.IsolatedAsyncioTestCase):
    async def test_gemini_sends_only_this_command_and_excludes_reply_from_context(self):
        model = next(item for item in config._MODELS if item["command"] == "gemini")
        handler = next(
            dep.call for matcher in matchers[5] for dep in matcher.handlers
            if dep.call.__name__ == "_handler" and dep.call.__defaults__[-1] is model
        )
        args = Message("看这张图 ") + MessageSegment.at(123) + MessageSegment.image("https://example.invalid/current.jpg")
        event = group_event(Message("/gemini ") + args)
        event.reply = SimpleNamespace(message=Message("被引用的旧消息"))
        bot = member_bot()
        bot.self_id = event.self_id
        prepared = (b"current-image", "image/jpeg")
        history = {event.get_session_id(): {config.HISTORY_KEY: [{"role": "user", "content": "以前的问题"}]}}

        async def send(message, **kwargs):
            group_context.note_own_send(bot, "send_group_msg", {
                "message": Message(message), "group_id": event.group_id,
            }, {"message_id": 42})

        matcher = SimpleNamespace(send=AsyncMock(side_effect=send), finish=AsyncMock(side_effect=FinishedException))
        with patch.object(group_context, "_group_buffer", {}) as buffer, \
                patch.object(config, "_history", history), \
                patch.object(config, "save_history") as save, \
                patch.object(message_parser.vision, "prepare_image", AsyncMock(return_value=prepared)) as image, \
                patch.object(handlers.llm, "call_model", AsyncMock(return_value="独立回复")) as call, \
                patch.object(handlers.health, "record"):
            with self.assertRaises(FinishedException):
                await handler(bot, event, matcher, args)
            self.assertEqual(buffer, {})
        image.assert_awaited_once_with(bot, args[-1])
        call.assert_awaited_once()
        called_model, messages = call.await_args.args
        self.assertIs(called_model, model)
        self.assertEqual(messages, [{"role": "user", "content": [
            {"type": "text", "text": "看这张图 @QQ：123"},
            {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,Y3VycmVudC1pbWFnZQ=="}},
        ]}])
        self.assertFalse(call.await_args.kwargs.get("fallbacks"))
        matcher.send.assert_awaited_once()
        save.assert_not_called()

    async def test_collect_chat_attaches_images_without_deepseek_vision(self):
        event = group_event(
            Message("图里是什么") + MessageSegment.image("https://example.invalid/a.jpg")
        )
        bot = member_bot()
        prepared = (b"fake-bytes", "image/jpeg")
        with patch.object(
            message_parser.vision, "prepare_image", new_callable=AsyncMock, return_value=prepared
        ) as prepare, patch.object(
            message_parser.vision, "describe_image", new_callable=AsyncMock
        ) as describe:
            collected = await message_parser.collect_chat(
                bot, event, own_text=Message("图里是什么"), attach_images=True
            )
        describe.assert_not_awaited()
        prepare.assert_awaited()
        self.assertEqual(collected.images, [prepared])
        self.assertIn("附件1", collected.text)
        self.assertIn("图里是什么", collected.text)

    async def test_collect_chat_text_still_uses_vision_descriptions(self):
        event = group_event(
            Message("图里是什么") + MessageSegment.image("https://example.invalid/a.jpg")
        )
        bot = member_bot()
        with patch.object(
            message_parser.vision, "describe_image", new_callable=AsyncMock, return_value="一只猫"
        ) as describe, patch.object(
            message_parser.vision, "prepare_image", new_callable=AsyncMock
        ) as prepare:
            text = await message_parser.collect_chat_text(bot, event, own_text=Message("图里是什么"))
        prepare.assert_not_awaited()
        describe.assert_awaited()
        self.assertIn("一只猫", text)
        self.assertNotIn("附件1", text)

    async def test_generate_reply_sends_image_url_parts_and_keeps_text_history(self):
        event = group_event("图里的模型都排多少名")
        images = [(b"abc", "image/jpeg")]
        history = {}
        with patch.object(handlers.llm, "call_model", new_callable=AsyncMock, return_value="合成回复") as call, \
                patch.object(handlers.health, "record"), \
                patch.object(handlers, "_session_locks", {}), \
                patch.object(config, "_history", history), \
                patch.object(config, "save_history"):
            await handlers._generate_reply(
                event,
                {"command": "claude"},
                "看这张图",
                with_group_context=False,
                use_persona=False,
                images=images,
            )
            content = call.await_args.args[1][-1]["content"]
            hist = history[event.get_session_id()][config.HISTORY_KEY][0]["content"]
        self.assertIsInstance(content, list)
        self.assertEqual(content[0]["type"], "text")
        self.assertIn("看这张图", content[0]["text"])
        self.assertEqual(content[1]["type"], "image_url")
        self.assertTrue(content[1]["image_url"]["url"].startswith("data:image/jpeg;base64,"))
        self.assertIsInstance(hist, str)
        self.assertIn("看这张图", hist)
        self.assertNotIn("base64,", hist)


class DefaultChatImageAttachTests(unittest.IsolatedAsyncioTestCase):
    def test_default_model_is_grok(self):
        self.assertEqual(config.DEFAULT_MODEL, "grok")
        model = next((item for item in config._MODELS if item.get("command") == "grok"), None)
        self.assertIsNotNone(model)
        self.assertEqual(model["model"], "grok-4.7")

    async def test_natural_and_followup_handlers_attach_images(self):
        prepared = (b"synthetic-image", "image/jpeg")
        model = {"command": "synthetic"}
        for handle in (handlers.handle_chat, handlers.handle_followup_chat):
            event = group_event(Message("图里是什么") + MessageSegment.image("https://example.invalid/a.jpg"))
            matcher = SimpleNamespace(finish=AsyncMock(side_effect=FinishedException), send=AsyncMock())
            with (
                self.subTest(handler=handle.__name__),
                patch.object(config, "CHAT_COALESCE_SECONDS", 0),
                patch.object(config, "load_chat_model", return_value=None),
                patch.object(handlers, "_natural_chat_models", return_value=[model]),
                patch.object(handlers, "_bursts", {}),
                patch.object(handlers, "_loop_guard_allows", return_value=True),
                patch.object(handlers.followup, "note_addressed"),
                patch.object(handlers.followup, "is_speaking_to_bot", return_value=True),
                patch.object(handlers.group_context, "recent_chat_snapshot", return_value=""),
                patch.object(message_parser.vision, "prepare_image", return_value=prepared) as prepare,
                patch.object(message_parser.vision, "describe_image") as describe,
                patch.object(handlers, "_chat") as chat,
            ):
                await handle(member_bot(), event, matcher)
                prepare.assert_awaited_once()
                describe.assert_not_awaited()
                chat.assert_awaited_once()
                self.assertIn("图里是什么", chat.await_args.args[4])
                self.assertEqual(chat.await_args.kwargs["images"], [prepared])

    def test_cantus_slash_command_entry_remains(self):
        model = next((item for item in config._MODELS if item.get("command") == "cantus"), None)
        self.assertIsNotNone(model)
        self.assertEqual(model["model"], "qoder/Cantus")
        self.assertEqual(model["base_url"], "http://127.0.0.1:8787/v1")

    async def test_admin_switch_persists_and_routes_the_next_natural_chat(self):
        root = admin_console._root_matchers["聊天模型"]
        event = group_event("/聊天模型 切换 gemini")
        state = {}
        TrieRule.get_value(None, event, state)
        self.assertTrue(await root.rule(None, event, state))
        matcher = SimpleNamespace(finish=AsyncMock(side_effect=FinishedException), send=AsyncMock())

        with TemporaryDirectory() as tmp, patch.object(config, "_CHAT_MODEL_FILE", Path(tmp) / "selected.json"):
            with patch.object(admin_console, "has_admin_role", return_value=False):
                with self.assertRaises(FinishedException):
                    await admin_console.dispatch_admin_command("聊天模型", event, matcher, "切换 gemini")
                self.assertFalse(config._CHAT_MODEL_FILE.exists())
            with patch.object(admin_console, "has_admin_role", return_value=True):
                with self.assertRaises(FinishedException):
                    await admin_console.dispatch_admin_command("聊天模型", event, matcher, "切换 gemini")
            self.assertEqual(config.load_chat_model(), "gemini")

            with patch.object(config, "CHAT_COALESCE_SECONDS", 0), \
                    patch.object(handlers, "_bursts", {}), \
                    patch.object(handlers, "_loop_guard_allows", return_value=True), \
                    patch.object(handlers.followup, "note_addressed"), \
                    patch.object(handlers, "_chat", AsyncMock()) as chat:
                await handlers.handle_chat(member_bot(), group_event("继续聊天"), matcher)
            self.assertEqual(chat.await_args.args[3]["command"], "gemini")
            self.assertEqual(chat.await_args.kwargs["model_fallbacks"], [])

            with patch.object(admin_console, "has_admin_role", return_value=True):
                with self.assertRaises(FinishedException):
                    await admin_console.dispatch_admin_command("聊天模型", event, matcher, "切换 默认")
            self.assertIsNone(config.load_chat_model())
            self.assertEqual(handlers._natural_chat_models(config.load_chat_model())[0]["command"], "grok")


if __name__ == "__main__":
    unittest.main()
