# -*- coding: utf-8 -*-
"""接口思考模式与独立的 /think 角色想法（不打真实 API）。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import nonebot
from nonebot.adapters.onebot.v11 import Adapter
from nonebot.exception import FinishedException

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.ai_chat import config, handlers, llm, message_parser


DEEPSEEK = {
    "command": "deepseek",
    "label": "DeepSeek",
    "base_url": "https://api.deepseek.com",
    "api_key": "sk-test",
    "model": "deepseek-flash",
}

GEMINI = {
    "command": "gemini",
    "label": "Gemini",
    "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
    "api_key": "sk-test",
    "model": "gemini-3.6-flash",
}


class _MatcherRecorder:
    def __init__(self) -> None:
        self.calls = []

    async def send(self, message, **kwargs) -> None:
        self.calls.append((message, kwargs))

    async def finish(self, message=None, **kwargs) -> None:
        if message is not None:
            self.calls.append((message, kwargs))
        raise FinishedException()


class FormatThoughtTests(unittest.TestCase):
    def test_empty_thought_is_blank(self) -> None:
        self.assertEqual(llm.one_line_thought(""), "")
        self.assertEqual(llm.one_line_thought("   "), "")

    def test_keeps_one_persona_sentence(self) -> None:
        shown = llm.one_line_thought("这人问得好幼稚哦。然后再分析散射原理。")
        self.assertEqual(shown, "这人问得好幼稚哦")

    def test_truncates_long_thought(self) -> None:
        shown = llm.one_line_thought("啊" * 50, max_chars=10)
        self.assertTrue(shown.endswith("…"))
        self.assertLessEqual(len(shown), 10 + 1)

    def test_preserves_word_spacing(self) -> None:
        self.assertEqual(llm.one_line_thought("这句 hello   world 又来了"), "这句 hello world 又来了")

    def test_split_think_marker(self) -> None:
        body, thought = llm.split_think_marker("哈？[THINK:这人问得好幼稚哦]")
        self.assertEqual(body, "哈？")
        self.assertEqual(thought, "这人问得好幼稚哦")
        self.assertEqual(llm.split_think_marker("哈？[THINK:none]")[1], None)

    def test_split_think_marker_accepts_fullwidth_brackets(self) -> None:
        body, thought = llm.split_think_marker("来啦［THINK：又来打招呼］")
        self.assertEqual(body, "来啦")
        self.assertEqual(thought, "又来打招呼")
        body, thought = llm.split_think_marker("在【THINK:这人丢了个helo】")
        self.assertEqual(body, "在")
        self.assertEqual(thought, "这人丢了个helo")
        self.assertNotIn("THINK", llm.scrub_think_markers("来啦［THINK：又来打招呼］"))

    def test_split_think_marker_in_the_middle(self) -> None:
        body, thought = llm.split_think_marker(
            "——_——[THINK:这人发个1干什么]这是在喊口号?"
        )
        self.assertEqual(body, "——_——这是在喊口号?")
        self.assertEqual(thought, "这人发个1干什么")


class CallModelThinkingTests(unittest.IsolatedAsyncioTestCase):
    async def _post(self, model: dict, *, thinking: bool, payload: dict, body: dict, effort: str | None = None):
        original = httpx.AsyncClient
        captured = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured["json"] = json.loads(request.content.decode("utf-8"))
            self.assertNotIn("sk-test", request.content.decode("utf-8"))
            return httpx.Response(200, json=body, request=request)

        with patch.object(
            llm.httpx, "AsyncClient",
            side_effect=lambda **kwargs: original(
                transport=httpx.MockTransport(handler), **kwargs
            ),
        ):
            reply = await llm.call_model(
                model, [{"role": "user", "content": "hi"}], thinking=thinking, effort=effort,
            )
        self.assertEqual(captured["json"]["model"], model["model"])
        for key, value in payload.items():
            self.assertEqual(captured["json"].get(key), value)
        return reply, captured["json"]

    async def test_default_disables_thinking_on_deepseek(self) -> None:
        reply, body = await self._post(
            DEEPSEEK,
            thinking=False,
            payload={"thinking": {"type": "disabled"}, "temperature": config.TEMPERATURE},
            body={"choices": [{"message": {"content": "闲聊"}}]},
        )
        self.assertEqual(reply.content, "闲聊")
        self.assertEqual(reply.reasoning, "")
        self.assertNotIn("reasoning_effort", body)
        self.assertNotIn("max_tokens", body)

    async def test_thinking_reads_reasoning_content(self) -> None:
        reply, body = await self._post(
            DEEPSEEK,
            thinking=True,
            payload={
                "thinking": {"type": "enabled"},
                "reasoning_effort": "high",
                "max_tokens": config.THINKING_MAX_TOKENS,
            },
            body={"choices": [{"message": {
                "content": "因为白天。",
                "reasoning_content": "太阳把空气分子散射了。",
            }}]},
        )
        self.assertEqual(reply.content, "因为白天。")
        self.assertEqual(reply.reasoning, "太阳把空气分子散射了。")
        self.assertNotIn("temperature", body)

    async def test_gemini_does_not_send_thinking_field(self) -> None:
        _reply, body = await self._post(
            GEMINI,
            thinking=True,
            payload={"temperature": config.TEMPERATURE},
            body={"choices": [{"message": {"content": "ok"}}]},
        )
        self.assertNotIn("thinking", body)
        self.assertFalse(llm.supports_thinking(GEMINI))

    async def test_low_effort_uses_smaller_cap(self) -> None:
        _reply, body = await self._post(
            DEEPSEEK,
            thinking=True,
            effort="low",
            payload={
                "thinking": {"type": "enabled"},
                "reasoning_effort": "low",
                "max_tokens": config.THINKING_LOW_MAX_TOKENS,
            },
            body={"choices": [{"message": {"content": "在"}}]},
        )
        self.assertNotIn("temperature", body)
        self.assertEqual(config.thinking_effort_for("你好"), "low")
        self.assertEqual(config.thinking_effort_for("在吗"), "low")
        self.assertEqual(config.thinking_effort_for("这是番吗"), "low")
        self.assertEqual(config.thinking_effort_for("啊" * 60), "low")
        self.assertEqual(
            config.thinking_effort_for("帮我写一个排序算法并说明复杂度"),
            config.THINKING_EFFORT,
        )
        self.assertEqual(
            config.thinking_effort_for("详细分析这段代码为什么会错"),
            config.THINKING_EFFORT,
        )


class DefaultChatModelTests(unittest.IsolatedAsyncioTestCase):
    async def test_summary_promotes_first_available_model_and_keeps_remaining_order(self) -> None:
        missing = dict(DEEPSEEK, command="missing", api_key="")
        with patch.object(config, "_MODELS", [missing, GEMINI, DEEPSEEK]), \
             patch.object(config, "DEFAULT_MODEL", "missing"), \
             patch.object(config, "DEFAULT_MODEL_FALLBACKS", ("deepseek", "deepseek", "gemini")), \
             patch.object(llm, "call_model", AsyncMock(return_value=" 摘要 ")) as call:
            self.assertEqual(await handlers._memory_summarize("测试"), "摘要")
            call.assert_awaited_once_with(
                DEEPSEEK, [{"role": "user", "content": "测试"}],
                thinking=False, effort="low", fallbacks=[GEMINI],
            )

    async def test_no_default_model_skips_summary_and_ends_voice_and_think(self) -> None:
        collected = message_parser.CollectedChat("你好")
        with patch.object(config, "_MODELS", []), \
             patch.object(message_parser, "collect_chat", AsyncMock(return_value=collected)), \
             patch.object(handlers, "cute_reply", return_value="配置错误") as error, \
             patch.object(llm, "call_model", AsyncMock()) as call:
            self.assertIsNone(await handlers._memory_summarize("测试"))
            for handler in (handlers.handle_voice, handlers.handle_think):
                with self.subTest(handler=handler.__name__):
                    matcher = _MatcherRecorder()
                    with self.assertRaises(FinishedException):
                        await handler(object(), object(), matcher, args=None)
                    self.assertEqual(matcher.calls, [("配置错误", {})])
                    self.assertIn(f"默认模型 /{config.DEFAULT_MODEL}", error.call_args.args[0])
            call.assert_not_awaited()


class GenerateReplyThinkingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        # 关闭可能请求真实模型的旁路。
        for item in (
            patch.object(handlers, "_memory_note_turn"),
            patch.object(handlers, "_memory_injection", return_value=""),
            patch.object(config, "STICKER_REPLY_ENABLED", False),
            patch.object(handlers, "_last_thoughts", {}),
        ):
            item.start()
            self.addCleanup(item.stop)

    async def test_default_thinking_follows_config(self) -> None:
        seen = []

        async def fake_model(model: dict, messages: list, *, thinking: bool = False, **_kwargs) -> llm.ModelReply:
            seen.append(thinking)
            return llm.ModelReply(content="闲聊")

        class Event:
            def get_session_id(self) -> str:
                return "think_default_session"

        with patch.object(config, "_history", {}), \
             patch.object(handlers, "_session_locks", {}), \
             patch.object(handlers.health, "record"), \
             patch.object(handlers.llm, "call_model", side_effect=fake_model), \
             patch.object(config, "save_history"), \
             patch.object(config, "THINKING_DEFAULT", True):
            await handlers._generate_reply(
                Event(), DEEPSEEK, "你好",
                with_group_context=False, use_persona=False,
            )
        self.assertEqual(seen, [True])

    async def test_persona_idle_keeps_thinking_by_default(self) -> None:
        seen = []

        async def fake_model(model: dict, messages: list, *, thinking: bool = False, **_kwargs) -> llm.ModelReply:
            seen.append(thinking)
            return llm.ModelReply(content="嗯")

        class Event:
            def get_session_id(self) -> str:
                return "think_idle_session"

        with patch.object(config, "_history", {}), \
             patch.object(handlers, "_session_locks", {}), \
             patch.object(handlers.health, "record"), \
             patch.object(handlers.llm, "call_model", side_effect=fake_model), \
             patch.object(config, "save_history"), \
             patch.object(config, "load_persona", return_value="人设"), \
             patch.object(config, "SLANG_INJECT", False), \
             patch.object(config, "THINKING_DEFAULT", True), \
             patch.object(config, "THINKING_SKIP_IDLE", False):
            await handlers._generate_reply(
                Event(), DEEPSEEK, "哈哈",
                with_group_context=False, use_persona=True,
            )
        self.assertEqual(seen, [True])

    async def test_persona_idle_can_still_skip_when_enabled(self) -> None:
        seen = []

        async def fake_model(model: dict, messages: list, *, thinking: bool = False, **_kwargs) -> llm.ModelReply:
            seen.append(thinking)
            return llm.ModelReply(content="嗯")

        class Event:
            def get_session_id(self) -> str:
                return "think_idle_skip_session"

        with patch.object(config, "_history", {}), \
             patch.object(handlers, "_session_locks", {}), \
             patch.object(handlers.health, "record"), \
             patch.object(handlers.llm, "call_model", side_effect=fake_model), \
             patch.object(config, "save_history"), \
             patch.object(config, "load_persona", return_value="人设"), \
             patch.object(config, "SLANG_INJECT", False), \
             patch.object(config, "THINKING_DEFAULT", True), \
             patch.object(config, "THINKING_SKIP_IDLE", True):
            await handlers._generate_reply(
                Event(), DEEPSEEK, "哈哈",
                with_group_context=False, use_persona=True,
            )
        self.assertEqual(seen, [False])

    async def test_thinking_flag_reaches_call_model_and_stays_out_of_history(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        history_path = Path(folder.name) / "chat_history.json"
        seen = []

        async def fake_model(model: dict, messages: list, *, thinking: bool = False, **_kwargs) -> llm.ModelReply:
            seen.append(thinking)
            return llm.ModelReply(content="答案", reasoning="推理步骤")

        class Event:
            def get_session_id(self) -> str:
                return "think_session"

        with patch.object(config, "_history", {}), \
             patch.object(config, "_HISTORY_FILE", history_path), \
             patch.object(handlers, "_session_locks", {}), \
             patch.object(handlers.health, "record"), \
             patch.object(handlers.llm, "call_model", side_effect=fake_model), \
             patch.object(config, "save_history"):
            result = await handlers._generate_reply(
                Event(), DEEPSEEK, "天空为什么是蓝的",
                with_group_context=False, use_persona=False, thinking=True,
            )
            saved = config._history["think_session"][config.HISTORY_KEY]

        self.assertEqual(result.reply, "答案")
        self.assertEqual(result.thought, "")
        self.assertEqual(seen, [True])
        self.assertEqual(saved[-1]["content"], "答案")
        self.assertNotIn("推理步骤", json.dumps(saved, ensure_ascii=False))

    async def test_chat_sends_persona_thought_before_answer(self) -> None:
        matcher = _MatcherRecorder()
        event = SimpleNamespace(user_id=101, get_session_id=lambda: "show_thought")

        async def fake_gen(*_args, **_kwargs):
            return handlers.ChatResult(reply="因为散射。", thought="这题正好会")

        with patch.object(handlers, "_generate_reply", side_effect=fake_gen), \
             patch.object(handlers.contextual_sticker, "maybe_send_contextual_sticker", new_callable=AsyncMock), \
             self.assertRaises(FinishedException):
            await handlers._chat(
                object(), event, matcher, DEEPSEEK, "为什么蓝",
                "用法", use_persona=False, thinking=True, show_thought=True,
            )

        texts = [call[0] for call in matcher.calls]
        # 回复瞬间完成，延迟提示被取消，不会发「思考中」。
        self.assertNotIn(config.THINKING_MESSAGE, [str(t) for t in texts])
        self.assertEqual(texts[0], "这题正好会")
        self.assertIn("因为散射。", str(texts[1]))

    async def test_default_chat_does_not_show_persona_thought(self) -> None:
        matcher = _MatcherRecorder()
        event = SimpleNamespace(user_id=101, get_session_id=lambda: "hide_thought")

        async def fake_gen(*_args, **kwargs):
            self.assertFalse(kwargs.get("thinking"))
            return handlers.ChatResult(reply="嗨", thought="不该发出去")

        with patch.object(handlers, "_generate_reply", side_effect=fake_gen), \
             patch.object(handlers.contextual_sticker, "maybe_send_contextual_sticker", new_callable=AsyncMock), \
             self.assertRaises(FinishedException):
            await handlers._chat(
                object(), event, matcher, DEEPSEEK, "你好",
                "用法", use_persona=False,
            )

        texts = [str(call[0]) for call in matcher.calls]
        self.assertFalse(any("不该发出去" in text or "想：" in text for text in texts))
        self.assertTrue(any("嗨" in text for text in texts))

    async def test_persona_marker_is_stored_not_shown_in_history(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        history_path = Path(folder.name) / "chat_history.json"
        session = "persona_think_session"
        handlers._last_thoughts.pop(session, None)

        class Event:
            def get_session_id(self) -> str:
                return session

        async def fake_model(model: dict, messages: list, **_kwargs) -> str:
            blobs = [str(m.get("content", "")) for m in messages if m.get("role") == "system"]
            self.assertTrue(any("[THINK:" in blob for blob in blobs))
            return "哈？那当然是散射啊[THINK:这人问得好幼稚哦][QQ_FACE:none]"

        with patch.object(config, "_history", {}), \
             patch.object(config, "_HISTORY_FILE", history_path), \
             patch.object(handlers, "_session_locks", {}), \
             patch.object(handlers.health, "record"), \
             patch.object(handlers.llm, "call_model", side_effect=fake_model), \
             patch.object(config, "load_persona", return_value="人设"), \
             patch.object(config, "SLANG_INJECT", False), \
             patch.object(config, "save_history"):
            result = await handlers._generate_reply(
                Event(), DEEPSEEK, "天空为什么是蓝的",
                with_group_context=False, use_persona=True,
            )
            saved = config._history[session][config.HISTORY_KEY][-1]["content"]

        self.assertEqual(result.reply, "哈？那当然是散射啊")
        self.assertEqual(result.thought, "这人问得好幼稚哦")
        self.assertEqual(handlers._last_thoughts[session], "这人问得好幼稚哦")
        self.assertEqual(saved, "哈？那当然是散射啊")
        self.assertNotIn("THINK", saved)

    async def test_persona_without_marker_clears_cached_thought_and_ignores_api_reasoning(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        history_path = Path(folder.name) / "chat_history.json"
        session = "persona_think_fallback"
        handlers._last_thoughts[session] = "这是更早一轮的想法"

        class Event:
            def get_session_id(self) -> str:
                return session

        async def fake_model(model: dict, messages: list, **_kwargs) -> llm.ModelReply:
            return llm.ModelReply(
                content="——_——, ——_——......这是在喊口号?",
                reasoning="The user sent 1 again. Decide how to reply.",
            )

        with patch.object(config, "_history", {}), \
             patch.object(config, "_HISTORY_FILE", history_path), \
             patch.object(handlers, "_session_locks", {}), \
             patch.object(handlers.health, "record"), \
             patch.object(handlers.llm, "call_model", side_effect=fake_model), \
             patch.object(config, "load_persona", return_value="人设"), \
             patch.object(config, "SLANG_INJECT", False), \
             patch.object(config, "save_history"):
            result = await handlers._generate_reply(
                Event(), DEEPSEEK, "1",
                with_group_context=False, use_persona=True,
            )

        self.assertEqual(result.reply, "——_——, ——_——......这是在喊口号?")
        self.assertNotIn(session, handlers._last_thoughts)
        self.assertEqual(result.thought, "")
        matcher = _MatcherRecorder()
        with patch.object(message_parser, "collect_chat", AsyncMock(return_value=message_parser.CollectedChat(""))):
            with self.assertRaises(FinishedException):
                await handlers.handle_think(object(), Event(), matcher, args=None)
        self.assertEqual(matcher.calls[0][0], "上一句没有记下想法。")

    async def test_short_greeting_keeps_thinking_and_stores_marker(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        history_path = Path(folder.name) / "chat_history.json"
        session = "short_greeting_think"
        handlers._last_thoughts.pop(session, None)
        captured: dict = {}

        class Event:
            def get_session_id(self) -> str:
                return session

        async def fake_model(model: dict, messages: list, **kwargs):
            captured["thinking"] = kwargs.get("thinking")
            return llm.ModelReply(
                content="来啦［THINK：又丢一个helo过来］",
                reasoning="用户只是在打招呼。",
            )

        with patch.object(config, "_history", {}), \
             patch.object(config, "_HISTORY_FILE", history_path), \
             patch.object(handlers, "_session_locks", {}), \
             patch.object(handlers.health, "record"), \
             patch.object(handlers.llm, "call_model", side_effect=fake_model), \
             patch.object(config, "load_persona", return_value="人设"), \
             patch.object(config, "SLANG_INJECT", False), \
             patch.object(config, "save_history"):
            result = await handlers._generate_reply(
                Event(), DEEPSEEK, "helo",
                with_group_context=False, use_persona=True,
            )

        self.assertTrue(captured["thinking"])
        self.assertEqual(result.reply, "来啦")
        self.assertEqual(handlers._last_thoughts[session], "又丢一个helo过来")
        self.assertNotIn("THINK", result.reply)

    async def test_think_question_ignores_marker_inside_api_reasoning(self) -> None:
        session = "thought_in_reasoning"
        matcher = _MatcherRecorder()
        event = SimpleNamespace(user_id=101, get_session_id=lambda: session)
        response = llm.ModelReply(content="来啦", reasoning="模拟内部推理。[THINK:藏在推理里的想法]")

        with patch.object(config, "_history", {}), \
             patch.object(handlers, "_session_locks", {}), \
             patch.object(handlers.health, "record"), \
             patch.object(handlers, "_get_default_model", return_value=DEEPSEEK), \
             patch.object(handlers.llm, "call_model", AsyncMock(return_value=response)) as model, \
             patch.object(message_parser, "collect_chat", AsyncMock(return_value=message_parser.CollectedChat("helo"))), \
             patch.object(config, "load_persona", return_value="人设"), \
             patch.object(config, "SLANG_INJECT", False), \
             patch.object(config, "save_history"), \
             self.assertRaises(FinishedException):
            await handlers.handle_think(object(), event, matcher, args=None)

        model.assert_awaited_once()
        self.assertTrue(model.await_args.kwargs["thinking"])
        self.assertEqual([str(message) for message, _ in matcher.calls], ["来啦"])
        self.assertNotIn(session, handlers._last_thoughts)

    async def test_bare_think_shows_last_persona_line(self) -> None:
        matcher = _MatcherRecorder()
        session = "peek_think"
        handlers._last_thoughts[session] = "这人问得好幼稚哦"

        class Event:
            def get_session_id(self) -> str:
                return session

        with patch.object(
            handlers.message_parser,
            "collect_chat",
            new_callable=AsyncMock,
            return_value=message_parser.CollectedChat(text="", images=[]),
        ), patch.object(handlers.llm, "call_model", new_callable=AsyncMock) as call_model, \
             self.assertRaises(FinishedException):
            await handlers.handle_think(object(), Event(), matcher, args=None)

        call_model.assert_not_awaited()
        self.assertEqual(matcher.calls[0][0], "这人问得好幼稚哦")

    async def test_bare_think_without_last_line(self) -> None:
        matcher = _MatcherRecorder()
        session = "peek_think_empty"
        handlers._last_thoughts.pop(session, None)

        class Event:
            def get_session_id(self) -> str:
                return session

        with patch.object(
            handlers.message_parser,
            "collect_chat",
            new_callable=AsyncMock,
            return_value=message_parser.CollectedChat(text="", images=[]),
        ), patch.object(handlers.llm, "call_model", new_callable=AsyncMock) as call_model, \
             self.assertRaises(FinishedException):
            await handlers.handle_think(object(), Event(), matcher, args=None)

        call_model.assert_not_awaited()
        self.assertEqual(matcher.calls[0][0], "上一句没有记下想法。")


class HistoryAndPromptTests(unittest.IsolatedAsyncioTestCase):
    def _patches(self, history_path: Path):
        return (
            patch.object(config, "_history", {}),
            patch.object(config, "_HISTORY_FILE", history_path),
            patch.object(handlers, "_session_locks", {}),
            patch.object(handlers.health, "record"),
            patch.object(config, "save_history"),
            patch.object(handlers, "_memory_note_turn"),
        )

    async def test_network_failure_is_not_stored(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        session = "fail_session"

        async def fake_model(model: dict, messages: list, **_kwargs) -> str:
            return config.LLM_NETWORK_FAIL_REPLY

        class Event:
            def get_session_id(self) -> str:
                return session

        patches = self._patches(Path(folder.name) / "chat_history.json")
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        with patch.object(handlers.llm, "call_model", side_effect=fake_model):
            result = await handlers._generate_reply(
                Event(), DEEPSEEK, "在吗", with_group_context=False, use_persona=False
            )
        self.assertEqual(result.reply, config.LLM_NETWORK_FAIL_REPLY)
        self.assertEqual(config._history[session].get(config.HISTORY_KEY, []), [])

    async def test_saved_history_is_clipped_but_this_turn_is_full(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        seen = []
        long = "转" * 900

        async def fake_model(model: dict, messages: list, **_kwargs) -> str:
            seen.append(messages[-1]["content"])
            return "短回复"

        class Event:
            def get_session_id(self) -> str:
                return "clip_session"

        patches = self._patches(Path(folder.name) / "chat_history.json")
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        with patch.object(handlers.llm, "call_model", side_effect=fake_model), \
             patch.object(config, "HISTORY_MESSAGE_MAX_CHARS", 800):
            await handlers._generate_reply(
                Event(), DEEPSEEK, long, with_group_context=False, use_persona=False
            )
        saved = config._history["clip_session"][config.HISTORY_KEY][0]["content"]
        self.assertEqual(seen[0], long)
        self.assertLess(len(saved), len(long))
        self.assertTrue(saved.endswith("…（后面省略）"))

    async def test_stable_prompt_comes_before_volatile_hints(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        seen = []

        async def fake_model(model: dict, messages: list, **_kwargs) -> str:
            seen.append(messages)
            return "好"

        class Event:
            def get_session_id(self) -> str:
                return "order_session"

        patches = self._patches(Path(folder.name) / "chat_history.json")
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        with patch.object(handlers.llm, "call_model", side_effect=fake_model), \
             patch.object(config, "load_persona", return_value="人设正文"), \
             patch.object(config, "SLANG_INJECT", True), \
             patch.object(config, "load_slang_for_query", return_value="梗条目"), \
             patch.object(handlers, "_knowledge_hint", return_value="本群记下的"), \
             patch.object(handlers, "_memory_injection", return_value="话题摘要"):
            await handlers._generate_reply(
                Event(), DEEPSEEK, "在吗", with_group_context=False, use_persona=True
            )
        system = [m.get("content") for m in seen[0] if m.get("role") == "system"]
        user = [m.get("content") for m in seen[0] if m.get("role") == "user"][-1]
        self.assertEqual(system[0], "人设正文")
        self.assertLess(system.index("人设正文"), system.index("话题摘要"))
        self.assertNotIn("梗条目", "\n".join(system))
        self.assertNotIn("本群记下的", "\n".join(system))
        self.assertTrue(user.startswith("在吗"))
        self.assertLess(user.index("在吗"), user.index("梗条目"))
        self.assertLess(user.index("梗条目"), user.index("本群记下的"))


class ImageBudgetTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_three_images_are_described(self) -> None:
        from src.plugins.ai_chat import message_parser

        segs = [{"type": "image", "data": {"url": str(i)}} for i in range(5)]

        async def fake_describe(_bot, seg):
            return "图" + seg["data"]["url"]

        vision = AsyncMock(side_effect=fake_describe)
        with patch.object(message_parser.vision, "describe_image", vision), \
             patch.object(config, "VISION_MAX_IMAGES_PER_TURN", 3):
            text, _forward = await message_parser._flatten_segments(object(), segs, 0)
        self.assertEqual(vision.await_count, 3)
        self.assertEqual(text.count("未识别"), 2)
        self.assertIn("[图片：图0]", text)


if __name__ == "__main__":
    unittest.main()
