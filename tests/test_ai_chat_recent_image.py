"""问到图时回头读最近的普通图。不请求视觉模型。"""

from __future__ import annotations

import asyncio
import time
import unittest
from collections import OrderedDict, deque
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, GroupMessageEvent, Message, MessageSegment, PrivateMessageEvent
from nonebot.exception import FinishedException

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.ai_chat import chat_burst, config, group_context, handlers, message_parser


def _event(text: str, *, group_id: int = 7, message_id: int = 2) -> GroupMessageEvent:
    message = Message(text)
    return GroupMessageEvent(
        time=0, self_id=999, post_type="message", sub_type="normal",
        user_id=1, message_type="group", group_id=group_id,
        message_id=message_id, message=message, original_message=message,
        raw_message=text, font=0,
        sender={"user_id": 1, "nickname": "测"}, to_me=True,
    )


def _private_event(message="", *, user=1, self_id=999, message_id=1):
    message = Message(message)
    return PrivateMessageEvent(
        time=0, self_id=self_id, post_type="message", sub_type="friend",
        user_id=user, message_type="private", message_id=message_id,
        message=message, original_message=message, raw_message=str(message),
        font=0, sender={"user_id": user, "nickname": "测试"}, to_me=True,
    )


class RecentImageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._orig = group_context._group_buffer.copy()
        group_context._group_buffer.clear()

    def tearDown(self) -> None:
        group_context._group_buffer.clear()
        group_context._group_buffer.update(self._orig)

    def test_ask_detects_image_questions_only(self) -> None:
        self.assertTrue(group_context.asks_about_image("这张图怎么样"))
        self.assertTrue(group_context.asks_about_image("你看这图"))
        self.assertTrue(group_context.asks_about_image("这是谁"))
        self.assertTrue(group_context.asks_about_image("这个是什么？"))
        self.assertTrue(group_context.asks_about_image("这个角色是谁"))
        self.assertTrue(group_context.asks_about_image("  这是什么游戏？ "))
        self.assertTrue(group_context.asks_about_image("这张是谁啊"))
        self.assertFalse(group_context.asks_about_image("刚才那张地图加载完了吗"))
        for question in ("这是什么游戏", "这是啥游戏啊？", "那是哪一款游戏", "这是什么番", "这是哪部电影"):
            with self.subTest(question=question):
                self.assertTrue(group_context.asks_about_image(question))
        self.assertFalse(group_context.asks_about_image("你是谁"))
        self.assertFalse(group_context.asks_about_image("小明是谁"))
        self.assertFalse(group_context.asks_about_image("在吗"))
        self.assertFalse(group_context.asks_about_image("今天地图好大"))
        self.assertFalse(group_context.asks_about_image("你在玩什么游戏"))
        self.assertFalse(group_context.asks_about_image("这是什么游戏规则"))

    def test_refs_keep_photo_and_mark_sticker(self) -> None:
        message = Message([
            MessageSegment("image", {"file": "photo.jpg", "url": "https://example.test/p.jpg", "sub_type": 0}),
            MessageSegment("image", {"file": "face.jpg", "url": "https://example.test/f.jpg", "sub_type": 1}),
        ])
        event = _event("")
        event.message = message
        refs = group_context.image_refs_of(event)
        self.assertEqual(len(refs), 2)
        self.assertFalse(group_context._is_sticker_ref(refs[0]))
        self.assertTrue(group_context._is_sticker_ref(refs[1]))

    def test_recent_target_skips_sticker_and_old_photo(self) -> None:
        now = time.time()
        group_context._group_buffer[7] = deque([
            {
                "message_id": 1,
                "timestamp": now - 30,
                "name": "阿强",
                "text": "",
                "image": "图片",
                "image_refs": [{"file": "photo.jpg", "url": "https://example.test/p.jpg", "sub_type": 0}],
            },
            {
                "message_id": 2,
                "timestamp": now - 10,
                "name": "阿强",
                "text": "",
                "image": "图片",
                "image_refs": [{"file": "face.jpg", "url": "https://example.test/f.jpg", "sub_type": 1}],
            },
            {
                "message_id": 3,
                "timestamp": now - config.RECENT_IMAGE_LOOKBACK_SECONDS - 5,
                "name": "别人",
                "text": "",
                "image": "图片",
                "image_refs": [{"file": "old.jpg", "url": "https://example.test/o.jpg", "sub_type": 0}],
            },
        ])
        targets = group_context.recent_image_targets(7, now=now)
        self.assertEqual(len(targets), 1)
        self.assertEqual(targets[0]["message_id"], 1)
        self.assertEqual(targets[0]["segs"][0]["data"]["file"], "photo.jpg")

    async def test_lookback_describes_recent_photo_once(self) -> None:
        group_context._group_buffer[7] = deque([{
            "message_id": 50,
            "timestamp": time.time(),
            "name": "阿强",
            "text": "",
            "image": "图片",
            "image_refs": [{"file": "photo.jpg", "url": "https://example.test/p.jpg", "sub_type": 0}],
        }])

        async def fake_describe(_bot, segs, _budget):
            self.assertEqual(segs[0]["data"]["file"], "photo.jpg")
            return ["桌上有一只猫"]

        event = _event("这张图怎么样")
        budget = message_parser._ImageBudget()
        with patch(
            "src.plugins.ai_chat.message_parser._describe_images",
            new=AsyncMock(side_effect=fake_describe),
        ):
            text = await message_parser._lookback_recent_image(None, event, budget)
        self.assertIn("阿强", text)
        self.assertIn("桌上有一只猫", text)
        self.assertIn("桌上有一只猫", group_context._group_buffer[7][0]["image"])
        again = group_context.recent_image_targets(7)
        self.assertEqual(again, [])

    async def test_group_attachment_lookback_keeps_raw_reference_for_next_question(self):
        group_context._group_buffer[7] = deque([{
            "message_id": 50, "timestamp": time.time(), "name": "阿强", "image": "图片",
            "image_refs": [{"file": "photo.jpg", "url": "https://example.test/p.jpg"}],
        }])
        prepared = (b"prepared-photo", "image/jpeg")
        with patch.object(message_parser.vision, "prepare_image", return_value=prepared), \
             patch.object(message_parser.vision, "describe_image", side_effect=AssertionError("no separate vision call")):
            first = await message_parser.collect_chat(None, _event("这是谁"), attach_images=True)
            second = await message_parser.collect_chat(None, _event("这是什么角色"), attach_images=True)
        self.assertEqual(first.images, [prepared])
        self.assertEqual(second.images, [prepared])
        self.assertEqual(group_context._group_buffer[7][0]["image"], "图片")


class PrivateRecentImageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        patcher = patch.object(group_context, "_private_images", OrderedDict())
        patcher.start()
        self.addCleanup(patcher.stop)
        self.photo = MessageSegment("image", {"file": "photo.jpg", "url": "https://example.test/p.jpg"})

    async def test_edit_only_followup_keeps_the_picture_selected_at_arrival(self):
        for group in (True, False):
            with self.subTest(group=group):
                event = _event("把大字改成小") if group else _private_event("把大字改成小", message_id=2)
                group_context.remember_private_image(_private_event(Message(self.photo)))
                target = {"message_id": 1, "segs": [{"type": "image", "data": self.photo.data.copy()}]}
                prepared = (b"original", "image/jpeg")
                with patch.object(group_context, "recent_image_targets", return_value=[target]) as recent, \
                        patch.object(message_parser.vision, "prepare_image_for_imagine", return_value=prepared) as edit:
                    item = chat_burst.BurstItem(event)
                    await item.collect(None, None, is_group=group)
                    recent.return_value = []
                    other = MessageSegment("image", {"file": "later.jpg"})
                    group_context.remember_private_image(_private_event(Message(other), message_id=3))
                    text, images = await chat_burst.ChatBatch([item]).chat_input(None)
                self.assertEqual(text, "把大字改成小")
                self.assertEqual(images, [prepared])
                self.assertEqual(edit.await_args.args[1]["data"]["file"], "photo.jpg")

    async def test_edit_with_unrelated_quote_does_not_pull_the_latest_photo(self):
        target = {"message_id": 1, "segs": [{"type": "image", "data": self.photo.data.copy()}]}
        event = _event("把大字改成小")
        event.reply = SimpleNamespace(message=Message("不含图片的文字"))
        with patch.object(group_context, "recent_image_targets", return_value=[target]), \
                patch.object(message_parser.vision, "prepare_image_for_imagine", return_value=(b"unexpected", "image/png")) as edit:
            self.assertEqual(await message_parser.collect_source_images(None, event, include_lookback=True), [])
        edit.assert_not_awaited()

    async def test_inaccessible_current_image_never_substitutes_an_unrelated_older_one(self):
        event = _event("把大字改成小")
        event.message.append(self.photo)
        follow = _event("换个背景", message_id=3)
        target = {"message_id": 1, "segs": [{"type": "image", "data": {"file": "unrelated.jpg"}}]}
        with patch.object(group_context, "recent_image_targets", return_value=[target]), \
                patch.object(message_parser.vision, "prepare_image_for_imagine", return_value=None) as edit:
            first = chat_burst.BurstItem(event, text="把大字改成小", own_text="把大字改成小")
            last = chat_burst.BurstItem(follow, text="换个背景", own_text="换个背景")
            self.assertIsNone(await chat_burst.ChatBatch([first, last]).chat_input(None))
        self.assertEqual(edit.await_count, 1)

    async def test_picture_then_who_is_this_reuses_original_image(self):
        prepared = (b"prepared-photo", "image/jpeg")
        with patch.object(message_parser.vision, "prepare_image", return_value=prepared) as prepare, \
             patch.object(message_parser.vision, "describe_image", side_effect=AssertionError("no separate vision call")):
            await message_parser.collect_chat(None, _private_event(Message(self.photo)), attach_images=True)
            result = await message_parser.collect_chat(None, _private_event("这是谁", message_id=2), attach_images=True)
        self.assertEqual(result.images, [prepared])
        self.assertIn("这是谁", result.text)
        self.assertIn("刚才在这个私聊里发的图", result.text)
        self.assertEqual(prepare.await_count, 2)

    async def test_cache_is_private_to_user_and_bot_and_expires(self):
        group_context.remember_private_image(_private_event(Message(self.photo)))
        self.assertEqual(group_context.private_image_targets(_private_event("这是谁", user=2)), [])
        self.assertEqual(group_context.private_image_targets(_private_event("这是谁", self_id=998)), [])
        self.assertEqual(group_context.private_image_targets(_event("这是谁")), [])
        with patch.object(message_parser.vision, "prepare_image", side_effect=AssertionError("not an image question")):
            result = await message_parser.collect_chat(None, _private_event("你是谁"), attach_images=True)
        self.assertEqual(result.images, [])
        later = time.time() + config.RECENT_IMAGE_LOOKBACK_SECONDS + 1
        self.assertEqual(group_context.private_image_targets(_private_event("这是谁"), now=later), [])

    async def test_explicit_quote_or_mention_does_not_pull_an_unrelated_image(self):
        group_context.remember_private_image(_private_event(Message(self.photo)))
        quote = _private_event("这是谁")
        quote.reply = SimpleNamespace(message=Message("小明"))
        mention = _private_event(Message([MessageSegment.at(12345), MessageSegment.text("这是谁")]))
        for event in (quote, mention):
            with self.subTest(event=event), patch.object(message_parser.vision, "prepare_image") as prepare:
                result = await message_parser._lookback_recent_image(None, event, message_parser._ImageBudget(attach=True))
                self.assertEqual(result, "")
                prepare.assert_not_called()

    def test_independent_command_images_do_not_replace_natural_chat_image(self):
        group_context.remember_private_image(_private_event(Message(self.photo)))
        command = _private_event(Message([MessageSegment.text("/grok "), MessageSegment.image("other.jpg")]))
        group_context.remember_private_image(command)
        target = group_context.private_image_targets(_private_event("这是谁"))[0]
        self.assertEqual(target["segs"][0]["data"]["file"], "photo.jpg")


class ImageBurstTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.chat = AsyncMock()
        for target, field, value in (
            (handlers, "_bursts", {}),
            (handlers, "_loop_guard_allows", lambda event: True),
            (handlers, "_natural_chat_models", lambda selected: [{"command": "grok"}]),
            (handlers, "_chat", self.chat),
            (config, "CHAT_COALESCE_SECONDS", 0.05),
            (config, "CHAT_IMAGE_COALESCE_SECONDS", 0.4),
            (group_context, "_private_images", OrderedDict()),
        ):
            patcher = patch.object(target, field, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.prepared = (b"prepared-photo", "image/jpeg")
        self.photo = Message(MessageSegment.image("https://example.test/p.jpg"))

    async def run_messages(self, first, second):
        result = await asyncio.wait_for(asyncio.gather(first, second, return_exceptions=True), 2)
        self.assertTrue(all(value is None or isinstance(value, FinishedException) for value in result), result)
        self.chat.assert_awaited_once()
        self.assertEqual(self.chat.await_args.kwargs["images"], [self.prepared])
        self.assertIn("这是谁", self.chat.await_args.args[4])
        self.assertEqual(self.chat.await_args.kwargs["message_ids"], ["1", "2"])
        self.assertEqual(self.chat.await_args.kwargs["reply_to"].message_id, 2)

    def matcher(self):
        return SimpleNamespace(send=AsyncMock(), finish=AsyncMock(side_effect=FinishedException))

    async def test_question_before_slow_image_waits_and_answers_once(self):
        preparing = asyncio.Event()
        release = asyncio.Event()

        async def prepare(*args):
            preparing.set()
            await release.wait()
            return self.prepared

        with patch.object(message_parser.vision, "prepare_image", side_effect=prepare):
            first = asyncio.create_task(handlers.handle_chat(None, _private_event("这是谁"), self.matcher()))
            await asyncio.sleep(0.08)
            second = asyncio.create_task(handlers.handle_chat(None, _private_event(self.photo, message_id=2), self.matcher()))
            await asyncio.wait_for(preparing.wait(), 1)
            await asyncio.sleep(0.08)
            self.chat.assert_not_awaited()
            release.set()
            await self.run_messages(first, second)

    async def test_picture_then_question_after_old_quiet_window_answers_once(self):
        with patch.object(message_parser.vision, "prepare_image", return_value=self.prepared):
            first = asyncio.create_task(handlers.handle_chat(None, _private_event(self.photo), self.matcher()))
            await asyncio.sleep(0.08)
            self.chat.assert_not_awaited()
            second = asyncio.create_task(handlers.handle_chat(None, _private_event("这是谁", message_id=2), self.matcher()))
            await self.run_messages(first, second)

    async def test_game_question_after_picture_turn_reuses_original_image(self):
        with patch.object(message_parser.vision, "prepare_image", return_value=self.prepared) as prepare, \
             patch.object(message_parser.vision, "describe_image", side_effect=AssertionError("no separate vision call")):
            await handlers.handle_chat(None, _private_event(self.photo), self.matcher())
            self.chat.assert_awaited_once()
            self.chat.reset_mock()

            question = _private_event("这是什么游戏", message_id=2)
            await handlers.handle_chat(None, question, self.matcher())

        self.chat.assert_awaited_once()
        self.assertIn("这是什么游戏", self.chat.await_args.args[4])
        self.assertEqual(self.chat.await_args.kwargs["images"], [self.prepared])
        self.assertEqual(self.chat.await_args.kwargs["message_ids"], ["2"])
        self.assertEqual(prepare.await_count, 2)

    async def test_ordinary_text_keeps_the_short_wait(self):
        await asyncio.wait_for(handlers.handle_chat(None, _private_event("早上好"), self.matcher()), 0.25)
        self.chat.assert_awaited_once()
        self.assertIsNone(self.chat.await_args.kwargs["images"])


if __name__ == "__main__":
    unittest.main()
