# AI 提示回归：核对“深度思考中...”的原文、随机小回应及私聊中不引用原消息的参数。
# 同文件还检查清除记忆的目标范围；测试断言针对合成会话，不需要调用真实模型。
import unittest
from collections import deque
import time

import nonebot
from nonebot.adapters.onebot.v11 import Adapter


try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.ai_chat import config, group_context, handlers


class _MatcherRecorder:
    def __init__(self) -> None:
        self.calls = []

    async def send(self, message, **kwargs) -> None:
        self.calls.append((message, kwargs))


class AiChatThinkingTests(unittest.IsolatedAsyncioTestCase):
    async def test_private_chat_preserves_thinking_message_and_reply_scope(self) -> None:
        matcher = _MatcherRecorder()

        await handlers._send_thinking(object(), matcher)

        self.assertEqual(len(matcher.calls), 1)
        message, kwargs = matcher.calls[0]
        self.assertEqual(message, config.THINKING_MESSAGE)
        self.assertNotIn("\n", message)
        self.assertEqual(kwargs, {"reply_message": False})

    def test_idle_chat_skips_thinking(self) -> None:
        self.assertTrue(config.should_skip_thinking("哈哈"))
        self.assertTrue(config.should_skip_thinking("1"))
        self.assertTrue(config.should_skip_thinking("嗯"))
        self.assertTrue(config.should_skip_thinking(""))
        self.assertFalse(config.should_skip_thinking("这是怎么回事"))
        self.assertFalse(config.should_skip_thinking("为什么"))
        self.assertFalse(config.should_skip_thinking("帮我看看"))


class AiChatMemoryClearTests(unittest.TestCase):
    """群聊记忆清理的纯内存回归测试，不触碰真实 chat_history.json。"""

    def setUp(self) -> None:
        self._original_history = config._history.copy()
        self._original_buffer = group_context._group_buffer.copy()
        config._history.clear()
        group_context._group_buffer.clear()

    def tearDown(self) -> None:
        config._history.clear()
        config._history.update(self._original_history)
        group_context._group_buffer.clear()
        group_context._group_buffer.update(self._original_buffer)

    def test_clear_one_member_only_affects_that_group_member(self) -> None:
        config._history.update(
            {
                "group_100_200": {"deepseek": [{"role": "user", "content": "A"}]},
                "group_100_300": {"deepseek": [{"role": "user", "content": "B"}]},
                "group_101_200": {"deepseek": [{"role": "user", "content": "C"}]},
            }
        )
        group_context._group_buffer[100] = deque(
            [
                {"user_id": 200, "message_id": 1, "text": "A", "timestamp": time.time()},
                {"user_id": 300, "message_id": 2, "text": "B", "timestamp": time.time()},
            ],
            maxlen=config.GROUP_CONTEXT_MAX_MESSAGES,
        )

        self.assertEqual(config.clear_group_history(100, 200), 1)
        self.assertEqual(group_context.clear_group_context(100, 200), 1)
        self.assertNotIn("group_100_200", config._history)
        self.assertIn("group_100_300", config._history)
        self.assertIn("group_101_200", config._history)
        self.assertEqual(list(group_context._group_buffer[100])[0]["user_id"], 300)

    def test_clear_whole_group_includes_shared_session(self) -> None:
        config._history.update(
            {
                "group_100": {config.HISTORY_KEY: [{"role": "user", "content": "共用"}]},
                "group_100_200": {config.HISTORY_KEY: [{"role": "user", "content": "旧个人"}]},
                "group_101": {config.HISTORY_KEY: [{"role": "user", "content": "别群"}]},
            }
        )
        self.assertEqual(config.clear_group_history(100), 2)
        self.assertNotIn("group_100", config._history)
        self.assertNotIn("group_100_200", config._history)
        self.assertIn("group_101", config._history)

    def test_clear_one_member_strips_shared_turns(self) -> None:
        config._history["group_100"] = {
            config.HISTORY_KEY: [
                {"role": "user", "content": "甲（QQ：200）：你好", "user_id": "200"},
                {"role": "assistant", "content": "嗨甲"},
                {"role": "user", "content": "乙（QQ：300）：接着聊", "user_id": "300"},
                {"role": "assistant", "content": "嗨乙"},
            ]
        }
        config._history["group_100_200"] = {
            config.HISTORY_KEY: [{"role": "user", "content": "旧个人"}]
        }
        self.assertEqual(config.clear_group_history(100, 200), 2)
        self.assertNotIn("group_100_200", config._history)
        remaining = config._history["group_100"][config.HISTORY_KEY]
        self.assertEqual(len(remaining), 2)
        self.assertEqual(remaining[0]["user_id"], "300")
        self.assertEqual(remaining[1]["content"], "嗨乙")

    def test_normalize_keeps_shared_limit_and_speaker(self) -> None:
        shared = []
        for i in range(40):
            if i % 2 == 0:
                shared.append({"role": "user", "content": f"u{i}", "user_id": "9"})
            else:
                shared.append({"role": "assistant", "content": f"a{i}"})
        migrated = config._normalize_history(
            {
                "group_100": {config.HISTORY_KEY: shared},
                "private_1": {config.HISTORY_KEY: [
                    {"role": "user", "content": str(i)} for i in range(20)
                ]},
            }
        )
        self.assertEqual(len(migrated["group_100"][config.HISTORY_KEY]), 32)
        self.assertEqual(migrated["group_100"][config.HISTORY_KEY][0]["user_id"], "9")
        self.assertEqual(len(migrated["private_1"][config.HISTORY_KEY]), 16)

    def test_clear_whole_group_does_not_touch_another_group(self) -> None:
        config._history.update(
            {
                "group_100_200": {"deepseek": []},
                "group_100_300": {"gemini": []},
                "group_101_200": {"deepseek": []},
            }
        )
        group_context._group_buffer[100] = deque([{"user_id": 200, "timestamp": time.time()}], maxlen=50)
        group_context._group_buffer[101] = deque([{"user_id": 200, "timestamp": time.time()}], maxlen=50)

        self.assertEqual(config.clear_group_history(100), 2)
        self.assertEqual(group_context.clear_group_context(100), 1)
        self.assertNotIn("group_100_200", config._history)
        self.assertNotIn("group_100_300", config._history)
        self.assertIn("group_101_200", config._history)
        self.assertNotIn(100, group_context._group_buffer)
        self.assertIn(101, group_context._group_buffer)

    def test_legacy_per_model_history_is_merged_into_one_conversation(self) -> None:
        migrated = config._normalize_history(
            {
                "group_100_200": {
                    "deepseek": [
                        {"role": "user", "content": "先用 DeepSeek 问"},
                        {"role": "assistant", "content": "DeepSeek 回答"},
                    ],
                    "gemini:raw": [
                        {"role": "user", "content": "再用 Gemini 追问"},
                        {"role": "assistant", "content": "Gemini 回答"},
                    ],
                }
            }
        )

        self.assertEqual(
            migrated["group_100_200"][config.HISTORY_KEY],
            [
                {"role": "user", "content": "先用 DeepSeek 问"},
                {"role": "assistant", "content": "DeepSeek 回答"},
                {"role": "user", "content": "再用 Gemini 追问"},
                {"role": "assistant", "content": "Gemini 回答"},
            ],
        )

    def test_expired_group_context_is_not_kept(self) -> None:
        now = time.time()
        group_context._group_buffer[100] = deque(
            [
                {"user_id": 200, "timestamp": now - config.GROUP_CONTEXT_MAX_AGE_SECONDS - 1},
                {"user_id": 300, "timestamp": now},
            ],
            maxlen=config.GROUP_CONTEXT_MAX_MESSAGES,
        )

        group_context._prune_expired_context(100, now=now)

        self.assertEqual(len(group_context._group_buffer[100]), 1)
        self.assertEqual(group_context._group_buffer[100][0]["user_id"], 300)


class ThinkingHintGateTests(unittest.TestCase):
    def test_short_chat_skips_hint(self) -> None:
        self.assertFalse(config.should_send_thinking_hint("1"))
        self.assertFalse(config.should_send_thinking_hint("在吗"))
        self.assertFalse(config.should_send_thinking_hint("哈哈"))
        self.assertFalse(config.should_send_thinking_hint(""))

    def test_hard_or_search_gets_hint(self) -> None:
        self.assertTrue(config.should_send_thinking_hint("这段代码帮我写一个排序"))
        self.assertTrue(config.should_send_thinking_hint("帮我查一下今天的新闻"))
        self.assertTrue(config.should_send_thinking_hint("这是哪一年发生的"))
        self.assertTrue(config.should_send_thinking_hint("随便", effort_override="xhigh"))



if __name__ == "__main__":
    unittest.main()
