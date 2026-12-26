# -*- coding: utf-8 -*-
"""DeepSeek 网页搜索：标记解析、结果整理、对话补一轮（不打真实 API）。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import nonebot
from nonebot.adapters.onebot.v11 import Adapter

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.ai_chat import config, handlers, llm, web_results


DEEPSEEK = {
    "command": "deepseek",
    "label": "DeepSeek",
    "base_url": "https://api.deepseek.com",
    "api_key": "sk-test",
    "model": "deepseek-flash",
}


class WebSearchHelperTests(unittest.TestCase):
    def test_native_answer_matches_the_requested_article_and_preserves_its_citation(self):
        requested = "https://example.invalid/watch?v=first&p=2"
        other = "https://example.invalid/watch?v=other&p=2"
        same = "https://example.invalid/watch?p=2&v=first#position"
        refs = [{"url": other}]
        call = {"type": "web_search_call"}
        part = {"type": "output_text", "text": "合成网页", "annotations": refs}
        response = {"output": [call, {"type": "message", "content": [part]}]}
        self.assertIsNone(web_results.native_result(response, requested))
        refs.extend({"url": f"https://example.invalid/{n}"} for n in range(4))
        refs.append({"url": same})
        self.assertIn(same, web_results.native_result(response, requested))
        call["status"] = "failed"
        self.assertIsNone(web_results.native_result(response, requested))

    def test_invalid_or_empty_results_are_not_evidence(self):
        for payload in (None, {}, {"output": [None]}, {"output": [{"type": "web_search_call"},
                {"type": "message", "content": [{"type": "output_text", "text": " ",
                 "annotations": [{"url": "https://example.invalid"}]}]}]}):
            self.assertIsNone(web_results.native_result(payload, None))
        search = llm.format_search_results([{}, {"title": ["bad"]}, {"url": "bad"}], query="测试")
        self.assertFalse(web_results.web_has_result(search))
        for payload in ({"content": {"message": "错误"}}, {"data": {"content": []}}):
            result = web_results.format_fetch_result(payload, url="https://example.invalid")
            self.assertFalse(web_results.web_has_result(result))

    def test_fetch_never_truncates_the_target_or_accepts_a_broken_url(self):
        for url in ("https:///path", "https://example.invalid:abc/test", "https://name:pwd@example.invalid",
                    "https://example.invalid/" + "a" * 379 + "?v=x"):
            with self.subTest(url=url[:37]):
                self.assertIsNone(llm.split_fetch_marker("[FETCH:" + url + "]")[1])

    def test_scrub_tool_echo_removes_only_the_record(self) -> None:
        self.assertEqual(
            handlers._scrub_tool_echo("得主是某某。\n（查过：旧问题 → 旧结论）"),
            "得主是某某。",
        )
        self.assertEqual(
            handlers._scrub_tool_echo("答案(读过: https://a.example → 结论)"),
            "答案",
        )
        self.assertIn("不要复述", llm.SEARCH_INSTRUCTION)

    def test_only_official_deepseek_supports_search(self) -> None:
        self.assertTrue(llm.supports_web_search(DEEPSEEK))
        self.assertFalse(llm.supports_web_search({
            **DEEPSEEK, "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        }))
        self.assertFalse(llm.supports_web_search({**DEEPSEEK, "api_key": ""}))
        with patch.object(config, "WEB_SEARCH_ENABLED", False):
            self.assertFalse(llm.supports_web_search(DEEPSEEK))

    def test_split_search_marker(self) -> None:
        text, query = llm.split_search_marker("我查一下\n[SEARCH:2026 诺贝尔文学奖]")
        self.assertEqual(text, "我查一下")
        self.assertEqual(query, "2026 诺贝尔文学奖")
        self.assertIsNone(llm.split_search_marker("认真回答。[SEARCH:none]")[1])
        mid = "格式：[SEARCH:foo] 只是示例。"
        self.assertEqual(llm.split_search_marker(mid), (mid, None))

    def test_format_search_results(self) -> None:
        text = llm.format_search_results(
            [
                {
                    "title": "某新闻",
                    "url": "https://example.com/n",
                    "summary": "摘要正文",
                    "site_name": "例站",
                    "date": "2026-10-27T00:00:00+00:00",
                }
            ],
            query="今天新闻",
        )
        self.assertIn("某新闻", text)
        self.assertIn("摘要正文", text)
        self.assertIn("https://example.com/n", text)
        self.assertIn("不要说不能联网", text)

    def test_outbound_split_keeps_search_and_other_markers(self) -> None:
        text, face_id, sticker, search, thought, fetch, plugin = handlers._split_outbound_reply(
            "[SEARCH:今天天气 北京][QQ_FACE:none]"
        )
        self.assertEqual(text, "")
        self.assertIsNone(face_id)
        self.assertIsNone(sticker)
        self.assertEqual(search, "今天天气 北京")
        self.assertIsNone(thought)
        self.assertIsNone(fetch)
        self.assertIsNone(plugin)

    def test_split_fetch_marker(self) -> None:
        text, url = llm.split_fetch_marker("我打开看看\n[FETCH:https://example.com/a]")
        self.assertEqual(text, "我打开看看")
        self.assertEqual(url, "https://example.com/a")
        self.assertIsNone(llm.split_fetch_marker("认真回答。[FETCH:none]")[1])
        self.assertIsNone(llm.split_fetch_marker("[FETCH:javascript:alert(1)]")[1])
        mid = "格式：[FETCH:https://example.com] 只是示例。"
        self.assertEqual(llm.split_fetch_marker(mid), (mid, None))

    def test_outbound_split_keeps_fetch(self) -> None:
        text, face_id, sticker, search, thought, fetch, plugin = handlers._split_outbound_reply(
            "看这一页\n[FETCH:https://example.com/n][THINK:先读原文]"
        )
        self.assertEqual(text, "看这一页")
        self.assertEqual(fetch, "https://example.com/n")
        self.assertEqual(thought, "先读原文")
        self.assertIsNone(search)
        self.assertIsNone(plugin)

    def test_gemini_borrows_deepseek_for_web_tools(self) -> None:
        gemini = {
            "command": "gemini",
            "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
            "api_key": "g-test",
            "model": "gemini-3.8-flash",
        }
        with patch.object(config, "_MODELS", [gemini, DEEPSEEK]):
            self.assertEqual(handlers._web_tool_models(gemini), [gemini, DEEPSEEK])
            self.assertEqual(handlers._web_tool_models(DEEPSEEK), [DEEPSEEK])


class WebSearchCallTests(unittest.IsolatedAsyncioTestCase):
    async def test_native_search_requires_real_tool_output_and_citations(self) -> None:
        grok = {"command": "grok", "base_url": "http://127.0.0.1:18787/v1", "model": "test-grok", "api_key": "test"}
        post_url = grok["base_url"] + "/responses"
        request = httpx.Request("POST", post_url)
        article = "https://www.iana.org/domains/reserved"
        message = {"type": "message", "content": [
            {"type": "output_text", "text": "IANA 资料", "annotations": [{"url": article}]},
        ]}
        responses = [
            httpx.Response(200, request=request, json={"output": [message]}),
            httpx.Response(200, request=request, json={"output": [{"type": "web_search_call"}, message]}),
            httpx.Response(200, request=request, json={"output": [{"type": "web_search_call"}, message]}),
        ]
        with patch.object(llm, "_post_json", new=AsyncMock(side_effect=responses)) as post:
            self.assertIsNone(await llm.native_web_answer(grok, "搜索示例", timeout=5))
            answer = await llm.native_web_answer(grok, "搜索示例", timeout=5)
            self.assertIn(article, answer)
            self.assertIsNone(await llm.native_web_answer(
                grok, "读指定页", timeout=5, source_url="https://www.iana.org/other"
            ))
        self.assertEqual(post.await_args_list[0].args[0], post_url)
        self.assertEqual(post.await_args_list[0].args[1]["tools"], [{"type": "web_search"}])

    async def test_search_web_reads_results_without_logging_key(self) -> None:
        original = httpx.AsyncClient
        payload = {
            "results": [
                {
                    "title": "标题",
                    "url": "https://example.com",
                    "summary": "长摘要",
                    "snippet": "短",
                    "site_name": "站",
                    "date": None,
                }
            ]
        }

        def handler(request: httpx.Request) -> httpx.Response:
            self.assertTrue(str(request.url).endswith("/v1/tools/search"))
            self.assertNotIn("sk-test", request.content.decode("utf-8"))
            return httpx.Response(200, json=payload, request=request)

        with patch.object(
            llm.httpx, "AsyncClient",
            side_effect=lambda **kwargs: original(
                transport=httpx.MockTransport(handler), **kwargs
            ),
        ):
            text = await llm.search_web(DEEPSEEK, "今天新闻", ori_question="今天有什么新闻")
        self.assertIn("标题", text)
        self.assertIn("长摘要", text)

    async def test_generate_reply_searches_then_answers(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        history_path = Path(folder.name) / "chat_history.json"
        calls = []
        think_flags = []

        async def fake_model(model: dict, messages: list, **kwargs) -> str:
            calls.append(messages)
            think_flags.append(kwargs.get("thinking"))
            if len(calls) == 1:
                return "[SEARCH:2026 诺贝尔文学奖]"
            return "得主是某某。（查过：旧的 → 不该出现）[QQ_FACE:none]"

        class Event:
            def get_session_id(self) -> str:
                return "search_session"

        with patch.object(config, "_history", {}), \
             patch.object(config, "_HISTORY_FILE", history_path), \
             patch.object(handlers, "_session_locks", {}), \
             patch.object(handlers.health, "record"), \
             patch.object(handlers.llm, "call_model", side_effect=fake_model), \
             patch.object(handlers.llm, "search_web", new_callable=AsyncMock) as search, \
             patch.object(config, "save_history"):
            search.return_value = "网页搜索「2026 诺贝尔文学奖」结果：\n1. 某新闻"
            text, face_id, sticker = await handlers._generate_reply(
                Event(), DEEPSEEK, "今年诺奖文学是谁",
                with_group_context=False, use_persona=False,
            )
            saved = config._history["search_session"][config.HISTORY_KEY][-1]["content"]

        self.assertEqual(text, "得主是某某。")
        self.assertIsNone(face_id)
        self.assertIsNone(sticker)
        self.assertEqual(len(calls), 2)
        self.assertEqual(think_flags, [True, False])
        search.assert_awaited_once()
        second = calls[1]
        self.assertEqual(second[-2]["content"], "[SEARCH:2026 诺贝尔文学奖]")
        self.assertIn("网页搜索", second[-1]["content"])
        self.assertTrue(any(llm.SEARCH_INSTRUCTION[:12] in str(m.get("content", "")) for m in calls[0] if m.get("role") == "system"))
        self.assertTrue(saved.startswith("得主是某某。"))
        self.assertIn("查过：2026 诺贝尔文学奖", saved)
        self.assertNotIn("查过", text)
        self.assertNotIn("旧的", text)
        self.assertNotIn("旧的", saved)

    async def test_generate_reply_fetches_then_answers(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        history_path = Path(folder.name) / "chat_history.json"
        calls = []

        async def fake_model(model: dict, messages: list, **_kwargs) -> str:
            calls.append(messages)
            if len(calls) == 1:
                return "[FETCH:https://example.com/n]"
            return "页面里写了结论。"

        class Event:
            def get_session_id(self) -> str:
                return "fetch_session"

        with patch.object(config, "_history", {}), \
             patch.object(config, "_HISTORY_FILE", history_path), \
             patch.object(handlers, "_session_locks", {}), \
             patch.object(handlers.health, "record"), \
             patch.object(handlers.llm, "call_model", side_effect=fake_model), \
             patch.object(handlers.llm, "fetch_url", new_callable=AsyncMock) as fetch, \
             patch.object(config, "save_history"):
            fetch.return_value = "网页抓取「https://example.com/n」：\n正文"
            text, face_id, sticker = await handlers._generate_reply(
                Event(), DEEPSEEK, "打开这个链接",
                with_group_context=False, use_persona=False,
            )

        self.assertEqual(text, "页面里写了结论。")
        self.assertEqual(len(calls), 2)
        fetch.assert_awaited_once()
        self.assertEqual(calls[1][-2]["content"], "[FETCH:https://example.com/n]")


if __name__ == "__main__":
    unittest.main()
