"""自然对话、免 @ 续话和旁听的分流。用合成事件，不请求模型或 QQ。"""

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
    with patch.object(Path, "exists", lambda p: p.name != "models.json" and exists(p)):
        from src.plugins.ai_chat import handlers


def event(content, *, private=False, user=101, to_me=False):
    message = Message(content)
    fields = dict(
        time=0, self_id=999, post_type="message", user_id=user, message_id=51,
        message=message, original_message=message, raw_message=str(message), font=0, to_me=to_me,
        sender={"user_id": user, "nickname": "昵称", "card": "群名片"},
    )
    if private:
        return PrivateMessageEvent(**fields, message_type="private", sub_type="friend")
    return GroupMessageEvent(**fields, message_type="group", sub_type="normal", group_id=200)


class MessageRuleTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(handlers, "_COMMAND_START", {"/", "!!"}))
        self.window = self.enterContext(patch.object(handlers.followup, "in_window", return_value=True))

    def test_neither_route_takes_commands_self_messages_or_ambiguous_quotes(self):
        # 只有 reply 段而没有解析到引用者时，不能把用户对别人说的话当成提问。
        aside = Message([MessageSegment.reply(12), MessageSegment.at(202), MessageSegment.text("你呢")])
        late_reply = Message([MessageSegment.text("你呢"), MessageSegment.reply(12), MessageSegment.at(202)])
        for incoming in (event("  !!未知命令"), event("你好", user=999), event(aside), event(late_reply)):
            self.assertFalse(handlers._is_natural_chat(incoming, to_me=True))
            self.assertFalse(handlers._is_followup_chat(incoming, to_me=False))
        self.window.assert_not_called()

    def test_boardgame_requests_never_fall_through_to_chat_after_refused_or_missing_game(self):
        for text in ("五子棋后手", "黑白棋", "落子 A1", "重载围棋棋局"):
            self.assertFalse(handlers._is_natural_chat(event(text), to_me=True))
            self.assertFalse(handlers._is_followup_chat(event(text), to_me=False))
        self.assertTrue(handlers._is_natural_chat(event("五子棋怎么下？"), to_me=True))
        self.assertTrue(handlers._is_natural_chat(event("围棋", private=True), to_me=True))
        self.window.assert_not_called()

    def test_partial_prefix_routes_by_addressing_even_with_open_followup_window(self):
        for addressed in (True, False):
            incoming = event("!接着说", to_me=addressed)
            self.assertEqual(handlers._is_natural_chat(incoming, to_me=addressed), addressed)
            self.assertEqual(handlers._is_followup_chat(incoming, to_me=addressed), not addressed)
        self.window.assert_called_once_with(200, 101)

    def test_empty_group_mention_and_private_receipt_are_distinct(self):
        self.assertTrue(handlers._is_natural_chat(event("  "), to_me=True))
        for segment in (MessageSegment("file", {"file": "receipt"}), MessageSegment.json('{"app":"share"}')):
            self.assertFalse(handlers._is_natural_chat(event(segment, private=True), to_me=True))
            self.assertFalse(handlers._is_followup_chat(event(segment), to_me=False))
        self.assertTrue(handlers._is_natural_chat(event(MessageSegment.face(182), private=True), to_me=True))
        self.assertFalse(handlers._is_followup_chat(event("继续", private=True), to_me=False))
        self.window.assert_not_called()


class ObserverTests(unittest.IsolatedAsyncioTestCase):
    async def test_guard_observes_group_commands_but_only_chat_enters_topic_memory(self):
        with (
            patch.object(handlers, "_COMMAND_START", {"!!"}),
            patch.object(handlers.loop_guard, "observe_group_message") as observe,
            patch.object(handlers.loop_guard, "looks_like_bot", return_value=False) as classify,
            patch.object(handlers.topic_memory, "note_message") as note,
        ):
            await handlers._observe_for_loop_guard(event("私聊", private=True))
            observe.assert_not_called()
            await handlers._observe_for_loop_guard(event("  !!指令"))
            await handlers._observe_for_loop_guard(event("自身回执", user=999))
            self.assertEqual(observe.call_count, 2)
            note.assert_not_called()
            await handlers._observe_for_loop_guard(event("刚才说到哪里", to_me=True))
            observe.assert_called_with(
                group_id=200, user_id=101, self_id=999, nickname="昵称", card="群名片", mentioned=True,
            )
            classify.assert_called_once_with(101, nickname="昵称", card="群名片", self_id=999, group_id=200)
            note.assert_called_once_with(
                key="g200", user_id=101, name="群名片", text="刚才说到哪里", is_bot=False,
            )


class FollowupHandlerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot = object()
        self.incoming = event("那这张呢")
        self.matcher = SimpleNamespace(finish=AsyncMock(side_effect=FinishedException))
        self.images = [(b"image", "image/jpeg")]
        self.models = [{"command": "primary"}, {"command": "backup"}]
        self.guard = self.enterContext(patch.object(handlers, "_loop_guard_allows", return_value=True))
        self.collect = self.enterContext(patch.object(
            handlers.message_parser, "collect_chat",
            return_value=handlers.message_parser.CollectedChat("  那这张呢  ", images=self.images),
        ))
        self.enterContext(patch.object(handlers.config, "load_chat_model", return_value=None))
        self.route = self.enterContext(patch.object(handlers, "_natural_chat_models", return_value=self.models))
        self.enterContext(patch.object(handlers.group_context, "recent_chat_snapshot", return_value="上一轮"))
        self.judge = self.enterContext(patch.object(handlers.followup, "is_speaking_to_bot", return_value=True))
        self.chat = self.enterContext(patch.object(handlers, "_chat"))

    async def handle(self):
        await handlers.handle_followup_chat(self.bot, self.incoming, self.matcher)

    async def test_accepted_followup_keeps_original_image_message_id_and_model_order(self):
        await self.handle()
        self.collect.assert_awaited_once_with(self.bot, self.incoming, matcher=self.matcher, attach_images=True)
        self.judge.assert_awaited_once_with(
            user_text="那这张呢", recent_chat="上一轮", model=self.models[0], fallbacks=self.models[1:],
        )
        self.chat.assert_awaited_once()
        args, options = self.chat.await_args
        self.assertEqual(args[:5], (self.bot, self.incoming, self.matcher, self.models[0], "那这张呢"))
        self.assertEqual(options["model_fallbacks"], self.models[1:])
        self.assertEqual(options["images"], self.images)
        self.assertEqual(options["message_ids"], ["51"])

    async def test_guard_and_missing_model_stop_before_classification(self):
        self.guard.return_value = False
        with self.assertRaises(FinishedException):
            await self.handle()
        self.collect.assert_not_awaited()
        self.guard.return_value = True
        self.route.return_value = []
        with self.assertRaises(FinishedException):
            await self.handle()
        self.collect.assert_awaited_once()
        self.judge.assert_not_awaited()
        self.chat.assert_not_awaited()

    async def test_negative_verdict_ends_silently(self):
        self.judge.return_value = False
        with self.assertRaises(FinishedException):
            await self.handle()
        self.judge.assert_awaited_once()
        self.matcher.finish.assert_awaited_once_with()
        self.chat.assert_not_awaited()
