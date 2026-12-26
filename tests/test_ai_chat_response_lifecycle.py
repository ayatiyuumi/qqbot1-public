"""核对聊天提前结束、发完回复后的动作和等待图片时的取消。只用合成消息。"""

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
    global handlers
    folder = unittest.enterModuleContext(tempfile.TemporaryDirectory())
    db = Path(folder) / "ai_chat.db"
    unittest.enterModuleContext(patch.dict("os.environ", {"AI_CHAT_DB": str(db)}))
    try:
        nonebot.get_driver()
    except ValueError:
        nonebot.init(_env_file=None)
        nonebot.get_driver().register_adapter(Adapter)
    from src.bot_core import sqlite_store
    unittest.enterModuleContext(patch.object(sqlite_store, "DEFAULT_DB", db))
    unittest.addModuleCleanup(sqlite_store.close_all)
    exists = Path.exists
    with (
        patch("src.command_registry._load_commands", return_value={}),
        patch.object(Path, "exists", lambda p: p.name != "models.json" and exists(p)),
    ):
        from src.plugins.ai_chat import handlers


def incoming(*, private=False):
    fields = dict(
        time=0, self_id=999, post_type="message", user_id=201, message_id=50, font=0,
        message=Message("测试"), original_message=Message("测试"), raw_message="测试",
        sender={"user_id": 201}, to_me=True,
    )
    if private:
        return PrivateMessageEvent(**fields, message_type="private", sub_type="friend")
    return GroupMessageEvent(**fields, message_type="group", sub_type="normal", group_id=100)


class ResponseLifecycleTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.steps = []
        self.event = incoming()
        self.bot = SimpleNamespace(call_api=AsyncMock(side_effect=self.step("回应")))
        self.matcher = SimpleNamespace(
            send=AsyncMock(side_effect=self.step("发送")), finish=AsyncMock(side_effect=FinishedException),
        )
        self.answer = handlers.ChatResult(
            reply="答复", face_id=handlers.qq_faces.FACE_IDS["cat"],
            sticker_checked=True, sticker_id="selected",
        )
        self.enterContext(patch.multiple(
            handlers, _reaction_last={}, _outbound_name_map=Mock(return_value={}),
            _uses_two_beat_persona=Mock(return_value=False), _recent_imagine_context=Mock(return_value=[]),
            cute_reply=lambda text, tone: text,
        ))
        self.enterContext(patch.object(handlers.config, "REACTION_ENABLED", True))
        self.protect = self.enterContext(patch.object(handlers.config, "looks_like_injection", return_value=False))
        self.prepare = self.enterContext(patch.object(handlers, "_prepare_chat_image", return_value=handlers.ImageRequest()))
        self.start = self.enterContext(patch.object(handlers, "_start_thinking_hint"))
        self.stop = self.enterContext(patch.object(handlers, "_stop_thinking_hint"))
        self.generate = self.enterContext(patch.object(handlers, "_generate_reply", return_value=self.answer))
        self.draw = self.enterContext(patch.object(handlers.cc_imagine, "generate", return_value=(b"cat", "image/png")))
        self.remember = self.enterContext(patch.object(handlers, "_remember_imagine_prompt"))
        self.record = self.enterContext(patch.object(handlers, "_record_imagine_turn", side_effect=self.step("记图")))
        self.guard = self.enterContext(patch.object(handlers.loop_guard, "note_user_reply", side_effect=self.step("防循环")))
        self.follow = self.enterContext(patch.object(handlers.followup, "note_addressed", side_effect=self.step("续话")))
        self.chosen = self.enterContext(patch.object(
            handlers.contextual_sticker, "send_chosen_sticker", side_effect=self.step("已选表情"),
        ))
        self.choose = self.enterContext(patch.object(
            handlers.contextual_sticker, "maybe_send_contextual_sticker", side_effect=self.step("现场选图"),
        ))

    def step(self, name):
        return lambda *args, **kwargs: self.steps.append(name)

    async def chat(self, text="测试", **kwargs):
        with self.assertRaises(FinishedException):
            await handlers._chat(self.bot, self.event, self.matcher, {}, text, "需要输入", **kwargs)
        self.matcher.finish.assert_awaited_once()

    def assert_no_work_started(self):
        self.prepare.assert_not_awaited()
        self.start.assert_not_called()
        self.generate.assert_not_awaited()
        self.draw.assert_not_awaited()
        self.assertEqual(self.steps, [])

    async def test_empty_request_stops_before_protection_or_generation(self):
        await self.chat("")
        self.matcher.finish.assert_awaited_once_with("需要输入", reply_message=True)
        self.protect.assert_not_called()
        self.assert_no_work_started()

    async def test_chat_waits_for_cancelled_hint_to_release_its_resources(self):
        self.event = incoming(private=True)
        started = asyncio.Event()
        released = asyncio.Event()

        async def hint():
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                # 提示发送可能正在异步释放连接，单独调用 cancel() 不保证它已经退出。
                await asyncio.sleep(0)
                released.set()

        task = asyncio.create_task(hint())
        await started.wait()
        self.start.return_value = task
        self.stop.side_effect = lambda pending: pending.cancel()
        try:
            async with asyncio.timeout(2):
                await self.chat()
            self.assertTrue(released.is_set())
            self.assertTrue(task.cancelled())
            self.stop.assert_called_once_with(task)
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_failed_drawing_is_observed_even_when_text_generation_also_fails(self):
        self.prepare.return_value = handlers.ImageRequest("猫")
        failed = asyncio.Event()
        error = RuntimeError("文字生成失败")

        async def draw(*args, **kwargs):
            failed.set()
            raise ValueError("绘图失败")

        async def generate(*args, **kwargs):
            await failed.wait()
            raise error

        self.draw.side_effect = draw
        self.generate.side_effect = generate
        loop = asyncio.get_running_loop()
        errors = []
        previous = loop.get_exception_handler()
        loop.set_exception_handler(lambda _, context: errors.append(context))
        try:
            with patch.object(handlers.imagine_intent, "needs_chat_reply", return_value=True):
                async with asyncio.timeout(2):
                    with self.assertRaises(RuntimeError) as raised:
                        await self.chat("画一只猫，再介绍一下")
            self.assertIs(raised.exception, error)
            self.assertEqual(errors, [])
            self.stop.assert_called_once_with(self.start.return_value)
            self.matcher.send.assert_not_awaited()
            self.assertEqual(self.steps, [])
        finally:
            loop.set_exception_handler(previous)

    async def test_persona_protection_stops_before_image_and_hint(self):
        self.protect.return_value = True
        await self.chat()
        self.matcher.finish.assert_awaited_once_with(handlers.config._INJECTION_REPLY, reply_message=True)
        self.assert_no_work_started()

    async def test_group_reacts_and_sends_selected_sticker_before_followup(self):
        await self.chat()
        self.assertEqual(self.steps, ["发送", "防循环", "回应", "已选表情", "续话"])
        self.guard.assert_called_once_with(100, 201)
        self.bot.call_api.assert_awaited_once_with(
            "set_msg_emoji_like", message_id="50", emoji_id=self.answer.face_id, set=True,
        )
        self.chosen.assert_awaited_once_with(self.bot, self.event, "selected")
        self.follow.assert_called_once_with(100, 201)

    async def test_without_persona_skips_guard_but_still_completes_group_reply(self):
        self.protect.return_value = True
        self.answer.sticker_checked = False
        self.answer.sticker_id = None
        await self.chat(use_persona=False)
        self.protect.assert_not_called()
        self.assertEqual(self.steps, ["发送", "回应", "现场选图", "续话"])
        self.choose.assert_awaited_once_with(self.bot, self.event, "答复", query=None, user_text="测试")

    async def test_private_reply_skips_group_actions_and_does_not_retry_empty_sticker_choice(self):
        self.event = incoming(private=True)
        self.answer.sticker_id = None
        await self.chat()
        self.assertEqual(self.steps, ["发送"])
        self.assertFalse(self.matcher.send.await_args.kwargs["reply_message"])

    async def test_image_only_records_delivery_before_group_actions_without_reaction(self):
        self.prepare.return_value = handlers.ImageRequest("猫")
        with patch.object(handlers.imagine_intent, "needs_chat_reply", return_value=False):
            await self.chat("画只猫")
        self.assertEqual(self.steps, ["发送", "记图", "防循环", "续话"])
        self.generate.assert_not_awaited()
        self.remember.assert_called_once_with(self.event, "猫")

    async def test_failed_mixed_drawing_keeps_text_and_reaction_but_never_adds_sticker(self):
        self.prepare.return_value = handlers.ImageRequest("猫")
        self.draw.side_effect = handlers.llm.ImagineError("画图失败")
        self.answer.pending_image = Mock()
        with (
            patch.object(handlers.imagine_intent, "needs_chat_reply", return_value=True),
            patch.object(handlers, "_imagine_user_error", return_value="画图失败"),
        ):
            await self.chat("画只猫再介绍一下")
        self.assertEqual(self.steps, ["发送", "发送", "防循环", "回应", "续话"])
        first, second = self.matcher.send.await_args_list
        self.assertEqual(Message(first.args[0]).extract_plain_text(), "答复")
        self.assertEqual(second.args[0], "画图失败")
        self.assertFalse(second.kwargs["reply_message"])
        self.remember.assert_not_called()
        self.answer.pending_image.mark_image_sent.assert_not_called()

    async def test_external_cancellation_after_text_does_not_mark_or_finish_a_pending_image(self):
        self.prepare.return_value = handlers.ImageRequest("猫")
        self.answer.pending_image = Mock()
        drawing, sent, stopped = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def draw(*args, **kwargs):
            drawing.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        self.draw.side_effect = draw
        self.matcher.send.side_effect = lambda *args, **kwargs: sent.set()
        with patch.object(handlers.imagine_intent, "needs_chat_reply", return_value=True):
            task = asyncio.create_task(self.chat("介绍一下猫再画一张"))
            try:
                await asyncio.wait_for(asyncio.gather(drawing.wait(), sent.wait()), 2)
                self.stop.assert_not_called()
            finally:
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(task, 2)
        self.assertTrue(stopped.is_set())
        self.stop.assert_called_once_with(self.start.return_value)
        self.matcher.send.assert_awaited_once()
        self.matcher.finish.assert_not_awaited()
        self.remember.assert_not_called()
        self.answer.pending_image.mark_image_sent.assert_not_called()
        self.assertEqual(self.steps, [])
