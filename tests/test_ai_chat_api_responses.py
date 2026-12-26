"""模型网关异常和搜索续答。只用模拟响应，测试过程中没有可用的线上模型。"""

import time
import unittest
from unittest.mock import AsyncMock, patch

import httpx
import nonebot
from nonebot.adapters.onebot.v11 import Adapter

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init(_env_file=None)
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.ai_chat import llm, model_turn


def model(name):
    return dict(command=name, label=name, model=name, base_url="https://example.invalid/v1", api_key="placeholder")


def response(content, **fields):
    return httpx.Response(200, json={"choices": [{"message": {"content": content, **fields}}]})


class ModelResponseTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.main = model("first")
        self.backup = model("backup")
        self.post = self.enterContext(patch.object(llm, "_post_json", AsyncMock()))

    def parse(self, reply, thinking=False):
        return llm._parse_chat_reply(
            reply, self.main, use_thinking=thinking, started=time.monotonic(), usage_kind="test",
        )

    def test_reasoning_is_not_a_visible_reply(self):
        for value in ("", "   ", None, [{"type": "reasoning", "text": "internal"}]):
            with self.subTest(value=value):
                reply = self.parse(response(value, reasoning_content="internal"), thinking=True)
                self.assertTrue(llm.is_unavailable(reply))
                self.assertNotIn("internal", reply.content)
        for raw in (None, "  ", llm.ModelReply("", reasoning="internal")):
            self.assertTrue(llm.is_unavailable(raw))

    def test_structured_content_uses_only_text_blocks(self):
        reply = self.parse(response([
            {"type": "reasoning", "text": "internal"},
            {"type": "text", "text": "Hello "},
            {"type": "image_url", "image_url": "hidden"},
            {"type": "output_text", "text": "world!"},
        ]))
        self.assertEqual(reply.content, "Hello world!")
        self.assertFalse(reply.failed)
        for malformed in ([], {}, [{"text": {"error": "private"}}], [{"type": "text", "text": 3}]):
            self.assertTrue(self.parse(response(malformed)).failed)

    async def test_empty_response_uses_only_the_supplied_fallback(self):
        self.post.side_effect = [response(" ", reasoning_content="internal"), response("可用回复")]
        reply = await llm.call_model(self.main, [], fallbacks=[self.backup])
        self.assertEqual(reply.content, "可用回复")
        self.assertEqual(self.post.await_count, 2)

    async def test_search_followup_continues_with_the_model_that_requested_it(self):
        self.post.side_effect = [httpx.Response(503), response("[SEARCH:公告]"), response("下一步")]
        tool = AsyncMock(return_value="网页搜索「公告」结果：\n已取得测试数据")
        with patch.object(llm, "supports_web_search", return_value=True):
            answer = await model_turn.run(
                self.main, [{"role": "user", "content": "查公告"}], "查公告", thinking=False,
                effort_override=None, fallbacks=[self.backup], tool_models=[model("tool")],
                run_tool=tool, use_persona=False, image_question=None,
            )
        self.assertEqual(answer.reply, "下一步")
        tool.assert_awaited_once()
        self.assertEqual([call.args[1]["model"] for call in self.post.await_args_list],
                         ["first", "backup", "backup"])

    async def test_duplicate_fallback_never_sends_an_extra_request(self):
        self.post.return_value = httpx.Response(503)
        reply = await llm.call_model(self.main, [], fallbacks=[
            self.main, self.backup, self.backup.copy(), model("last"), self.main.copy(),
        ])
        self.assertTrue(reply.failed)
        self.assertEqual([call.args[1]["model"] for call in self.post.await_args_list], ["first", "backup", "last"])

    async def test_bad_endpoint_and_body_do_not_reveal_raw_error_text(self):
        for bad in (httpx.InvalidURL("private_endpoint"), httpx.Response(200, text="private_body")):
            self.post.side_effect = [bad]
            reply = await llm.call_model(self.main, [], fallbacks=[])
            self.assertTrue(reply.failed)
            self.assertNotIn("private", reply.content)
        self.assertEqual(self.post.await_count, 2)

    async def test_non_numeric_usage_fields_are_not_logged(self):
        self.post.return_value = httpx.Response(200, json={
            "usage": {"completion_tokens": "private", "prompt_cache_hit_tokens": {"private": 1}},
            "choices": [{"message": {"content": "正常回答"}}],
        })
        with patch.object(llm.logger, "info") as info:
            reply = await llm.call_model(self.main, [])
        self.assertEqual(reply.content, "正常回答")
        self.assertNotIn("private", str(info.call_args_list))
