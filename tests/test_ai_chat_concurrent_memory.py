"""并行模型请求的记忆回归；用事件控制完成顺序，不请求真实模型。"""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import nonebot


try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()

from src.plugins.ai_chat import config, handlers  # noqa: E402


class _Event:
    def __init__(self, session: str) -> None:
        self.session = session

    def get_session_id(self) -> str:
        return self.session


class AiChatConcurrentMemoryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        # 配置与写盘都换成测试夹具；运行本文件也应使用不含真实配置的隔离源码副本。
        self.folder = tempfile.TemporaryDirectory()
        self.history_path = Path(self.folder.name) / "chat_history.json"
        for patcher in (
            patch.object(config, "_history", {}),
            patch.object(config, "_HISTORY_FILE", self.history_path),
            patch.object(handlers, "_session_locks", {}),
            patch.object(handlers.health, "record"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(self.folder.cleanup)

    async def _concurrent_replies(self, *, second_has_history: bool = False) -> None:
        if second_has_history:
            config._history["private_second"] = {
                config.HISTORY_KEY: [
                    {"role": "user", "content": "以前的问题"},
                    {"role": "assistant", "content": "以前的回答"},
                ],
            }
        entered = {text: asyncio.Event() for text in ("first", "second")}
        release = {text: asyncio.Event() for text in entered}

        async def fake_model(model: dict, messages: list, **_kwargs) -> str:
            text = messages[-1]["content"]
            entered[text].set()
            await release[text].wait()
            return f"{text} 的回答"

        with patch.object(handlers.llm, "call_model", side_effect=fake_model):
            tasks = {
                text: asyncio.create_task(handlers._generate_reply(
                    _Event(f"private_{text}"), {}, text,
                    with_group_context=False, use_persona=False,
                ))
                for text in entered
            }
            try:
                # 两个请求都已读完历史并进入模型，先只让第一个保存。
                await asyncio.wait_for(
                    asyncio.gather(*(event.wait() for event in entered.values())), 2,
                )
                release["first"].set()
                await asyncio.wait_for(tasks["first"], 2)

                release["second"].set()
                await asyncio.wait_for(tasks["second"], 2)
            finally:
                for event in release.values():
                    event.set()
                await asyncio.gather(*tasks.values(), return_exceptions=True)

        saved = config.stored_history()
        for text in entered:
            expected_tail = [
                {"role": "user", "content": text},
                {"role": "assistant", "content": f"{text} 的回答"},
            ]
            self.assertEqual(config._history[f"private_{text}"][config.HISTORY_KEY][-2:], expected_tail)
            self.assertEqual(saved[f"private_{text}"][config.HISTORY_KEY][-2:], expected_tail)
        if second_has_history:
            self.assertEqual(len(saved["private_second"][config.HISTORY_KEY]), 4)

    async def test_new_concurrent_sessions_both_save_their_first_round(self) -> None:
        await self._concurrent_replies()

    async def test_existing_concurrent_session_keeps_previous_and_new_rounds(self) -> None:
        await self._concurrent_replies(second_has_history=True)

    async def test_clearing_a_pending_request_does_not_restore_its_memory(self) -> None:
        entered = asyncio.Event()
        release = asyncio.Event()

        async def fake_model(model: dict, messages: list, **_kwargs) -> str:
            entered.set()
            await release.wait()
            return "迟到的回答"

        with patch.object(handlers.llm, "call_model", side_effect=fake_model):
            task = asyncio.create_task(handlers._generate_reply(
                _Event("group_100_200"), {}, "清除前的问题",
                with_group_context=False, use_persona=False,
            ))
            try:
                await asyncio.wait_for(entered.wait(), 2)
                self.assertEqual(config.clear_group_history(100, 200), 1)
                config.save_history()
                release.set()
                await asyncio.wait_for(task, 2)
            finally:
                release.set()
                await asyncio.gather(task, return_exceptions=True)
        self.assertNotIn("group_100_200", config._history)
        self.assertNotIn("group_100_200", config.stored_history())

    def test_snapshot_filters_system_and_enforces_history_and_session_limits(self) -> None:
        # 写盘仍需去掉系统上下文、截断轮数、限制会话数，不能因并发修复放宽这些约束。
        with patch.object(config, "MAX_SESSIONS", 2), patch.object(config, "MAX_HISTORY", 1):
            for session in ("old", "second", "third"):
                config._history[session] = {config.HISTORY_KEY: [
                    {"role": "system", "content": "本轮系统提示"},
                    {"role": "user", "content": "上一轮"},
                    {"role": "assistant", "content": "上一轮回答"},
                    {"role": "user", "content": "本轮"},
                    {"role": "assistant", "content": "本轮回答"},
                ]}
            config.save_history()
        saved = config.stored_history()
        self.assertEqual(set(saved), {"second", "third"})
        for session in saved.values():
            self.assertEqual(session[config.HISTORY_KEY], [
                {"role": "user", "content": "本轮"},
                {"role": "assistant", "content": "本轮回答"},
            ])


if __name__ == "__main__":
    unittest.main()
