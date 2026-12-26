"""用合成群消息核对连发队列的等待、退出和合并，不连接 QQ 或模型。"""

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
    global handlers, message_parser
    # 插件导入时会加载历史，临时库也隔离旧 JSON 的迁移。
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
    from src.plugins.ai_chat import handlers, message_parser


class BurstLifecycleTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.chat = AsyncMock()
        self.tasks = []
        self.collectors = {}
        self.matchers = {}
        self.release = asyncio.Event()

        async def collect(bot, event, **kwargs):
            return await self.collectors[event.message_id]()

        self.enterContext(patch.multiple(
            handlers, _bursts=type(handlers._bursts)(), _loop_guard_allows=lambda event: True,
            _natural_chat_models=lambda selected: [{"command": "test"}], _chat=self.chat,
        ))
        self.enterContext(patch.multiple(handlers.config, CHAT_COALESCE_SECONDS=0, load_chat_model=lambda: None))
        self.enterContext(patch.object(handlers.followup, "note_addressed"))
        self.resolve = self.enterContext(patch.object(
            handlers.imagine_intent, "resolve_image_request", return_value=(None, False),
        ))
        self.enterContext(patch.object(message_parser, "collect_chat", side_effect=collect))
        self.enterContext(patch("src.bot_core.debug_trace.note"))

    def test_bursts_never_merge_messages_addressed_to_different_bots(self):
        for kind in (GroupMessageEvent, PrivateMessageEvent):
            def event(bot_id):
                return kind.model_construct(self_id=bot_id, user_id=123, group_id=123)

            first = handlers._burst_for(event(5))
            self.assertIs(first, handlers._burst_for(event(5)))
            self.assertIsNot(first, handlers._burst_for(event(6)))

    async def asyncTearDown(self):
        for task in self.tasks:
            task.cancel()
        await asyncio.wait_for(asyncio.gather(*self.tasks, return_exceptions=True), 2)

    async def start_message(self, number, text, *, images=(), gate=None, fail=False):
        message = Message(text)
        if images:
            message += MessageSegment.image("test.jpg")
        event = GroupMessageEvent(
            time=0, self_id=999, post_type="message", sub_type="normal",
            user_id=1, message_type="group", group_id=7, message_id=number,
            message=message, original_message=message, raw_message=str(message), font=0,
            sender={"user_id": 1, "nickname": "测试"}, to_me=True,
        )
        matcher = SimpleNamespace(send=AsyncMock(), finish=AsyncMock(side_effect=FinishedException))
        self.matchers[number] = matcher
        started = asyncio.Event()

        async def prepare():
            started.set()
            if gate is not None:
                await gate.wait()
            if fail:
                raise RuntimeError("采集失败")
            return message_parser.CollectedChat(text, images=list(images))

        self.collectors[number] = prepare
        task = asyncio.create_task(handlers.handle_chat(None, event, matcher))
        self.tasks.append(task)
        # 没有 gate 的消息会直接完成采集，若前面还有消息，就会停在排队处。
        await asyncio.wait_for(started.wait(), 2)
        return task

    def assert_single_reply(self, number, text):
        self.chat.assert_awaited_once()
        args, kwargs = self.chat.await_args
        self.assertEqual(args[1].message_id, number)
        self.assertEqual(args[4], text)
        self.assertEqual(kwargs["cc_sticker_text"], text)
        self.assertEqual(kwargs["message_ids"], [str(number)])
        self.assertEqual(kwargs["reply_to"].message_id, number)
        self.assertIsNone(kwargs["images"])

    def pause_next_reply(self):
        sending = asyncio.Event()
        finish = asyncio.Event()

        async def send(*args, **kwargs):
            if not sending.is_set():
                sending.set()
                await finish.wait()

        self.chat.side_effect = send
        return sending, finish

    async def test_failed_first_collection_releases_waiting_message(self):
        first = await self.start_message(1, "首条", gate=self.release, fail=True)
        second = await self.start_message(2, "后续")
        self.release.set()
        with self.assertRaisesRegex(RuntimeError, "采集失败"):
            await asyncio.wait_for(first, 2)
        await asyncio.wait_for(second, 2)
        self.assert_single_reply(2, "后续")

    async def test_cancelled_first_collection_releases_waiting_message(self):
        first = await self.start_message(1, "首条", gate=self.release)
        second = await self.start_message(2, "后续")
        first.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await asyncio.wait_for(first, 2)
        await asyncio.wait_for(second, 2)
        self.assert_single_reply(2, "后续")

    async def test_cancelled_waiter_contributes_no_text_image_or_quote(self):
        first = await self.start_message(1, "首条", gate=self.release)
        second = await self.start_message(2, "取消", images=[(b"discard", "image/jpeg")])
        second.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await asyncio.wait_for(second, 2)
        self.release.set()
        await asyncio.wait_for(first, 2)
        self.assert_single_reply(1, "首条")

    async def test_waiter_cancelled_in_same_loop_turn_is_excluded(self):
        first = await self.start_message(1, "首条", gate=self.release)
        second = await self.start_message(2, "取消", images=[(b"discard", "image/jpeg")])
        # 先唤醒首条，紧接着取消后续消息，刻意不给后者先清理的机会。
        self.release.set()
        second.cancel()
        await asyncio.wait_for(first, 2)
        with self.assertRaises(asyncio.CancelledError):
            await asyncio.wait_for(second, 2)
        self.assert_single_reply(1, "首条")

    async def test_waiter_stays_until_replacement_sender_finishes(self):
        sending, finish = self.pause_next_reply()
        first = await self.start_message(1, "首条", gate=self.release, fail=True)
        second = await self.start_message(2, "接手")
        third = await self.start_message(3, "补充")
        self.release.set()
        with self.assertRaisesRegex(RuntimeError, "采集失败"):
            await asyncio.wait_for(first, 2)
        await asyncio.wait_for(sending.wait(), 2)
        # 首条退出时第二、三条都会被唤醒，第三条仍要等第二条发完。
        self.assertFalse(third.done())
        finish.set()
        await asyncio.wait_for(second, 2)
        with self.assertRaises(FinishedException):
            await asyncio.wait_for(third, 2)
        self.chat.assert_awaited_once()
        args, kwargs = self.chat.await_args
        self.assertEqual(args[1].message_id, 2)
        self.assertEqual(args[4], "接手\n补充")
        self.assertEqual(kwargs["message_ids"], ["2", "3"])
        self.assertEqual(kwargs["reply_to"].message_id, 3)

    async def test_new_batch_runs_independently_and_cancelled_sender_releases_waiter(self):
        sending, _ = self.pause_next_reply()
        first = await self.start_message(1, "首条", gate=self.release)
        second = await self.start_message(2, "补充")
        self.release.set()
        await asyncio.wait_for(sending.wait(), 2)
        third = await self.start_message(3, "下一批")
        await asyncio.wait_for(third, 2)
        self.assertFalse(second.done())
        first.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await asyncio.wait_for(first, 2)
        with self.assertRaises(FinishedException):
            await asyncio.wait_for(second, 2)
        self.assertEqual(self.chat.await_count, 2)
        previous, current = self.chat.await_args_list
        self.assertEqual(previous.kwargs["message_ids"], ["1", "2"])
        self.assertEqual(current.kwargs["message_ids"], ["3"])
        self.assertEqual(current.args[4], "下一批")
        self.assertEqual(current.kwargs["reply_to"].message_id, 3)

    async def test_missing_edit_source_quotes_latest_message_and_releases_waiter(self):
        first = await self.start_message(1, "这张图", gate=self.release)
        second = await self.start_message(2, "换个背景")
        self.resolve.return_value = ("换个背景", True)
        with patch.object(message_parser, "collect_source_images", return_value=[]) as collect:
            self.release.set()
            for task in (first, second):
                with self.assertRaises(FinishedException):
                    await asyncio.wait_for(task, 2)
        self.chat.assert_not_awaited()
        self.assertEqual([call.args[1].message_id for call in collect.await_args_list], [1, 2, 2])
        self.assertTrue(collect.await_args.kwargs["include_lookback"])
        sent = self.matchers[1].finish.await_args
        self.assertFalse(sent.kwargs["reply_message"])
        self.assertEqual([str(s.data["id"]) for s in sent.args[0] if s.type == "reply"], ["2"])
        self.matchers[2].finish.assert_awaited_once_with()

    async def test_slow_image_is_merged_once_in_arrival_order_and_last_message_quoted(self):
        self.enterContext(patch.object(handlers.config, "CHAT_COALESCE_SECONDS", 0.001))
        photo = (b"photo", "image/jpeg")
        other = (b"other", "image/png")
        finish_download = asyncio.Event()
        first = await self.start_message(1, "第一张", images=[photo], gate=self.release)
        second = await self.start_message(
            2, "第二张", images=[(photo[0], "image/png"), other], gate=finish_download,
        )
        third = await self.start_message(3, "有什么区别")
        self.release.set()
        # 图片已经到达但尚未下载完，超过普通合并窗口也不能先回答。
        done, _ = await asyncio.wait(self.tasks, timeout=0.05)
        self.assertFalse(done)
        self.chat.assert_not_awaited()
        finish_download.set()
        results = await asyncio.wait_for(asyncio.gather(first, second, third, return_exceptions=True), 2)
        self.assertIsNone(results[0])
        for result in results[1:]:
            self.assertIsInstance(result, FinishedException)
        self.chat.assert_awaited_once()
        args, kwargs = self.chat.await_args
        self.assertEqual(args[1].message_id, 1)
        self.assertEqual(args[4], "第一张\n第二张\n有什么区别")
        self.assertEqual(kwargs["images"], [photo, other])
        self.assertEqual(kwargs["message_ids"], ["1", "2", "3"])
        self.assertEqual(kwargs["reply_to"].message_id, 3)


if __name__ == "__main__":
    unittest.main()
