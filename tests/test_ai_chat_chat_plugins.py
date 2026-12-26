# -*- coding: utf-8 -*-
"""手动插件退出聊天工具表：提示词、旧标记纠正和实际客户端隔离。"""
from __future__ import annotations

import copy
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import AsyncMock, patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.bot_core import debug_trace
from src.plugins.ai_chat import chat_plugins, config, handlers

MODEL = {"command": "deepseek", "label": "测试模型", "base_url": "https://example.test",
         "api_key": "test-key", "model": "deepseek-flash"}
CLIENTS = {
    "translate": "src.plugins.translate.client.fetch_card",
    "weather": "src.plugins.weather.client.fetch_weather",
    "exchange": "src.plugins.exchange_rate.client.fetch_card",
    "gold": "src.plugins.gold_price.client.fetch_card",
    "oil": "src.plugins.oil_price.client.fetch_card",
    "holiday": "src.plugins.holiday.calendar.format_card",
    "history": "src.plugins.today_history.client.fetch_history",
    "hot": "src.plugins.hot_search.client.fetch_card",
    "answer": "src.plugins.answer_book.book.pick_answer",
}


class Event:
    def __init__(self, session="test-session"):
        self.session = session

    def get_session_id(self):
        return self.session


class PluginMarkerTests(unittest.TestCase):
    def test_old_markers_remain_parseable_but_are_not_executable(self):
        for name in CLIENTS:
            with self.subTest(name=name):
                body, call = chat_plugins.split_plugin_marker(f"处理一下。\n[PLUGIN:{name} 参数]")
                self.assertEqual(body, "处理一下。")
                self.assertEqual(call, (name, "参数"))
        self.assertIsNone(chat_plugins.split_plugin_marker("[PLUGIN:none]")[1])
        sample = "格式是 [PLUGIN:weather 北京] 这样。"
        self.assertEqual(chat_plugins.split_plugin_marker(sample), (sample, None))

    def test_outbound_split_keeps_other_markers(self):
        body, face, sticker, search, thought, fetch, plugin = handlers._split_outbound_reply(
            "[PLUGIN:translate 中文 Hello][STICKER:开心][QQ_FACE:none]"
        )
        self.assertEqual(body, "")
        self.assertIsNone(face)
        self.assertEqual(sticker, "开心")
        self.assertEqual(plugin, ("translate", "中文 Hello"))
        self.assertNotIn("PLUGIN", chat_plugins.scrub_plugin_markers("好了[PLUGIN:translate Hello]"))


class PluginChatTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        temp = self.stack.enter_context(tempfile.TemporaryDirectory())
        self.history = {}
        self.stack.enter_context(patch.object(config, "_history", self.history))
        self.stack.enter_context(patch.object(config, "_HISTORY_FILE", Path(temp) / "history.json"))
        self.stack.enter_context(patch.object(config, "STICKER_REPLY_ENABLED", True))
        self.stack.enter_context(patch.object(handlers, "_session_locks", {}))
        self.stack.enter_context(patch.object(handlers, "_last_thoughts", {}))
        self.stack.enter_context(patch.object(handlers.health, "record"))
        self.stack.enter_context(patch.object(handlers, "_memory_injection", return_value=""))
        self.stack.enter_context(patch.object(handlers, "_knowledge_hint", return_value=""))
        self.save = self.stack.enter_context(patch.object(config, "save_history"))
        self.memory = self.stack.enter_context(patch.object(handlers, "_memory_note_turn"))
        self.choose = self.stack.enter_context(patch.object(handlers.cc_sticker, "choose_for_chat",
                                                          new_callable=AsyncMock, return_value=None))
        self.align = self.stack.enter_context(patch.object(handlers.contextual_sticker, "align_reply_with_sticker",
            new_callable=AsyncMock, side_effect=lambda model, reply, **kwargs: (reply, None)))
        self.clients = {name: self.stack.enter_context(patch(target, new=AsyncMock()))
                        for name, target in CLIENTS.items()}

    async def asyncTearDown(self):
        for name, client in self.clients.items():
            with self.subTest(client=name):
                client.assert_not_called()

    async def generate(self, replies, text="翻译Hello", session="test-session", **kwargs):
        calls = []
        async def model(_model, messages, **_kwargs):
            calls.append(copy.deepcopy(messages))
            return replies[len(calls) - 1]
        with patch.object(handlers.llm, "call_model", side_effect=model) as call:
            result = await handlers._generate_reply(Event(session), MODEL, text,
                with_group_context=False, **kwargs)
        return result, calls, call

    async def test_direct_translation_uses_one_model_round(self):
        result, calls, _ = await self.generate(["你好。"])
        self.assertEqual(result.reply, "你好。")
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.history["test-session"][config.HISTORY_KEY][-1]["content"], "你好。")

    async def test_chat_prompt_omits_manual_plugin_catalog_and_keeps_search_and_stickers(self):
        with patch.object(handlers, "_web_tool_models", return_value=[MODEL]), \
             patch.object(handlers.llm, "supports_web_search", return_value=True):
            _, calls, _ = await self.generate(["你好。"], text="你好")
        rules = "\n".join(m["content"] for m in calls[0] if m["role"] == "system")
        self.assertNotIn("[PLUGIN:", rules)
        self.assertIn("[SEARCH:", rules)
        self.assertIn("[STICKER:", rules)

    async def test_all_retired_markers_get_one_correction_without_a_plugin_call(self):
        for name in CLIENTS:
            with self.subTest(name=name):
                result, calls, call = await self.generate(
                    [f"我来处理。[PLUGIN:{name} 参数]", "这是按原问题给出的回答。"],
                    text="帮我处理这句", session="retired-" + name,
                )
                self.assertEqual(call.await_count, 2)
                self.assertEqual(result.reply, "这是按原问题给出的回答。")
                self.assertIn("本轮没有执行该插件", calls[1][-1]["content"])
                saved = self.history["retired-" + name][config.HISTORY_KEY][-1]["content"]
                self.assertNotIn("用过", saved)
                self.assertNotIn("PLUGIN", saved)

    async def test_old_configuration_cannot_reenable_automatic_plugins(self):
        self.history["old-history"] = {config.HISTORY_KEY: [
            {"role": "assistant", "content": "之前的回答（用过：translate 中文 Hello）"},
        ]}
        with patch.object(config, "CHAT_PLUGINS_ENABLED", True):
            result, calls, _ = await self.generate(
                ["[PLUGIN:translate 中文 Hello]", "你好。"], session="old-history",
            )
        self.assertEqual(result.reply, "你好。")
        self.assertEqual(len(calls), 2)
        self.assertNotIn("[PLUGIN:", calls[1][-1]["content"])

    async def test_retired_weather_request_can_use_existing_web_search(self):
        web_result = "网页搜索结果：测试天气来源，今日北京晴，20度。"
        with patch.object(handlers, "_web_tool_models", return_value=[MODEL]), \
             patch.object(handlers.llm, "supports_web_search", return_value=True), \
             patch.object(handlers, "_try_web_tool", new_callable=AsyncMock, return_value=web_result) as search:
            result, calls, _ = await self.generate([
                "[PLUGIN:weather 北京]", "[SEARCH:北京 今日天气]", "查到今天北京晴，20度。",
            ], text="北京今天什么天气", session="weather-search")
        self.assertEqual(result.reply, "查到今天北京晴，20度。")
        search.assert_awaited_once()
        self.assertIn(web_result, calls[2][-1]["content"])
        saved = self.history["weather-search"][config.HISTORY_KEY][-1]["content"]
        self.assertIn("查过", saved)
        self.assertNotIn("用过", saved)

    async def test_repeated_legacy_marker_stops_and_does_not_save_a_placeholder(self):
        previous = [{"role": "user", "content": "之前的话"}, {"role": "assistant", "content": "之前的回答"}]
        self.history["repeated"] = {config.HISTORY_KEY: previous.copy()}
        handlers._last_thoughts["repeated"] = "旧角色想法"
        record = debug_trace.Trace("ai_chat")
        token = debug_trace._active.set(record)
        try:
            result, calls, call = await self.generate([
                "我翻一下。[PLUGIN:translate Hello]", "稍等。[PLUGIN:translate Hello]",
            ], session="repeated", cc_sticker_text="翻译Hello")
        finally:
            debug_trace._active.reset(token)
        self.assertEqual(call.await_count, 2)
        self.assertEqual(result.reply, "这次没能完成翻译，稍后再试。")
        self.assertEqual(self.history["repeated"][config.HISTORY_KEY], previous)
        self.assertNotIn("repeated", handlers._last_thoughts)
        self.save.assert_not_called()
        self.memory.assert_not_called()
        self.choose.assert_not_awaited()
        self.align.assert_not_awaited()
        self.assertFalse(record.stages["plugin.redirect"])
        self.assertIsNone(result.sticker_query)
        self.assertIsNone(result.face_id)

    async def test_unknown_plugin_name_never_opens_an_extra_capability(self):
        result, calls, _ = await self.generate([
            "[PLUGIN:unknown 参数]", "我需要更具体的信息才能回答。",
        ], session="unknown")
        self.assertEqual(len(calls), 2)
        self.assertEqual(result.reply, "我需要更具体的信息才能回答。")

    async def test_explicit_model_command_does_not_redirect_or_inject_chat_rules(self):
        result, calls, call = await self.generate(
            ["[PLUGIN:translate Hello]"], use_persona=False, session="command",
        )
        self.assertEqual(call.await_count, 1)
        self.assertEqual(result.reply, "嗯，我在听。")
        self.assertFalse(any(chat_plugins.CHAT_GUIDANCE in str(m.get("content", "")) for m in calls[0]))


if __name__ == "__main__":
    unittest.main()
