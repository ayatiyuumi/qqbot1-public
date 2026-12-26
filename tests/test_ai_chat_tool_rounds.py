"""通过回复入口核对工具调用顺序与历史边界，全程使用合成的模型、消息和网页。"""

import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import call, patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter


def setUpModule():
    global config, handlers
    # 导入插件会初始化聊天历史和模型清单。使用空库，并让插件跳过本地清单。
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
        from src.plugins.ai_chat import config, handlers


QUESTION = "查一下公告并打开原文"
URL = "https://example.invalid/news"
SEARCH = "[SEARCH:公告]"
FETCH = f"[FETCH:{URL}]"
SEARCH_RESULT = "网页搜索「公告」结果：\n公告标题\n仅供本轮参考的搜索详情"
FETCH_RESULT = f"网页抓取「{URL}」：\n原文摘要\n仅供本轮参考的全文"


class ToolRoundTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.model = {"command": "primary"}
        self.fallbacks = [{"command": "backup"}]
        self.tools = [{"command": "web"}]
        self.history = {"session": {config.HISTORY_KEY: [
            {"role": "user", "content": "旧问题"},
            {"role": "assistant", "content": "旧回答"},
        ]}}
        self.before = deepcopy(self.history)
        self.requests = []
        self.enterContext(patch.multiple(config, _history=self.history, _MODELS=[], MAX_HISTORY=10,
                                         HISTORY_MESSAGE_MAX_CHARS=800))
        self.enterContext(patch.object(config, "thinking_effort_for", return_value="low"))
        self.save = self.enterContext(patch.object(config, "save_history"))
        self.health = self.enterContext(patch.object(handlers.health, "record"))
        self.enterContext(patch.object(handlers, "_session_locks", {}))
        self.enterContext(patch.object(handlers, "_web_tool_models", return_value=self.tools))
        self.tool = self.enterContext(patch.object(handlers, "_try_web_tool"))
        llm = handlers.llm
        self.enterContext(patch.object(llm, "supports_reasoning_effort", return_value=False))
        self.enterContext(patch.object(llm, "supports_web_search", return_value=True))
        self.enterContext(patch.object(llm, "supports_web_fetch", return_value=True))
        self.enterContext(patch.object(llm, "search_web", side_effect=AssertionError("绕过了工具入口")))
        self.enterContext(patch.object(llm, "fetch_url", side_effect=AssertionError("绕过了工具入口")))
        self.search = call(self.tools, llm.supports_web_search, llm.search_web, "公告", ori_question=QUESTION)
        self.fetch = call(self.tools, llm.supports_web_fetch, llm.fetch_url, URL)

    async def generate(self, *answers):
        replies = iter(answers)

        async def model_reply(model, messages, **options):
            self.assertEqual(model, self.model)
            # 同一份消息列表会继续追加工具结果，保留每次调用当时的内容。
            self.requests.append((deepcopy(messages), options))
            return next(replies)

        event = SimpleNamespace(get_session_id=lambda: "session")
        with patch.object(handlers.llm, "call_model", side_effect=model_reply):
            return await handlers._generate_reply(
                event, self.model, QUESTION, with_group_context=False, use_persona=False,
                thinking=True, model_fallbacks=self.fallbacks,
            )

    def assert_saved_answer(self, answer):
        self.save.assert_called_once_with()
        self.assertEqual(self.history["session"][config.HISTORY_KEY], [
            *self.before["session"][config.HISTORY_KEY],
            {"role": "user", "content": QUESTION},
            {"role": "assistant", "content": answer},
        ])

    async def test_combined_markers_search_before_fetch_and_keep_only_summaries(self):
        self.tool.side_effect = [SEARCH_RESULT, FETCH_RESULT]
        result = await self.generate("我先查查" + FETCH + SEARCH, "结论。" + SEARCH + FETCH)

        self.assertEqual(self.tool.await_args_list, [self.search, self.fetch])
        (first, _), (second, _) = self.requests
        self.assertEqual(first[-1], {"role": "user", "content": QUESTION})
        self.assertEqual(second, first + [
            {"role": "assistant", "content": SEARCH},
            {"role": "system", "content": SEARCH_RESULT},
            {"role": "assistant", "content": FETCH},
            {"role": "system", "content": FETCH_RESULT},
        ])
        self.assertEqual(result.reply, "结论。")
        self.assert_saved_answer(f"结论。\n（查过：公告 → 公告标题）\n（读过：{URL} → 原文摘要）")

    async def test_separate_rounds_only_think_and_allow_fallbacks_on_first_call(self):
        self.tool.side_effect = [SEARCH_RESULT, FETCH_RESULT]
        result = await self.generate(SEARCH, "[SEARCH:换个词]" + FETCH, "答复。")

        self.assertEqual(self.tool.await_args_list, [self.search, self.fetch])
        self.assertEqual([messages[-1]["content"] for messages, _ in self.requests],
                         [QUESTION, SEARCH_RESULT, FETCH_RESULT])
        self.assertEqual([(opts["thinking"], opts["fallbacks"], opts["effort"]) for _, opts in self.requests],
                         [(True, self.fallbacks, "low"), (False, None, "low"), (False, None, "low")])
        self.assertEqual(result.reply, "答复。")
        self.assert_saved_answer(f"答复。\n（查过：公告 → 公告标题）\n（读过：{URL} → 原文摘要）")

    async def test_no_result_still_allows_an_answer_but_does_not_repeat_search(self):
        self.tool.return_value = "网页搜索失败，未获得结果。"
        result = await self.generate(SEARCH, "暂时无法核实。" + SEARCH)

        self.assertEqual(self.tool.await_args_list, [self.search])
        self.assertEqual(self.requests[1][0][-1], {"role": "system", "content": self.tool.return_value})
        self.assertEqual(result.reply, "暂时无法核实。")
        self.assert_saved_answer("暂时无法核实。\n（查过：公告 → 没有可用结果）")

    async def test_failed_followup_or_only_repeated_markers_leave_history_untouched(self):
        self.tool.return_value = SEARCH_RESULT
        for followup, expected in (
            (config.LLM_NETWORK_FAIL_REPLY, config.LLM_NETWORK_FAIL_REPLY),
            (config.LLM_SERVER_FAIL_REPLY, config.LLM_SERVER_FAIL_REPLY),
            (handlers.llm.ModelReply("接口返回异常", failed=True), "接口返回异常"),
            (SEARCH, "嗯，我在听。"),
        ):
            with self.subTest(followup=followup):
                self.tool.reset_mock()
                result = await self.generate(SEARCH, followup)
                self.assertEqual(self.tool.await_args_list, [self.search])
                self.assertEqual(result.reply, expected)
                self.assertEqual(self.history, self.before)
                self.save.assert_not_called()

    async def test_failed_reply_does_not_trigger_tools_or_delivery_stickers(self):
        self.tool.return_value = "不应读取"
        failed = handlers.llm.ModelReply("请求失败" + SEARCH + FETCH, failed=True)
        result = await self.generate(failed, "不应继续请求")
        self.tool.assert_not_awaited()
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(result.reply, "请求失败")
        self.assertEqual(self.history, self.before)
        self.save.assert_not_called()
        with patch.object(handlers.contextual_sticker, "maybe_send_contextual_sticker") as sticker:
            await handlers._send_reply_sticker(object(), object(), result, QUESTION)
        sticker.assert_not_awaited()

    async def test_failed_summary_does_not_replace_topic_with_error_text(self):
        failed = handlers.llm.ModelReply("暂时无法处理这条请求", failed=True)
        with (
            patch.object(handlers, "_default_chat_models", return_value=[self.model]),
            patch.object(handlers.llm, "call_model", return_value=failed),
        ):
            self.assertIsNone(await handlers._memory_summarize("合成对话"))

    async def test_search_exception_stops_fetch_and_records_failure_without_saving(self):
        error = RuntimeError("模拟搜索异常")
        self.tool.side_effect = error
        with self.assertRaises(RuntimeError) as raised:
            await self.generate(SEARCH + FETCH)

        self.assertIs(raised.exception, error)
        self.assertEqual(self.tool.await_args_list, [self.search])
        self.assertEqual(len(self.requests), 1)
        self.health.assert_called_once()
        self.assertEqual(self.health.call_args.args, ("ai_chat", "model"))
        self.assertIs(self.health.call_args.kwargs["ok"], False)
        self.assertIs(self.health.call_args.kwargs["error"], error)
        self.assertEqual(self.history, self.before)
        self.save.assert_not_called()


if __name__ == "__main__":
    unittest.main()
