"""CC 私聊选图的离线权限、候选和发送检查。"""

import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, PrivateMessageEvent
from nonebot.exception import FinishedException

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from scripts.cc_sticker_tool import search_catalog
from src.plugins.ai_chat import cc_sticker, cc_sticker_sandbox, config, contextual_sticker, handlers, message_parser
from tests.test_ai_chat_mentions import group_event


def private_event(text, *, user=101):
    return PrivateMessageEvent.model_validate({
        "time": 0, "self_id": 999, "post_type": "message", "message_type": "private",
        "sub_type": "friend", "message_id": 1, "user_id": user, "font": 0,
        "message": text, "raw_message": text, "sender": {},
    })


class CCStickerTests(unittest.TestCase):
    def test_only_the_configured_owner_can_use_private_trial(self):
        event = private_event("/cc表情 你好")
        with patch.object(cc_sticker, "configured_owner", return_value="101"):
            self.assertTrue(cc_sticker._private_owner(event))
            self.assertFalse(cc_sticker._private_owner(group_event("/cc表情 你好", user=101)))
            self.assertFalse(cc_sticker._private_owner(event.model_copy(update={"user_id": 102})))

    def test_result_must_have_appeared_in_this_turns_search(self):
        output = json.dumps({"subtype": "success", "result": '{"sticker_id":"cat","reply":"喵"}'}).encode()
        with self.assertRaises(ValueError):
            cc_sticker._read_choice(output, {"dog"}, [{"id": "cat"}])
        self.assertEqual(cc_sticker._read_choice(output, {"cat"}, [{"id": "cat"}]), ("cat", "喵"))

    def test_model_relay_rejects_image_inputs(self):
        body = {"messages": [{"role": "user", "content": [{"type": "image"}]}]}
        with self.assertRaises(ValueError):
            cc_sticker_sandbox._validate_model_content(body)

    def test_search_returns_matching_candidates_without_a_random_fallback(self):
        catalog = [
            {"id": "cat", "name": "猫猫捂脸", "description": "害羞道歉", "tags": "猫 道歉"},
            {"id": "dog", "name": "狗狗鼓掌", "description": "高兴庆祝", "tags": "狗 庆祝"},
        ]
        self.assertEqual(search_catalog(catalog, "猫 道歉"), [catalog[0]])
        self.assertEqual(search_catalog(catalog, "下雨"), [])


class CCStickerNaturalChatTests(unittest.IsolatedAsyncioTestCase):
    async def test_group_without_sandbox_other_private_users_and_ordinary_greetings_skip_cc(self):
        with (
            patch.object(cc_sticker, "configured_owner", return_value="101"),
            patch.object(cc_sticker_sandbox, "available", return_value=False),
            patch.object(contextual_sticker, "sticker_tool_catalog") as catalog,
            patch.object(cc_sticker, "_choose", new_callable=AsyncMock) as choose,
        ):
            self.assertIsNone(await cc_sticker.choose_for_chat(group_event("改好了"), "改好了", "恭喜", "庆祝"))
            self.assertIsNone(await cc_sticker.choose_for_chat(private_event("改好了", user=102), "改好了", "恭喜", "庆祝"))
            self.assertIsNone(await cc_sticker.choose_for_chat(private_event("你好"), "你好", "你好呀", None))
            catalog.assert_not_called()
            choose.assert_not_awaited()

    async def test_group_can_only_use_isolated_cc(self):
        event = group_event("改好了", user=102)
        with (
            patch.object(cc_sticker_sandbox, "available", return_value=True),
            patch.object(contextual_sticker, "_enabled", return_value=True),
            patch.object(contextual_sticker, "sticker_tool_catalog", return_value=[{"id": "cat"}]),
            patch.object(cc_sticker, "_choose_isolated", return_value="cat") as isolated,
            patch.object(cc_sticker, "_choose", new_callable=AsyncMock) as private,
        ):
            self.assertEqual(await cc_sticker.choose_for_chat(event, "改好了", "恭喜", "庆祝"), "cat")
            isolated.assert_awaited_once()
            isolated.side_effect = TimeoutError()
            self.assertIsNone(await cc_sticker.choose_for_chat(event, "改好了", "恭喜", "庆祝"))
            private.assert_not_awaited()

    async def test_natural_chat_sends_cc_choice_respects_abstention_and_falls_back_on_timeout(self):
        own_text = "折腾三个小时终于改好了"
        chat_text = f"引用里的上下文\n{own_text}"
        event = private_event(own_text)
        bot = object()
        model = {"command": "grok", "system_prompt": "合成测试人设"}
        for selection, expected in (("cat", "cat"), ("", None), (TimeoutError(), "fallback")):
            with self.subTest(selection=selection):
                matcher = SimpleNamespace(send=AsyncMock(), finish=AsyncMock(side_effect=FinishedException))
                with (
                    patch.multiple(config, CHAT_COALESCE_SECONDS=0, _history={}, save_history=Mock(),
                                   load_chat_model=Mock(return_value="grok")),
                    patch.multiple(handlers, _bursts={}, _session_locks={}, _memory_note_turn=Mock(),
                                   _natural_chat_models=Mock(return_value=[model]),
                                   _memory_injection=Mock(return_value=""), _knowledge_hint=Mock(return_value=""),
                                   _start_thinking_hint=Mock(return_value=None)),
                    patch.object(handlers.health, "record"),
                    patch.object(handlers.group_context, "build_group_context", return_value=""),
                    patch.object(message_parser, "collect_chat", return_value=message_parser.CollectedChat(chat_text)),
                    patch.object(handlers.llm, "call_model", return_value="终于收工啦！\n[STICKER:庆祝]") as chat_model,
                    patch.object(cc_sticker, "configured_owner", return_value="101"),
                    patch.object(contextual_sticker, "outbound_sticker_instruction", return_value=""),
                    patch.object(contextual_sticker, "_enabled", return_value=True),
                    patch.object(contextual_sticker, "sticker_tool_catalog", return_value=[{"id": "cat"}]),
                    patch.object(contextual_sticker, "align_reply_with_sticker", return_value=("终于收工啦！", "fallback")) as align,
                    patch.object(contextual_sticker, "send_chosen_sticker", return_value=True) as send_sticker,
                    patch.object(cc_sticker, "_choose", return_value=(selection, "")) as choose,
                ):
                    if isinstance(selection, TimeoutError):
                        choose.side_effect = selection
                    with self.assertRaises(FinishedException):
                        await handlers.handle_chat(bot, event, matcher)

                self.assertIs(chat_model.await_args.args[0], model)
                self.assertEqual(str(matcher.send.await_args.args[0]), "终于收工啦！")
                self.assertEqual(json.loads(choose.await_args.args[0]), {
                    "user_text": own_text, "reply": "终于收工啦！", "sticker_hint": "庆祝",
                })
                if expected:
                    send_sticker.assert_awaited_once_with(bot, event, expected)
                else:
                    send_sticker.assert_not_awaited()
                self.assertEqual(align.await_count, int(expected == "fallback"))
