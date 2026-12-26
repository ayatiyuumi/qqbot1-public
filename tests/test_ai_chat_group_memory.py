# -*- coding: utf-8 -*-
"""群自然对话共用长期记忆：多人轮流 @ 时能接到同一段话题。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, GroupMessageEvent, Message

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.ai_chat import config, handlers


def _group_event(*, user: int, card: str, message_id: int = 1, group_id: int = 100) -> GroupMessageEvent:
    return GroupMessageEvent(
        time=0, self_id=999, post_type="message", sub_type="normal",
        user_id=user, message_type="group", group_id=group_id,
        message_id=message_id, message=Message("hi"), original_message=Message("hi"),
        raw_message="hi", font=0,
        sender={"user_id": user, "card": card, "nickname": "备用"}, to_me=True,
    )


class GroupSharedMemoryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.folder = tempfile.TemporaryDirectory()
        self.history_path = Path(self.folder.name) / "chat_history.json"
        for patcher in (
            patch.object(config, "_history", {}),
            patch.object(config, "_HISTORY_FILE", self.history_path),
            patch.object(handlers, "_session_locks", {}),
            patch.object(handlers.health, "record"),
            patch.object(handlers, "_memory_note_turn"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(self.folder.cleanup)

    async def test_two_members_share_natural_chat_history(self) -> None:
        first = _group_event(user=201, card="甲", message_id=1)
        second = _group_event(user=202, card="乙", message_id=2)
        replies = iter(["先回甲", "再回乙"])

        async def fake_model(model: dict, messages: list, **_kwargs) -> str:
            return next(replies)

        with patch.object(handlers.llm, "call_model", side_effect=fake_model) as call_model, \
             patch.object(config, "load_persona", return_value="人设"), \
             patch.object(config, "SLANG_INJECT", False):
            await handlers._generate_reply(
                first, {}, "今天吃啥", with_group_context=False, use_persona=True
            )
            await handlers._generate_reply(
                second, {}, "那就拉面", with_group_context=False, use_persona=True
            )

        shared_id = config.group_shared_session_id(100)
        history = config._history[shared_id][config.HISTORY_KEY]
        self.assertEqual(len(history), 4)
        self.assertIn("QQ：201", history[0]["content"])
        self.assertIn("今天吃啥", history[0]["content"])
        self.assertEqual(history[0]["user_id"], "201")
        self.assertEqual(history[1]["content"], "先回甲")
        self.assertIn("QQ：202", history[2]["content"])
        self.assertIn("那就拉面", history[2]["content"])
        self.assertEqual(history[3]["content"], "再回乙")
        self.assertNotIn(first.get_session_id(), config._history)
        self.assertNotIn(second.get_session_id(), config._history)

        second_prompt = call_model.await_args_list[1].args[1]
        user_turns = [m["content"] for m in second_prompt if m.get("role") == "user"]
        self.assertTrue(any("今天吃啥" in c for c in user_turns))
        self.assertTrue(any("那就拉面" in c for c in user_turns))
        system_blobs = [str(m.get("content", "")) for m in second_prompt if m.get("role") == "system"]
        self.assertTrue(any("全群共用" in blob for blob in system_blobs))

    def test_migrate_personal_group_history_into_shared(self) -> None:
        data = {
            "group_100_201": {
                config.HISTORY_KEY: [
                    {"role": "user", "content": "甲想吃面"},
                    {"role": "assistant", "content": "那就面"},
                ]
            },
            "group_100_202": {
                config.HISTORY_KEY: [
                    {"role": "user", "content": "乙（QQ：202）：再来碗", "user_id": "202"},
                    {"role": "assistant", "content": "好"},
                ]
            },
            "group_100": {
                config.HISTORY_KEY: [
                    {"role": "user", "content": "丙（QQ：203）：现在聊这个", "user_id": "203"},
                    {"role": "assistant", "content": "接着聊"},
                ]
            },
            "201": {config.HISTORY_KEY: [{"role": "user", "content": "私聊"}]},
            "group_101_201": {
                config.HISTORY_KEY: [{"role": "user", "content": "别的群"}]
            },
        }
        migrated, moved = config.migrate_personal_group_history(data)
        self.assertEqual(moved, 3)
        self.assertNotIn("group_100_201", migrated)
        self.assertNotIn("group_100_202", migrated)
        self.assertNotIn("group_101_201", migrated)
        self.assertIn("201", migrated)
        self.assertIn("group_101", migrated)
        self.assertEqual(
            migrated["group_101"][config.HISTORY_KEY][0]["content"],
            "成员（QQ：201）：别的群",
        )
        shared = migrated["group_100"][config.HISTORY_KEY]
        texts = [m["content"] for m in shared]
        self.assertEqual(texts[0], "成员（QQ：201）：甲想吃面")
        self.assertEqual(shared[0]["user_id"], "201")
        self.assertEqual(texts[2], "乙（QQ：202）：再来碗")
        self.assertEqual(texts[-2], "丙（QQ：203）：现在聊这个")
        self.assertEqual(texts[-1], "接着聊")

    def test_load_history_migrates_once_and_keeps_later_command_chat(self) -> None:
        from src.bot_core.json_store import atomic_write_json

        atomic_write_json(
            self.history_path,
            {
                "group_100_201": {
                    config.HISTORY_KEY: [
                        {"role": "user", "content": "旧个人"},
                        {"role": "assistant", "content": "旧回答"},
                    ]
                }
            },
        )
        first = config.load_history()
        self.assertNotIn("group_100_201", first)
        self.assertIn("group_100", first)
        self.assertTrue(first[config.HISTORY_META_KEY]["personal_group_merged"])
        first["group_100_201"] = {
            config.HISTORY_KEY: [{"role": "user", "content": "后来的指令聊天"}]
        }
        config._history = first
        config.save_history()
        second = config.load_history()
        self.assertIn("group_100_201", second)
        self.assertEqual(
            second["group_100_201"][config.HISTORY_KEY][0]["content"],
            "后来的指令聊天",
        )
        self.assertIn("旧个人", second["group_100"][config.HISTORY_KEY][0]["content"])

    async def test_command_chat_stays_personal(self) -> None:
        event = _group_event(user=201, card="甲")
        with patch.object(handlers.llm, "call_model", new_callable=AsyncMock) as call_model:
            call_model.return_value = "网页式回答"
            await handlers._generate_reply(
                event, {}, "纯对话", with_group_context=False, use_persona=False
            )
        self.assertIn(event.get_session_id(), config._history)
        self.assertNotIn(config.group_shared_session_id(100), config._history)


if __name__ == "__main__":
    unittest.main()
