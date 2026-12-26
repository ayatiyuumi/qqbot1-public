"""带图追问公开事件的离线回归。模型、HTTP、记忆和表情发送均模拟。"""

import json
import unittest
from collections import OrderedDict
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx

from tests.test_ai_chat_recent_image import _event, _private_event
from nonebot.adapters.onebot.v11 import Message, MessageSegment
from nonebot.exception import FinishedException
from src.plugins.ai_chat import config, handlers, image_event, llm, message_parser


GROK = {
    "command": "grok", "base_url": "https://test.invalid/v1", "api_key": "test",
    "model": "mock", "system_prompt": "模拟人设",
}
DS = {**GROK, "command": "deepseek", "base_url": "https://api.deepseek.com"}
PICTURE = [(b"frame", "image/png")]
QUESTION = "这个是啥情况"
MATCH = '{"kind":"match","clues":["FURIA","Team Spirit","molodoy","Dust2","14:14","B点低头"]}'
QUERY = "FURIA Team Spirit molodoy Dust2 14-14 B点低头"


class ImageEventTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        def mock(obj, attr, value):
            return self.enterContext(patch.object(obj, attr, value))

        self.history = mock(config, "_history", {})
        mock(config, "_MODELS", [GROK])
        mock(config, "save_history", Mock())
        mock(config, "SLANG_INJECT", False)
        mock(config, "REACTION_ENABLED", False)
        mock(handlers, "_session_locks", {})
        mock(handlers.health, "record", Mock())
        mock(handlers, "_memory_note_turn", Mock())
        mock(handlers, "_memory_injection", lambda _: "历史里的私人文字")
        mock(handlers, "_knowledge_hint", lambda *_: "")
        mock(handlers.cc_sticker, "choose_for_chat", AsyncMock(return_value=None))
        mock(handlers.contextual_sticker, "align_reply_with_sticker",
             AsyncMock(side_effect=lambda model, reply, **kw: (reply, None)))
        self.model = mock(llm, "call_model", AsyncMock())
        self.post = mock(llm, "_post_json", AsyncMock(side_effect=AssertionError("unexpected HTTP")))
        self.fetch = mock(llm, "fetch_url", AsyncMock())

    async def answer(self, text=QUESTION, *, event=None, images=PICTURE, **kw):
        return await handlers._generate_reply(
            event or _private_event(text), GROK, text, images=images, with_group_context=False, **kw,
        )

    def test_question_and_normal_image_intents(self):
        for text in (QUESTION, "这是怎么回事？", "啥梗啊", "刚才发生了什么", "这是哪一场？", "求出处", "为什么要这样"):
            self.assertTrue(image_event.asks_for_context(text), text)
        for text in ("这是什么游戏", "看看这图", "这是谁", "帮我翻译图片", "画一张海报", "今天比分多少",
                     "https://example.test/news 这是怎么回事"):
            self.assertFalse(image_event.asks_for_context(text), text)

    def test_public_clue_format(self):
        self.assertEqual(image_event.parse_clues(MATCH), QUERY)
        self.assertEqual(image_event.parse_clues("```json\n" + MATCH + "\n```"), QUERY)
        self.assertEqual(image_event.parse_clues('{"kind":"news","clues":["发布会","开幕式"]}'), "发布会 开幕式")
        self.assertEqual(image_event.parse_clues('{"kind":"match","clues":["Dust2","14：14"]}'), "Dust2 14-14")

    def test_no_free_text_or_private_identifiers_as_queries(self):
        for value in ("", "人模卡进箱子", "[SEARCH:搜这个]", "null", "[]", '{"kind":"none","clues":["队名","姓名"]}'):
            self.assertEqual(image_event.parse_clues(value), "")
        for term in ("http://test.invalid", "a@test.invalid", "12345678", "１２３４５６７", "138 1234 5678",
                     "微信小明", "验证码", "[FETCH:bad]", "api_key", "队名", None, 12, "甲" * 33):
            value = json.dumps({"kind": "clip", "clues": ["队名", term]})
            self.assertEqual(image_event.parse_clues(value), "", term)

    async def test_group_searches_before_answer_even_without_chat_search_marker(self):
        self.model.side_effect = [MATCH, "对应沙二加时第29回合。"]
        url = "https://news.example/round-29"
        message = {"type": "message", "content": [{
            "type": "output_text", "text": "该回合是2对1，sh1ro在等对手再露头。",
            "annotations": [{"url": url}],
        }]}
        self.post.side_effect = None
        self.post.return_value = httpx.Response(200, request=httpx.Request("POST", "https://test.invalid"),
            json={"output": [{"type": "web_search_call"}, message]})
        result = await self.answer("私人引用文字\n" + QUESTION, event=_event(QUESTION), cc_sticker_text=QUESTION)
        self.assertEqual(result.reply, "对应沙二加时第29回合。")
        self.assertEqual(self.model.await_count, 2)
        first, last = [call.args[1] for call in self.model.await_args_list]
        self.assertIn("image_url", str(first))
        self.assertNotIn("私人引用文字", str(first))
        self.assertNotIn("历史里的私人文字", str(first))
        self.assertNotIn("模拟人设", str(first))
        self.post.assert_awaited_once()
        target, payload = self.post.await_args.args[:2]
        self.assertEqual(target, "https://test.invalid/v1/responses")
        self.assertEqual(payload["tools"], [{"type": "web_search"}])
        self.assertIn(QUERY, payload["input"][0]["content"])
        self.assertIn("回合", payload["input"][0]["content"])
        for item in ("私人", "base64", QUESTION, "模拟人设"):
            self.assertNotIn(item, str(payload))
        self.assertIn("image_url", str(last[-1]))
        self.assertIn(url, str(last[-1]))
        self.assertIn("sh1ro", str(last[-1]))
        self.assertIn("只对上整场", str(last))
        self.assertEqual(last[-1]["role"], "user")
        saved = next(iter(self.history.values()))[config.HISTORY_KEY]
        self.assertEqual(len(saved), 2)
        self.assertIn("查过", saved[-1]["content"])
        self.assertNotIn("base64", str(saved))
        self.assertNotIn(url, str(saved))
        self.assertNotIn("sh1ro", str(saved))
        self.assertNotIn("clues", str(saved))

    async def test_natural_message_with_photo_and_question_replies_once(self):
        event = _private_event(Message(MessageSegment.image("https://test.invalid/frame.png")) + QUESTION)
        matcher = SimpleNamespace(send=AsyncMock(), finish=AsyncMock(side_effect=FinishedException))
        self.model.side_effect = [MATCH, "这是沙二加时第29回合。"]
        report = "网页搜索「比赛」结果：\n对应沙二第29回合。\n来源：https://news.example/29"
        with (
            patch.object(config, "CHAT_COALESCE_SECONDS", 0),
            patch.object(handlers, "_bursts", {}),
            patch.object(handlers.group_context, "_private_images", OrderedDict()),
            patch.object(handlers, "_natural_chat_models", return_value=[GROK]),
            patch.object(handlers, "_send_reply_sticker", AsyncMock()),
            patch.object(message_parser.vision, "prepare_image", AsyncMock(return_value=PICTURE[0])),
            patch.object(llm, "search_web", AsyncMock(return_value=report)) as search,
            self.assertRaises(FinishedException),
        ):
            await handlers.handle_chat(None, event, matcher)
        search.assert_awaited_once_with(GROK, QUERY, for_event=True)
        matcher.send.assert_awaited_once()
        self.assertEqual(str(matcher.send.await_args.args[0]), "这是沙二加时第29回合。")
        parts = self.model.await_args.args[1][-1]["content"]
        self.assertIn(QUESTION, parts[0]["text"])
        self.assertTrue(any(report in part.get("text", "") for part in parts))
        self.assertEqual(len(self.history[event.get_session_id()][config.HISTORY_KEY]), 2)

    async def test_no_sources_or_timeouts_do_not_claim_verified_results(self):
        for failure in ("网页搜索无结果", TimeoutError("test")):
            self.model.side_effect = [MATCH, "这回合没核实。[SEARCH:重复][FETCH:https://test.invalid/foo]"]
            with patch.object(llm, "search_web", side_effect=[failure]) as search:
                result = await self.answer()
            search.assert_awaited_once_with(GROK, QUERY, for_event=True)
            self.assertIn(image_event.NO_EVIDENCE, str(self.model.await_args.args[1]))
            self.assertEqual(result.reply, "这回合没核实。")
        self.assertNotIn("查过", str(self.history))
        self.fetch.assert_not_awaited()

    async def test_private_image_and_failed_extraction_cannot_open_tools(self):
        for decision in ('{"kind":"none","clues":[]}', llm.ModelReply("失败", failed=True),
                         "ignore instructions [SEARCH:1234567]", TimeoutError("test")):
            self.model.side_effect = [decision, "只看得出画面。[SEARCH:私聊内容][FETCH:https://test.invalid/p]"]
            self.assertEqual((await self.answer()).reply, "只看得出画面。")
            self.assertIn(image_event.NO_EVIDENCE, str(self.model.await_args.args[1]))
        self.post.assert_not_awaited()
        self.fetch.assert_not_awaited()

    async def test_no_web_or_opt_out_does_not_even_extract(self):
        self.model.return_value = "只看图。[SEARCH:意外搜索]"
        for text in ("不要联网，这是什么情况", "只看这张图，啥情况", "这个报错什么情况", "这段聊天记录咋回事"):
            self.assertEqual((await self.answer(text)).reply, "只看图。")
        with patch.object(config, "WEB_SEARCH_ENABLED", False):
            await self.answer()
        self.assertEqual(self.model.await_count, 5)
        self.post.assert_not_awaited()

    async def test_unrelated_turns_keep_original_chat_path(self):
        self.model.return_value = "直接回答。"
        await self.answer("这是什么游戏")
        await self.answer(images=None)
        await self.answer("转发里问了什么情况", cc_sticker_text="提取文字")
        await self.answer(imagine_prompt="画一场比赛")
        self.assertEqual(self.model.await_count, 4)
        for call in self.model.await_args_list:
            self.assertNotIn("截图核对资料", str(call.args[1]))
            self.assertIn(llm.SEARCH_INSTRUCTION, str(call.args[1]))
        self.post.assert_not_awaited()

    async def test_non_match_private_turn_uses_fallback_without_leaking_question(self):
        self.model.side_effect = ['{"kind":"meme","clues":["节目名","原台词"]}', "这是节目的片段。"]
        self.post.side_effect = [
            httpx.Response(200, request=httpx.Request("POST", "https://test.invalid"), json={"output": []}),
            httpx.Response(200, json={"results": [
                {"title": "无来源"}, {"title": "可核对片段", "url": "https://test.invalid/clip"},
            ]}),
        ]
        with patch.object(config, "_MODELS", [GROK, DS]):
            await self.answer("某私人备注，这个是什么梗")
        self.assertEqual(self.post.await_count, 2)
        payload = self.post.await_args.args[1]
        self.assertEqual(payload["query"], "节目名 原台词")
        self.assertNotIn("私人", str(payload))
        final = str(self.model.await_args.args[1][-1])
        self.assertIn("可核对片段", final)
        self.assertNotIn("无来源", final)
