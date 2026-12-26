"""逐插件审查补充的边界回归；全部使用假接口和临时目录。"""
import asyncio
from collections import deque
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx
import nonebot
from nonebot.adapters.onebot.v11 import Message, MessageSegment, PrivateMessageEvent
from nonebot.exception import FinishedException

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init(_env_file=None, driver="~fastapi+~httpx", command_start={"/"})

from src.plugins.ai_chat import llm, tts, config as chat_config, handlers as chat
from src.plugins.chat_summary import handlers as summary, context as summary_context
from src.plugins.image_store import storage, config as image_config, handlers as images


def event():
    return PrivateMessageEvent.model_validate(dict(time=0, self_id=11, post_type="message",
        message_type="private", sub_type="friend", message_id=1, user_id=101,
        message="测试", original_message="测试", raw_message="测试", font=0, sender={}))


def matcher():
    return SimpleNamespace(send=AsyncMock(), finish=AsyncMock(side_effect=FinishedException))


class ModelPayloadTests(unittest.IsolatedAsyncioTestCase):
    async def test_rejected_model_entry_does_not_log_its_api_key(self):
        with patch.object(chat_config._MODELS_FILE.__class__, "exists", return_value=True), \
                patch.object(chat_config, "load_json", return_value=[{"api_key": "audit-secret", "command": "fake"}]), \
                patch.object(chat_config.logger, "warning") as warning:
            self.assertEqual(chat_config.load_models(), [])
        self.assertNotIn("audit-secret", str(warning.call_args_list))

    async def test_non_text_model_content_returns_a_readable_failure(self):
        model = {"label": "离线模型", "api_key": "offline", "base_url": "https://offline.test", "model": "fake"}
        original = httpx.AsyncClient
        for content in (123, {}, [], None):
            with self.subTest(content=content), patch.object(llm.httpx, "AsyncClient", side_effect=lambda **kwargs:
                    original(transport=httpx.MockTransport(lambda req: httpx.Response(200,
                        json={"choices": [{"message": {"content": content}}]}, request=req)), **kwargs)):
                answer = await llm.call_model(model, [])
                self.assertIn("解析", answer.content)


class VoiceCleanupTests(unittest.IsolatedAsyncioTestCase):
    async def _partial_voice(self, error):
        with tempfile.TemporaryDirectory() as folder:
            async def save(path):
                Path(path).write_bytes(b"partial audio")
                raise error
            with patch.object(tts, "_VOICE_DIR", Path(folder)), patch("edge_tts.Communicate",
                    return_value=SimpleNamespace(save=save)):
                with self.assertRaises(type(error)):
                    await tts._text_to_speech_edge("测试语音")
            self.assertEqual(list(Path(folder).iterdir()), [])

    async def test_edge_error_removes_partial_audio(self):
        await self._partial_voice(RuntimeError("offline"))

    async def test_edge_cancellation_removes_partial_audio(self):
        await self._partial_voice(asyncio.CancelledError())

    async def _voice_send(self, error):
        with tempfile.TemporaryDirectory() as folder, ExitStack() as stack:
            path = Path(folder) / "voice.mp3"
            path.write_bytes(b"audio")
            current = matcher()
            # 第一次是文字回复；第二次才是语音上传。失败提示允许继续发送。
            current.send.side_effect = [None, error, None]
            cleanup = AsyncMock()
            for target, name, replacement in (
                (chat.message_parser, "collect_chat_text", AsyncMock(return_value="你好")),
                (chat, "_get_default_model", Mock(return_value={})),
                (chat, "_send_thinking", AsyncMock()),
                (chat, "_generate_reply", AsyncMock(return_value=("回答", None, None))),
                (chat.tts, "text_to_speech", AsyncMock(return_value=path)),
                (chat.tts, "cleanup_voice", cleanup),
            ):
                stack.enter_context(patch.object(target, name, replacement))
            with self.assertRaises(asyncio.CancelledError if isinstance(error, asyncio.CancelledError) else FinishedException):
                await chat.handle_voice(SimpleNamespace(), event(), current, Message("你好"))
            await asyncio.sleep(0)
            cleanup.assert_awaited_once_with(path)

    async def test_voice_file_uri_failure_retries_with_audio_bytes(self):
        with tempfile.TemporaryDirectory() as folder, ExitStack() as stack:
            path = Path(folder) / "voice.mp3"
            path.write_bytes(b"audio-bytes")
            current = matcher()
            sent = []

            async def send(message, **kwargs):
                sent.append(message)
                if len(sent) == 2:
                    raise RuntimeError("file uri rejected")

            current.send = AsyncMock(side_effect=send)
            for target, name, replacement in (
                (chat.message_parser, "collect_chat_text", AsyncMock(return_value="你好")),
                (chat, "_get_default_model", Mock(return_value={})),
                (chat, "_send_thinking", AsyncMock()),
                (chat, "_generate_reply", AsyncMock(return_value=("回答", None, None))),
                (chat.tts, "text_to_speech", AsyncMock(return_value=path)),
                (chat.tts, "cleanup_voice", AsyncMock()),
            ):
                stack.enter_context(patch.object(target, name, replacement))
            with self.assertRaises(FinishedException):
                await chat.handle_voice(SimpleNamespace(), event(), current, Message("你好"))
        self.assertEqual(len(sent), 3)
        self.assertTrue(str(sent[2].data.get("file", "")).startswith("base64://"))

    async def test_voice_send_failure_schedules_cleanup(self):
        await self._voice_send(RuntimeError("offline"))

    async def test_voice_send_cancellation_schedules_cleanup(self):
        await self._voice_send(asyncio.CancelledError())


class SummarySelectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_character_budget_keeps_the_latest_topic_in_chronological_order(self):
        queue = deque([("甲", "旧话题" * 8), ("乙", "旧话题" * 8), ("丙", "最新话题A"), ("丁", "最新话题B")])
        model = AsyncMock(return_value="总结")
        with patch.object(summary_context, "_buffer", {202: queue}), patch.object(summary.config, "MAX_CHARS", 25), \
                patch.object(summary, "_call_llm", model):
            self.assertEqual(await summary._get_summary(202), "总结")
        text = model.call_args.args[0]
        self.assertIn("最新话题A", text)
        self.assertIn("最新话题B", text)
        self.assertNotIn("旧话题", text)
        self.assertLess(text.index("最新话题A"), text.index("最新话题B"))
        self.assertLessEqual(len(text), 25)


class ImagePersistenceTests(unittest.IsolatedAsyncioTestCase):
    def png_bytes(self):
        # 通过真实图片校验后，再分别验证取消、写盘失败时的回滚。
        from io import BytesIO
        from PIL import Image

        buffer = BytesIO()
        Image.new("RGB", (2, 2)).save(buffer, format="PNG")
        return buffer.getvalue()

    async def test_failed_save_does_not_add_a_memory_record_or_leave_a_file(self):
        with tempfile.TemporaryDirectory() as folder, ExitStack() as stack:
            initial = {"records": []}
            stack.enter_context(patch.object(storage, "_index", initial))
            stack.enter_context(patch.object(image_config, "IMAGES_DIR", Path(folder)))
            stack.enter_context(patch.object(storage, "_get_image_bytes", AsyncMock(return_value=self.png_bytes())))
            stack.enter_context(patch.object(images.ocr, "_ocr_image", AsyncMock(return_value=("", "none"))))
            stack.enter_context(patch.object(storage, "atomic_write_json", side_effect=OSError("disk full")))
            current_event = event()
            current_event.message = Message(MessageSegment.image("base64://ZmFrZQ=="))
            current = matcher()
            try:
                await images.handle_save(SimpleNamespace(), current_event, current, Message("猫"))
            except (OSError, FinishedException):
                pass
            self.assertEqual(storage._index, {"records": []})
            self.assertEqual([path for path in Path(folder).rglob("*") if path.is_file()], [])

    async def test_cancelled_ocr_removes_the_unindexed_image(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(storage, "_index", {"records": []}), \
                patch.object(image_config, "IMAGES_DIR", Path(folder)), \
                patch.object(storage, "_get_image_bytes", AsyncMock(return_value=self.png_bytes())), \
                patch.object(images.ocr, "_ocr_image", AsyncMock(side_effect=asyncio.CancelledError())):
            current_event = event()
            current_event.message = Message(MessageSegment.image("base64://ZmFrZQ=="))
            with self.assertRaises(asyncio.CancelledError):
                await images.handle_save(SimpleNamespace(), current_event, matcher(), Message("猫"))
            self.assertEqual([path for path in Path(folder).rglob("*") if path.is_file()], [])

    async def test_failed_delete_keeps_the_original_record_and_image(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "cat.png"
            path.write_bytes(b"image")
            record = {"id": "cat", "scope": "private:101", "filename": "cat.png"}
            with patch.object(storage, "_index", {"records": [record]}), \
                    patch.object(image_config, "IMAGES_DIR", Path(folder)), \
                    patch.object(storage, "atomic_write_json", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    await images.handle_del(event(), matcher(), Message("cat"))
                self.assertIs(storage._find_by_id("cat", "private:101"), record)
                self.assertEqual(path.read_bytes(), b"image")
