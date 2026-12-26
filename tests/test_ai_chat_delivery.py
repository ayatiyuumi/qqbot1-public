"""用合成消息检查绘图确认、聊天发送顺序、回复引用和异步任务的收尾。"""

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, GroupMessageEvent, Message, PrivateMessageEvent
from nonebot.exception import FinishedException


def setUpModule():
    global chat_imagine, handlers
    # 插件在导入时加载历史，先将数据库和旧历史迁移都隔离到临时目录。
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
    from src.plugins.ai_chat import chat_imagine, handlers


def group_event(text, *, group=100, user=201):
    return GroupMessageEvent(
        time=0, self_id=999, post_type="message", sub_type="normal",
        user_id=user, message_type="group", group_id=group, message_id=50,
        message=Message(text), original_message=Message(text), raw_message=text,
        font=0, sender={"user_id": user}, to_me=True,
    )


class ImageConfirmationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot = object()
        self.event = group_event("来张图")
        self.matcher = SimpleNamespace(send=AsyncMock(), finish=AsyncMock(side_effect=FinishedException))
        self.delivery = handlers.ChatDelivery(self.matcher, self.event, None, group=True)
        # 只替换绘图模块所见的时钟，避免改变 asyncio 的计时。
        self.clock = Mock(return_value=100.0)
        self.enterContext(patch.multiple(
            chat_imagine, _IMAGINE_PENDING={}, _LAST_IMAGINE_PROMPTS={},
            time=SimpleNamespace(monotonic=self.clock),
        ))
        self.enterContext(patch.object(handlers, "_recent_imagine_topic", return_value=None))
        self.sticker = self.enterContext(patch.object(
            handlers.contextual_sticker, "maybe_send_contextual_sticker", return_value=True,
        ))

    async def prepare(self, text, images=None):
        return await handlers._prepare_chat_image(
            self.bot, self.event, self.delivery, text, images, use_persona=True,
        )

    async def ask_to_confirm(self):
        with self.assertRaises(FinishedException):
            await self.prepare("来张图")
        self.matcher.finish.assert_awaited_once()
        self.assertTrue(self.matcher.finish.await_args.kwargs["reply_message"])
        self.matcher.finish.reset_mock()
        pending = handlers._get_imagine_pending(self.event)
        self.assertEqual(pending["original"], "来张图")
        return pending.copy()

    async def test_missing_scene_and_unclear_answers_keep_original_question(self):
        pending = await self.ask_to_confirm()
        self.clock.return_value += 10
        for action in ("need_scene", "unclear"):
            with self.subTest(action=action), patch.object(
                handlers.imagine_intent, "parse_confirm_reply", return_value=(action, None)
            ), self.assertRaises(FinishedException):
                await self.prepare("还没说清楚")
            self.assertEqual(handlers._get_imagine_pending(self.event), pending)
        self.sticker.assert_not_awaited()

    async def test_confirmed_drawing_uses_original_scene_and_current_references(self):
        handlers._remember_imagine_prompt(self.event, "橙猫")
        await self.ask_to_confirm()
        handlers._remember_imagine_prompt(self.event, "花园")
        ref = (b"cat", "image/png")
        request = await self.prepare("生图", images=[(b"", "image/png"), ref])
        self.assertEqual(request.prompt, "橙猫")
        self.assertTrue(request.edited)
        self.assertEqual(request.images, [ref])
        self.assertIsNone(handlers._get_imagine_pending(self.event))
        self.sticker.assert_not_awaited()

    async def test_confirmed_sticker_uses_original_request_and_clears_pending(self):
        await self.ask_to_confirm()
        with self.assertRaises(FinishedException):
            await self.prepare("表情包")
        self.sticker.assert_awaited_once_with(self.bot, self.event, "来了", user_text="来张图")
        self.matcher.send.assert_awaited_once()
        self.assertIsNone(handlers._get_imagine_pending(self.event))

    async def test_unrelated_message_clears_pending_and_resumes_chat(self):
        await self.ask_to_confirm()
        request = await self.prepare("今天吃什么")
        self.assertIsNone(request.prompt)
        self.assertIsNone(handlers._get_imagine_pending(self.event))
        self.sticker.assert_not_awaited()

    async def test_pending_expires_only_in_its_own_session_and_keeps_last_scene(self):
        handlers._remember_imagine_prompt(self.event, "橙猫")
        pending = await self.ask_to_confirm()
        self.clock.return_value += chat_imagine._IMAGINE_PENDING_TTL - 1
        self.assertEqual(handlers._get_imagine_pending(self.event), pending)
        others = [group_event("来张图", group=101), group_event("来张图", user=202)]
        for other in others:
            self.assertIsNone(handlers._get_imagine_pending(other))
            self.assertIsNone(handlers._last_imagine_prompt(other))
            handlers._set_imagine_pending(other, original="再来一张", last_prompt=None)
        self.clock.return_value += 2
        self.assertIsNone(handlers._get_imagine_pending(self.event))
        self.assertEqual(handlers._last_imagine_prompt(self.event), "橙猫")
        for other in others:
            self.assertEqual(handlers._get_imagine_pending(other)["original"], "再来一张")


class ChatDeliveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.text = "画一只猫，再介绍一下"
        self.event = group_event(self.text)
        self.matcher = SimpleNamespace(send=AsyncMock(), finish=AsyncMock(side_effect=FinishedException))
        self.enterContext(patch.multiple(
            handlers, _get_imagine_pending=Mock(return_value=None),
            _recent_imagine_topic=Mock(return_value=None), _recent_imagine_context=Mock(return_value=[]),
            _outbound_name_map=Mock(return_value={}), _react_to_group_message=AsyncMock(),
        ))
        self.enterContext(patch.object(handlers.followup, "note_addressed"))
        self.resolve = self.enterContext(patch.object(
            handlers.imagine_intent, "resolve_image_request", return_value=("猫", False)
        ))
        self.want_text = self.enterContext(patch.object(handlers.imagine_intent, "needs_chat_reply", return_value=True))
        self.start = self.enterContext(patch.object(handlers, "_start_thinking_hint"))
        self.stop = self.enterContext(patch.object(handlers, "_stop_thinking_hint"))
        self.generate = self.enterContext(patch.object(handlers, "_generate_reply"))
        self.draw = self.enterContext(patch.object(handlers.cc_imagine, "generate", return_value=(b"cat", "image/png")))
        self.remember = self.enterContext(patch.object(handlers, "_remember_imagine_prompt"))
        self.record = self.enterContext(patch.object(handlers, "_record_imagine_turn"))
        self.sticker = self.enterContext(patch.object(handlers, "_send_reply_sticker"))

    async def chat(self, **kwargs):
        # 互相等待的模拟任务如果被改为串行，测试应尽快报错。
        async with asyncio.timeout(2):
            await handlers._chat(object(), self.event, self.matcher, {}, self.text, "", use_persona=False, **kwargs)

    async def test_parallel_drawing_and_long_reply_quote_only_the_last_merged_message_once(self):
        drawing = asyncio.Event()
        text_sent = asyncio.Event()
        reply = ("猫" * 1500 + "\n") * 3

        async def draw(*args, **kwargs):
            drawing.set()
            await text_sent.wait()
            return b"cat", "image/png"

        async def generate(*args, **kwargs):
            await drawing.wait()
            return handlers.ChatResult(reply=reply)

        def send(message, **kwargs):
            self.stop.assert_not_called()
            if Message(message).extract_plain_text():
                text_sent.set()

        self.draw.side_effect = draw
        self.generate.side_effect = generate
        self.matcher.send.side_effect = send
        with self.assertRaises(FinishedException):
            await self.chat(reply_to=SimpleNamespace(message_id=77), message_ids=["50", "77"])

        calls = self.matcher.send.await_args_list
        self.assertGreater(len(calls), 2)
        self.assertTrue(all(not call.kwargs["reply_message"] for call in calls))
        messages = [Message(call.args[0]) for call in calls]
        self.assertEqual(messages[0][0].type, "reply")
        self.assertEqual([str(seg.data["id"]) for msg in messages for seg in msg if seg.type == "reply"], ["77"])
        self.assertEqual("".join(msg.extract_plain_text() for msg in messages[:-1]), reply)
        self.assertEqual([seg.type for seg in messages[-1]], ["image"])
        self.assertTrue(self.start.call_args.kwargs["enabled"])
        self.stop.assert_called_once_with(self.start.return_value)
        self.remember.assert_called_once_with(self.event, "猫")
        self.record.assert_not_awaited()
        self.sticker.assert_not_awaited()

    async def test_image_only_records_merged_turn_after_delivery(self):
        self.want_text.return_value = False

        def send(message, **kwargs):
            self.record.assert_not_awaited()
            self.remember.assert_not_called()
            self.assertTrue(kwargs["reply_message"])
            self.assertEqual(Message(message)[0].type, "image")

        self.matcher.send.side_effect = send
        with self.assertRaises(FinishedException):
            await self.chat(message_ids=["49", "50"])
        self.generate.assert_not_awaited()
        self.matcher.send.assert_awaited_once()
        pending = self.record.await_args.kwargs["pending"]
        self.assertEqual(pending.session_id, self.event.get_session_id())
        self.assertEqual(pending.user_id, self.event.user_id)
        self.assertFalse(pending.cleared)
        self.record.assert_awaited_once_with(
            self.event, self.text, use_persona=False, message_ids=["49", "50"], pending=pending,
        )
        self.stop.assert_called_once_with(self.start.return_value)

    async def test_failed_image_delivery_does_not_record_success(self):
        self.want_text.return_value = False
        self.matcher.send.side_effect = OSError("图片发送失败")
        with self.assertRaisesRegex(OSError, "图片发送失败"):
            await self.chat()
        self.stop.assert_called_once_with(self.start.return_value)
        self.record.assert_not_awaited()
        self.remember.assert_not_called()

    async def check_image_quotes(self, *, reply_to, expected_ids):
        self.want_text.return_value = False
        self.enterContext(patch.object(handlers, "_imagine_user_error", return_value="生图失败"))
        self.enterContext(patch.object(handlers, "cute_reply", side_effect=lambda text, tone: text))
        for failure in (None, handlers.llm.ImagineError("生图失败")):
            with self.subTest(failure=failure):
                self.matcher.send.reset_mock()
                self.record.reset_mock()
                self.remember.reset_mock()
                self.draw.side_effect = failure
                with self.assertRaises(FinishedException):
                    await self.chat(reply_to=reply_to)
                self.matcher.send.assert_awaited_once()
                sent = self.matcher.send.await_args
                self.assertFalse(sent.kwargs["reply_message"])
                message = Message(sent.args[0])
                self.assertEqual([str(s.data["id"]) for s in message if s.type == "reply"], expected_ids)
                if failure:
                    self.assertIn("生图失败", message.extract_plain_text())
                    self.record.assert_not_awaited()
                    self.remember.assert_not_called()
                else:
                    self.assertEqual(message[-1].type, "image")

    async def test_private_image_or_error_never_quotes(self):
        self.event = PrivateMessageEvent(
            time=0, self_id=999, post_type="message", sub_type="friend",
            user_id=201, message_type="private", message_id=50,
            message=Message(self.text), original_message=Message(self.text), raw_message=self.text,
            font=0, sender={"user_id": 201},
        )
        await self.check_image_quotes(reply_to=None, expected_ids=[])

    async def test_merged_image_or_error_only_quotes_the_last_message(self):
        await self.check_image_quotes(reply_to=SimpleNamespace(message_id=77), expected_ids=["77"])

    async def check_interrupted_drawing(self, *, model_error=None, send_error=None):
        drawing = asyncio.Event()

        async def draw(*args, **kwargs):
            self.image_task = asyncio.current_task()
            drawing.set()
            await asyncio.Event().wait()

        async def generate(*args, **kwargs):
            await drawing.wait()
            if model_error is not None:
                raise model_error
            return handlers.ChatResult(reply="猫有胡须")

        self.draw.side_effect = draw
        self.generate.side_effect = generate
        self.matcher.send.side_effect = send_error
        error = model_error or send_error
        with self.assertRaises(type(error)) as caught:
            await self.chat()
        self.assertIs(caught.exception, error)
        self.assertTrue(self.image_task.cancelled())
        self.stop.assert_called_once_with(self.start.return_value)
        self.record.assert_not_awaited()
        self.remember.assert_not_called()

    async def test_model_failure_cancels_pending_drawing(self):
        await self.check_interrupted_drawing(model_error=RuntimeError("模型失败"))
        self.matcher.send.assert_not_awaited()

    async def test_cancelled_chat_cancels_pending_drawing(self):
        await self.check_interrupted_drawing(model_error=asyncio.CancelledError())
        self.matcher.send.assert_not_awaited()

    async def test_text_delivery_failure_cancels_pending_drawing(self):
        await self.check_interrupted_drawing(send_error=OSError("文字发送失败"))
        self.matcher.send.assert_awaited_once()

    async def test_text_only_stops_hint_before_sending(self):
        self.resolve.return_value = (None, False)
        self.text = "介绍一下猫"
        self.generate.return_value = handlers.ChatResult(reply="猫有胡须")

        def send(message, **kwargs):
            self.stop.assert_called_once_with(self.start.return_value)

        self.matcher.send.side_effect = send
        with self.assertRaises(FinishedException):
            await self.chat()
        self.matcher.send.assert_awaited_once()
        self.stop.assert_called_once_with(self.start.return_value)
        self.draw.assert_not_awaited()
