"""合成图片、语音和消息，验证独立媒体命令，不启动绘图或语音服务。"""

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, GroupMessageEvent, Message, MessageSegment, PrivateMessageEvent
from nonebot.exception import FinishedException


def setUpModule():
    global handlers
    folder = unittest.enterModuleContext(tempfile.TemporaryDirectory())
    path = Path(folder) / "ai_chat.db"
    unittest.enterModuleContext(patch.dict("os.environ", {"AI_CHAT_DB": str(path)}))
    try:
        nonebot.get_driver()
    except ValueError:
        nonebot.init(_env_file=None)
        nonebot.get_driver().register_adapter(Adapter)
    from src.bot_core import sqlite_store
    unittest.enterModuleContext(patch.object(sqlite_store, "DEFAULT_DB", path))
    unittest.addModuleCleanup(sqlite_store.close_all)
    exists = Path.exists
    with (
        patch("src.command_registry._load_commands", return_value={}),
        patch.object(Path, "exists", lambda p: p.name != "models.json" and exists(p)),
    ):
        from src.plugins.ai_chat import handlers


class MediaCommandTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot = object()
        self.group = GroupMessageEvent.model_construct(user_id=201, group_id=100, message_id=11)
        self.private = PrivateMessageEvent.model_construct(user_id=201, message_id=12)
        self.matcher = SimpleNamespace(send=AsyncMock(), finish=AsyncMock(side_effect=FinishedException))
        self.start = self.enterContext(patch.object(handlers, "_start_thinking_hint"))
        self.stop = self.enterContext(patch.object(handlers, "_stop_thinking_hint"))
        self.source = self.enterContext(patch.object(handlers.message_parser, "collect_source_images", return_value=[]))
        self.draw = self.enterContext(patch.object(handlers.cc_imagine, "generate", return_value=(b"png", "image/png")))
        self.remember = self.enterContext(patch.object(handlers, "_remember_imagine_prompt"))

    async def test_reference_without_description_is_used_and_remembered_after_sending(self):
        self.source.return_value = [(b"source", "image/jpeg")]

        def send(*args, **kwargs):
            self.remember.assert_not_called()

        self.matcher.send.side_effect = send
        with self.assertRaises(FinishedException):
            await handlers.handle_imagine(self.bot, self.group, self.matcher, Message())
        prompt = self.draw.await_args.args[0]
        self.assertIn("保持参考图", prompt)
        self.draw.assert_awaited_once_with(prompt, prompt, images=self.source.return_value)
        self.matcher.send.assert_awaited_once_with(MessageSegment.image(b"png"), reply_message=True)
        self.remember.assert_called_once_with(self.group, prompt)
        self.stop.assert_called_once_with(self.start.return_value)

    async def test_unreadable_reference_cannot_generate_from_text_alone(self):
        self.group.message = Message(MessageSegment.image("expired-image"))
        with self.assertRaises(FinishedException):
            await handlers.handle_imagine(self.bot, self.group, self.matcher, Message("把背景换成蓝色"))
        self.assertIn("参考图", str(self.matcher.finish.await_args.args[0]))
        self.draw.assert_not_awaited()
        self.start.assert_not_called()
        self.remember.assert_not_called()

    async def test_help_never_triggers_generation_or_voice(self):
        for method in (handlers.handle_imagine, handlers.handle_voice):
            with self.subTest(method=method.__name__), patch.object(
                handlers.message_parser, "collect_chat", side_effect=AssertionError("chat invoked"),
            ), self.assertRaises(FinishedException):
                await method(self.bot, self.private, self.matcher, Message("帮助"))
        self.draw.assert_not_awaited()
        self.source.assert_not_awaited()
        self.start.assert_not_called()

    async def test_missing_description_and_source_only_returns_usage(self):
        with self.assertRaises(FinishedException):
            await handlers.handle_imagine(self.bot, self.private, self.matcher, Message("  "))
        sent = self.matcher.finish.await_args
        self.assertIn("/imagine", str(sent.args[0]))
        self.assertFalse(sent.kwargs["reply_message"])
        self.draw.assert_not_awaited()
        self.start.assert_not_called()
        self.remember.assert_not_called()

    async def test_generation_errors_keep_private_details_out_of_the_reply(self):
        cases = [
            (handlers.llm.ImagineError("无法生成图片", "private-detail"), "无法生成图片"),
            (RuntimeError("private-detail"), "生图失败"),
        ]
        for error, public in cases:
            with self.subTest(error=type(error)), patch("src.bot_core.debug_trace.failure") as failure:
                self.stop.reset_mock()
                self.draw.side_effect = error
                with self.assertRaises(FinishedException):
                    await handlers.handle_imagine(self.bot, self.private, self.matcher, Message("橙猫"))
                sent = self.matcher.finish.await_args
                self.assertIn(public, str(sent.args[0]))
                self.assertNotIn("private-detail", str(sent.args[0]))
                self.assertFalse(sent.kwargs["reply_message"])
                failure.assert_called_once()
                self.stop.assert_called_once_with(self.start.return_value)
        self.matcher.send.assert_not_awaited()
        self.remember.assert_not_called()

    async def test_failed_upload_does_not_remember_the_requested_scene(self):
        self.matcher.send.side_effect = OSError("发送失败")
        with self.assertRaises(OSError):
            await handlers.handle_imagine(self.bot, self.private, self.matcher, Message("  橙猫 "))
        self.draw.assert_awaited_once_with("橙猫", "橙猫", images=None)
        self.matcher.send.assert_awaited_once_with(MessageSegment.image(b"png"), reply_message=False)
        self.stop.assert_called_once_with(self.start.return_value)
        self.remember.assert_not_called()

    async def test_cancelled_drawing_stops_hint_without_sending_failure(self):
        self.draw.side_effect = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await handlers.handle_imagine(self.bot, self.group, self.matcher, Message("橙猫"))
        self.stop.assert_called_once_with(self.start.return_value)
        self.matcher.finish.assert_not_awaited()
        self.matcher.send.assert_not_awaited()
        self.remember.assert_not_called()

    async def test_voice_sends_text_before_synthesis_then_audio_and_schedules_cleanup(self):
        args = Message("请描述图片")
        collected = handlers.message_parser.CollectedChat("请描述图片", images=[(b"ref", "image/jpeg")])
        model = {"command": "demo"}
        reply = handlers.ChatResult(reply="@甲（QQ：12345） 你好", face_id="76")
        folder = self.enterContext(tempfile.TemporaryDirectory())
        path = Path(folder) / "voice.mp3"
        path.write_bytes(b"audio")

        async def synthesize(text):
            self.matcher.send.assert_awaited_once()
            self.assertEqual(text, "甲 你好")
            return path

        with (
            patch.object(handlers.message_parser, "collect_chat", return_value=collected) as collect,
            patch.object(handlers, "_get_default_model", return_value=model),
            patch.object(handlers, "_generate_reply", return_value=reply) as generate,
            patch.object(handlers, "_outbound_name_map", return_value={}),
            patch.object(handlers, "_react_to_group_message") as react,
            patch.object(handlers, "_send_reply_sticker") as sticker,
            patch.object(handlers.tts, "text_to_speech", side_effect=synthesize) as speech,
            patch.object(handlers.tts, "cleanup_voice", new_callable=AsyncMock) as cleanup,
        ):
            with self.assertRaises(FinishedException):
                await handlers.handle_voice(self.bot, self.group, self.matcher, args)
            await asyncio.sleep(0)  # 给后台清理协程一次执行机会。
        collect.assert_awaited_once_with(self.bot, self.group, own_text=args, matcher=self.matcher, attach_images=True)
        generate.assert_awaited_once_with(self.group, model, collected.text, images=collected.images)
        text, audio = self.matcher.send.await_args_list
        self.assertEqual(text.args[0][0].type, "at")
        self.assertEqual(text.args[0].extract_plain_text().strip(), "你好")
        self.assertEqual(audio.args[0], MessageSegment.record(file=path.resolve().as_uri()))
        self.assertTrue(text.kwargs["reply_message"] and audio.kwargs["reply_message"])
        self.stop.assert_called_once_with(self.start.return_value)
        react.assert_awaited_once_with(self.bot, self.group, reply.face_id)
        sticker.assert_awaited_once_with(self.bot, self.group, reply, collected.text)
        speech.assert_awaited_once_with("甲 你好")
        cleanup.assert_awaited_once_with(path)

    async def test_ttsmode_only_switches_valid_modes_and_explains_restart_behavior(self):
        cases = [
            ("", None, "当前语音引擎：gptsovits"),
            ("edge extra", None, "用法"),
            ("  EDGE ", "edge", "重启后继续使用"),
            ("GptSovits", "gptsovits", "重启后会恢复默认引擎 edge"),
        ]
        with (
            patch.object(handlers.config, "TTS_MODE", "edge"),
            patch.object(handlers.tts, "get_tts_mode", return_value="gptsovits"),
            patch.object(handlers.tts, "set_tts_mode") as switch,
        ):
            for raw, mode, expected in cases:
                with self.subTest(raw=raw):
                    switch.reset_mock()
                    with self.assertRaises(FinishedException):
                        await handlers.handle_ttsmode(self.matcher, Message(raw))
                    self.assertIn(expected, str(self.matcher.finish.await_args.args[0]))
                    if mode is None:
                        switch.assert_not_called()
                    else:
                        switch.assert_called_once_with(mode)
