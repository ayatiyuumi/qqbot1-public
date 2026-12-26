"""检查模型表情标记会变成群消息回应，不混进回复文字或记忆。"""

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from nonebot.exception import FinishedException

import nonebot
from nonebot.adapters.onebot.v11 import Adapter


try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.ai_chat import config, handlers, qq_faces


class EmojiNoticeTests(unittest.IsolatedAsyncioTestCase):
    async def test_sources_have_precedence_and_invalid_items_are_skipped(self):
        context = handlers.group_context
        bot = SimpleNamespace(get_group_member_info=AsyncMock(return_value={"card": "小甲"}))
        event = SimpleNamespace(
            group_id="100", user_id="200", self_id="300", message_id="400", emoji_id=11,
            likes=[{"emoji_id": 1}, None, {}, SimpleNamespace(emoji_id="2")],
            model_extra={"likes": [{"emoji_id": 3}]}, dict=lambda: {"likes": [{"emoji_id": 4}]},
        )
        with patch.object(context, "record_emoji_reaction") as save:
            await context.handle_emoji_like(bot, event)
            bot.get_group_member_info.assert_awaited_once_with(group_id=100, user_id=200, no_cache=False)
            self.assertEqual([c.kwargs["emoji_id"] for c in save.call_args_list], [1, "2"])
            self.assertEqual(save.call_args.kwargs["name"], "小甲")
        event.likes = None
        self.assertEqual(context._notice_emoji_ids(event), [3])
        event.model_extra = {}
        self.assertEqual(context._notice_emoji_ids(event), [4])
        event.likes = []
        self.assertEqual(context._notice_emoji_ids(event), [11])

    async def test_ignores_invalid_and_own_notices_before_member_lookup(self):
        bot = SimpleNamespace(get_group_member_info=AsyncMock())
        for group, user, sender in [(0, 3, 9), ("?", 3, 9), (1, 3, None), (1, 3, 3), (1, 0, 9)]:
            event = SimpleNamespace(group_id=group, user_id=user, self_id=sender, message_id=4, emoji_id=2)
            await handlers.group_context.handle_emoji_like(bot, event)
        bot.get_group_member_info.assert_not_awaited()


class QqFaceTests(unittest.TestCase):
    def test_valid_face_is_removed_from_reply_text(self) -> None:
        text, face_id = qq_faces.split_reply("太棒啦！\n[QQ_FACE:applause]")

        self.assertEqual(text, "太棒啦！")
        self.assertEqual(face_id, "99")

    def test_none_or_unknown_face_only_sends_text(self) -> None:
        for marker in ("none", "unlisted"):
            with self.subTest(marker=marker):
                text, face_id = qq_faces.split_reply(f"认真回答。\n[QQ_FACE:{marker}]")
                self.assertEqual(text, "认真回答。")
                self.assertIsNone(face_id)

    def test_marker_in_body_is_not_treated_as_output_control(self) -> None:
        raw = "格式示例：[QQ_FACE:smile] 是一个字符串。"
        self.assertEqual(qq_faces.split_reply(raw), (raw, None))

    def test_real_world_inline_suffix_and_kaomoji(self) -> None:
        raw = (
            "诶嘿嘿～谢谢！(๑>◡<๑)\n\n"
            "要是真的搞定了大工程，千花必须再给你鼓一次掌！[QQ_FACE:applause]"
        )
        text, face_id = qq_faces.split_reply(raw)

        self.assertNotIn("QQ_FACE", text)
        self.assertIn("(๑>◡<๑)", text)
        self.assertEqual(face_id, "99")

    def test_keeps_normal_parentheses(self) -> None:
        raw = "计算结果是 (1_2)，参见 (第 3 章)。[QQ_FACE:none]"
        self.assertEqual(qq_faces.split_reply(raw), ("计算结果是 (1_2)，参见 (第 3 章)。", None))

    def test_keeps_kaomoji_without_face_marker(self) -> None:
        raw = "太好了！(๑>◡<๑)"
        self.assertEqual(qq_faces.split_reply(raw), (raw, None))

    def test_marker_between_two_beats_is_removed(self) -> None:
        raw = "还站得动呢 [QQ_FACE:watch]\n\n早点睡吧。"
        text, face_id = qq_faces.split_reply(raw)

        self.assertEqual(text, "还站得动呢\n\n早点睡吧。")
        self.assertEqual(face_id, "271")
        self.assertNotIn("QQ_FACE", text)

    def test_marker_only_does_not_leak(self) -> None:
        self.assertEqual(qq_faces.split_reply("[QQ_FACE:smile]"), ("嗯，我在听。", "21"))

    def test_repeated_congratulations_get_fallback_reaction_without_marker(self) -> None:
        reply = "喂喂喂～你怎么还在说‘恭喜恭喜’呀！千花都要以为你在庆祝大事情啦！"
        self.assertEqual(qq_faces.fallback_reaction("恭喜恭喜", reply), "319")
        self.assertIsNone(qq_faces.fallback_reaction("解释一下排序算法", reply))


class QqFaceMemoryTests(unittest.IsolatedAsyncioTestCase):
    async def test_history_keeps_only_answer_text(self) -> None:
        session = "qq_face_test_session"
        previous = config._history.pop(session, None)

        class Event:
            def get_session_id(self) -> str:
                return session

        try:
            with patch.object(handlers.llm, "call_model", new_callable=AsyncMock) as call_model, \
                 patch.object(config, "save_history"):
                call_model.return_value = "恭喜你！\n[QQ_FACE:grin]"
                text, face_id, sticker_query = await handlers._generate_reply(
                    Event(), {}, "我通过了", with_group_context=False, use_persona=False
                )

            self.assertEqual((text, face_id, sticker_query), ("恭喜你！", "182", None))
            self.assertEqual(config._history[session][config.HISTORY_KEY][-1]["content"], "恭喜你！")
        finally:
            config._history.pop(session, None)
            if previous is not None:
                config._history[session] = previous


class QqFaceReactionTests(unittest.IsolatedAsyncioTestCase):
    async def test_group_chat_sends_plain_text_and_reacts_to_user_message(self) -> None:
        class GroupEvent:
            message_id = 12345
            group_id = 100
            user_id = 1

            def get_session_id(self) -> str:
                return "group_100_1"

        bot = SimpleNamespace(call_api=AsyncMock(return_value={"result": True}))
        matcher = SimpleNamespace(send=AsyncMock(), finish=AsyncMock())
        with patch.object(handlers, "GroupMessageEvent", GroupEvent), \
             patch.object(handlers, "_send_thinking", new_callable=AsyncMock), \
             patch.object(handlers, "_generate_reply", new_callable=AsyncMock) as generate:
            generate.return_value = handlers.ChatResult(reply="恭喜你！(๑>◡<๑)", face_id="320")
            await handlers._chat(bot, GroupEvent(), matcher, {}, "我成功了", "用法", use_persona=False)

        sent = matcher.send.await_args
        self.assertEqual(str(sent.args[0]), "恭喜你！(๑>◡<๑)")
        self.assertTrue(sent.kwargs.get("reply_message"))
        bot.call_api.assert_awaited_once_with(
            "set_msg_emoji_like", message_id="12345", emoji_id="320", set=True
        )

    async def test_reacts_to_the_original_group_message(self) -> None:
        class GroupEvent:
            message_id = 9007199254740993

            def get_session_id(self) -> str:
                return "group_100_1"

        bot = SimpleNamespace(call_api=AsyncMock(return_value={"result": True}))
        with patch.object(handlers, "GroupMessageEvent", GroupEvent):
            await handlers._react_to_group_message(bot, GroupEvent(), "320")

        bot.call_api.assert_awaited_once_with(
            "set_msg_emoji_like", message_id="9007199254740993", emoji_id="320", set=True
        )

    async def test_private_message_and_invalid_face_do_not_react(self) -> None:
        class GroupEvent:
            message_id = 12345

        bot = SimpleNamespace(call_api=AsyncMock())
        with patch.object(handlers, "GroupMessageEvent", GroupEvent):
            await handlers._react_to_group_message(bot, object(), "320")
            await handlers._react_to_group_message(bot, GroupEvent(), "999")

        bot.call_api.assert_not_awaited()


class ReactionBeatTests(unittest.TestCase):
    def test_two_short_beats_split(self) -> None:
        self.assertEqual(
            handlers.split_reaction_beats("啊这\n\n这搭配是认真的吗"),
            ["啊这", "这搭配是认真的吗"],
        )
        self.assertEqual(
            handlers.split_reaction_beats("啊这\r\n\r\n这也"),
            ["啊这", "这也"],
        )

    def test_single_newline_list_and_long_text_stay_one(self) -> None:
        single = "啊这\n这搭配是认真的吗"
        listed = "1. 先这样\n\n再那样"
        long = "啊这\n\n" + ("这" * 41)
        triple = "啊这\n\n这也行\n\n哈哈"
        for raw in (single, listed, long, triple, "", "   "):
            with self.subTest(raw=raw):
                self.assertEqual(handlers.split_reaction_beats(raw), [raw])

    def test_only_zy_uses_two_beats(self) -> None:
        class Event:
            group_id = 7

        for persona_id, expected in (("zy", True), ("chika", False), ("kaguya", False)):
            with self.subTest(persona_id=persona_id):
                with patch.object(
                    handlers.persona_store,
                    "active_persona",
                    return_value=SimpleNamespace(id=persona_id),
                ):
                    self.assertEqual(handlers._uses_two_beat_persona(Event()), expected)
        with patch.object(handlers.persona_store, "active_persona", return_value=None):
            self.assertFalse(handlers._uses_two_beat_persona(Event()))


class ReactionBeatSendTests(unittest.IsolatedAsyncioTestCase):
    async def _send(self, *, persona_two_beat: bool, use_persona: bool, reply: str):
        class GroupEvent:
            message_id = 12345
            group_id = 100
            user_id = 1

            def get_session_id(self) -> str:
                return "group_100"

        matcher = SimpleNamespace(send=AsyncMock(), finish=AsyncMock())
        with patch.object(handlers, "GroupMessageEvent", GroupEvent), \
             patch.object(handlers, "_generate_reply", new_callable=AsyncMock) as generate, \
             patch.object(handlers, "_uses_two_beat_persona", return_value=persona_two_beat), \
             patch.object(handlers, "REACTION_BEAT_GAP", 0), \
             patch.object(handlers.contextual_sticker, "maybe_send_contextual_sticker", new_callable=AsyncMock):
            generate.return_value = handlers.ChatResult(reply=reply)
            await handlers._chat(
                SimpleNamespace(call_api=AsyncMock()),
                GroupEvent(),
                matcher,
                {},
                "看这张",
                "用法",
                use_persona=use_persona,
            )
        return matcher.send.await_args_list

    async def test_zy_sends_two_bubbles_and_only_the_first_quotes(self) -> None:
        calls = await self._send(
            persona_two_beat=True,
            use_persona=True,
            reply="啊这\n\n这搭配是认真的吗",
        )
        self.assertEqual(len(calls), 2)
        self.assertEqual(str(calls[0].args[0]), "啊这")
        self.assertTrue(calls[0].kwargs.get("reply_message"))
        self.assertEqual(str(calls[1].args[0]), "这搭配是认真的吗")
        self.assertFalse(calls[1].kwargs.get("reply_message"))

    async def test_chika_and_command_chat_keep_one_bubble(self) -> None:
        reply = "啊这\n\n这搭配是认真的吗"
        for persona_two_beat, use_persona in ((False, True), (True, False)):
            with self.subTest(persona_two_beat=persona_two_beat, use_persona=use_persona):
                calls = await self._send(
                    persona_two_beat=persona_two_beat,
                    use_persona=use_persona,
                    reply=reply,
                )
                self.assertEqual(len(calls), 1)
                self.assertIn("啊这", str(calls[0].args[0]))
                self.assertIn("这搭配是认真的吗", str(calls[0].args[0]))

    async def test_long_reply_splits_and_only_the_first_quotes(self) -> None:
        reply = ("行" * 1500 + "\n") * 3
        calls = await self._send(
            persona_two_beat=False,
            use_persona=False,
            reply=reply,
        )
        self.assertGreater(len(calls), 1)
        self.assertTrue(calls[0].kwargs.get("reply_message"))
        self.assertTrue(all(not call.kwargs.get("reply_message") for call in calls[1:]))
        self.assertEqual("".join(str(call.args[0]) for call in calls), reply)


class CoalesceQuoteTests(unittest.IsolatedAsyncioTestCase):
    async def test_reply_to_later_message_quotes_that_id(self) -> None:
        class GroupEvent:
            message_id = 12345
            group_id = 100
            user_id = 1

            def get_session_id(self) -> str:
                return "group_100_1"

        matcher = SimpleNamespace(send=AsyncMock(), finish=AsyncMock())
        with patch.object(handlers, "GroupMessageEvent", GroupEvent), \
             patch.object(handlers, "_generate_reply", new_callable=AsyncMock) as generate, \
             patch.object(handlers, "_uses_two_beat_persona", return_value=False), \
             patch.object(handlers.contextual_sticker, "maybe_send_contextual_sticker", new_callable=AsyncMock), \
             patch.object(handlers.group_context.group_roster, "diary_name_accounts", return_value=({}, {})):
            generate.return_value = handlers.ChatResult(reply="在的")
            await handlers._chat(
                SimpleNamespace(call_api=AsyncMock()),
                GroupEvent(),
                matcher,
                {},
                "在吗",
                "用法",
                use_persona=False,
                reply_to=SimpleNamespace(message_id=77),
            )
        sent = matcher.send.await_args
        self.assertFalse(sent.kwargs.get("reply_message"))
        self.assertEqual(sent.args[0][0].type, "reply")
        self.assertEqual(str(sent.args[0][0].data["id"]), "77")

    async def test_coalesce_quotes_the_latest_bubble(self) -> None:
        class GroupEvent:
            def __init__(self, message_id: int) -> None:
                self.message_id = message_id
                self.group_id = 100
                self.user_id = 7
                self.self_id = 1
                self.to_me = True

            def get_plaintext(self) -> str:
                return f"t{self.message_id}"

            def get_session_id(self) -> str:
                return "group_100_7"

        leader_sleeping = asyncio.Event()
        release = asyncio.Event()
        seen: dict = {}
        orig_sleep = asyncio.sleep

        async def fake_sleep(_delay: float) -> None:
            leader_sleeping.set()
            await release.wait()

        async def fake_collect(_bot, event, matcher=None, *, attach_images):
            self.assertTrue(attach_images)
            if event.message_id == 2:
                await leader_sleeping.wait()
            return handlers.message_parser.CollectedChat(event.get_plaintext())

        async def fake_chat(_bot, event, _matcher, _model, text, _usage, **kwargs) -> None:
            seen["text"] = text
            seen["event_id"] = event.message_id
            seen["reply_to"] = getattr(kwargs.get("reply_to"), "message_id", None)
            seen["ids"] = list(kwargs.get("message_ids") or [])

        async def finish(*_args, **_kwargs):
            raise FinishedException

        async def both_ready() -> bool:
            for _ in range(100):
                # 检查两条消息是否真的进入同一队列，避免依赖内部键的拼写。
                if len(handlers._bursts) == 1:
                    burst = next(iter(handlers._bursts.values()))
                    if sum(1 for item in burst.items if item.ready and not item.consumed) == 2:
                        return True
                await orig_sleep(0)
            return False

        m1 = SimpleNamespace(finish=AsyncMock(side_effect=finish), send=AsyncMock())
        m2 = SimpleNamespace(finish=AsyncMock(side_effect=finish), send=AsyncMock())
        with patch.object(handlers, "GroupMessageEvent", GroupEvent), \
             patch.object(handlers, "_bursts", {}), \
             patch.object(handlers, "_loop_guard_allows", return_value=True), \
             patch.object(handlers.message_parser, "collect_chat", side_effect=fake_collect), \
             patch.object(handlers.asyncio, "sleep", side_effect=fake_sleep), \
             patch.object(config, "load_chat_model", return_value=None), \
             patch.object(handlers, "_natural_chat_models", return_value=[{"command": "deepseek"}]), \
             patch.object(handlers, "_chat", side_effect=fake_chat), \
             patch.object(config, "CHAT_COALESCE_SECONDS", 0.6):
            first = asyncio.create_task(handlers.handle_chat(SimpleNamespace(), GroupEvent(1), m1))
            await asyncio.wait_for(leader_sleeping.wait(), 2)
            second = asyncio.create_task(handlers.handle_chat(SimpleNamespace(), GroupEvent(2), m2))
            self.assertTrue(await both_ready())
            release.set()
            await asyncio.wait_for(first, 2)
            with self.assertRaises(FinishedException):
                await asyncio.wait_for(second, 2)

        self.assertEqual(seen["text"], "t1\nt2")
        self.assertEqual(seen["event_id"], 1)
        self.assertEqual(seen["reply_to"], 2)
        self.assertEqual(seen["ids"], ["1", "2"])


if __name__ == "__main__":
    unittest.main()
