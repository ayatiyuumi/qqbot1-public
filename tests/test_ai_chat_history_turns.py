"""用合成消息核对纯发图和普通聊天保存的一轮历史，不连接模型或 QQ。"""

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, GroupMessageEvent, Message
from nonebot.exception import FinishedException


def setUpModule():
    global config, handlers
    # 插件导入时会读取历史，先把它指向空的临时库，同时阻止迁移真实 JSON。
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
    from src.plugins.ai_chat import config, handlers


class HistoryTurnTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.event = GroupMessageEvent(
            time=0, self_id=999, post_type="message", sub_type="normal",
            user_id=201, message_type="group", group_id=100, message_id=50,
            message=Message("测试"), original_message=Message("测试"), raw_message="测试",
            font=0, sender={"user_id": 201, "card": "甲", "nickname": "备用"}, to_me=True,
        )
        self.history = {}
        self.persist = config.save_history
        self.save = self.enterContext(patch.object(config, "save_history"))
        self.call = self.enterContext(patch.object(handlers.llm, "call_model", new=AsyncMock(return_value="答复")))
        self.enterContext(patch.multiple(config, _history=self.history, _MODELS=[], SLANG_INJECT=False,
                                         HISTORY_MESSAGE_MAX_CHARS=24, REACTION_FALLBACK=False))
        self.enterContext(patch.multiple(handlers, _session_locks={}, _last_thoughts={}))
        self.enterContext(patch.object(handlers.health, "record"))
        self.enterContext(patch.object(handlers, "_memory_injection", return_value=""))
        self.enterContext(patch.object(handlers, "_memory_note_turn"))
        self.enterContext(patch.object(handlers, "_knowledge_hint", return_value=""))
        self.enterContext(patch.object(handlers.group_context, "identity_partitions", return_value=({}, {})))
        self.enterContext(patch.object(handlers.contextual_sticker, "outbound_sticker_instruction", return_value=""))
        self.enterContext(patch.object(handlers.contextual_sticker, "align_reply_with_sticker",
                                       return_value=("答复", None)))

    async def reply(self, text, **kwargs):
        return await handlers._generate_reply(
            self.event, {"system_prompt": "测试"}, text, with_group_context=False, thinking=False, **kwargs
        )

    async def test_shared_history_uses_one_prefix_and_the_same_merged_message_ids(self):
        prefix = "甲（QQ：201）："
        text = "画" * 40
        ids = [" 11 ", " ", "12"]
        await handlers._record_imagine_turn(self.event, text, use_persona=True, message_ids=ids)
        await self.reply(prefix + text, use_persona=True, message_ids=ids)

        session = config.group_shared_session_id(100)
        self.assertEqual(set(self.history), {session})
        first, image, second, answer = self.history[session][config.HISTORY_KEY]
        expected = {
            "role": "user", "content": (prefix + text)[:24] + "…（后面省略）",
            "user_id": "201", "message_id": "11", "message_ids": ["11", "12"],
        }
        self.assertEqual(first, expected)
        self.assertEqual(second, expected)
        self.assertEqual(image, {"role": "assistant", "content": "（已按描述生成并发送一张图）"})
        self.assertEqual(answer, {"role": "assistant", "content": "答复"})
        self.assertIn(prefix + text, self.call.await_args.args[1][-1]["content"])
        self.assertEqual(self.save.call_count, 2)

    async def test_personal_history_uses_event_id_or_single_explicit_id(self):
        await handlers._record_imagine_turn(self.event, "画图", use_persona=False, message_ids=[" "])
        await self.reply("再说说", use_persona=False, message_ids=[" 77 "])
        session = self.event.get_session_id()
        self.assertEqual(set(self.history), {session})
        self.assertEqual(self.history[session][config.HISTORY_KEY][::2], [
            {"role": "user", "content": "画图", "message_id": "50"},
            {"role": "user", "content": "再说说", "message_id": "77"},
        ])

    async def clear_during_reply(self, target, *, previous=("201", "202")):
        session = config.group_shared_session_id(self.event.group_id)
        rows = []
        for uid in previous:
            rows.extend([
                {"role": "user", "user_id": uid, "content": f"问{uid}"},
                {"role": "assistant", "content": f"答{uid}"},
            ])
        self.history[session] = {config.HISTORY_KEY: rows}
        entered, release = asyncio.Event(), asyncio.Event()

        async def model(*args, **kwargs):
            entered.set()
            await release.wait()
            return "答复"

        self.call.side_effect = model
        with tempfile.TemporaryDirectory() as folder, patch.object(
            config, "_HISTORY_FILE", Path(folder) / "chat_history.json",
        ):
            self.save.side_effect = self.persist
            config.save_history()
            task = asyncio.create_task(self.reply("新问题", message_ids=["50"]))
            try:
                await asyncio.wait_for(entered.wait(), 2)
                config.clear_group_history(100, target)
                config.save_history()
            finally:
                release.set()
                result = await asyncio.wait_for(task, 2)
            self.assertEqual(result.reply, "答复")
            self.assertEqual(config.stored_history(), self.history)
        return self.history.get(session, {}).get(config.HISTORY_KEY, [])

    async def test_member_clear_does_not_restore_old_turns_when_another_member_finishes(self):
        rows = await self.clear_during_reply(202)
        self.assertEqual([m["content"] for m in rows], ["问201", "答201", "甲（QQ：201）：新问题", "答复"])

    async def test_clearing_last_old_member_keeps_another_members_pending_answer(self):
        rows = await self.clear_during_reply(202, previous=("202",))
        self.assertEqual([m["content"] for m in rows], ["甲（QQ：201）：新问题", "答复"])

    async def test_member_clear_skips_the_pending_turn_of_that_member_only(self):
        rows = await self.clear_during_reply(201)
        self.assertEqual([m["content"] for m in rows], ["问202", "答202"])
        await self.reply("清除后新发的消息")
        self.assertIn("清除后新发的消息", self.history["group_100"][config.HISTORY_KEY][-2]["content"])

    async def test_first_question_is_not_saved_after_sender_clears_memory(self):
        rows = await self.clear_during_reply(201, previous=("202",))
        self.assertEqual([m["content"] for m in rows], ["问202", "答202"])

    async def test_group_clear_during_reply_does_not_recreate_session(self):
        self.assertEqual(await self.clear_during_reply(None), [])
        self.assertNotIn("group_100", self.history)

    async def test_private_clear_while_waiting_for_lock_does_not_recreate_session(self):
        event = SimpleNamespace(user_id=201, get_session_id=lambda: "private_201")
        self.history["private_201"] = {config.HISTORY_KEY: [{"role": "user", "content": "旧问题"}]}
        waiting = asyncio.Event()
        lock = asyncio.Lock()

        def session_lock(session):
            self.assertEqual(session, "private_201")
            waiting.set()
            return lock

        with patch.object(handlers, "_session_lock", side_effect=session_lock):
            async with lock:
                task = asyncio.create_task(handlers._generate_reply(
                    event, {}, "排队的问题", with_group_context=False, use_persona=False,
                ))
                await asyncio.wait_for(waiting.wait(), 2)
                self.assertTrue(config.clear_private_history("private_201"))
            result = await asyncio.wait_for(task, 2)
        self.assertEqual(result.reply, "答复")
        self.assertNotIn("private_201", self.history)
        self.save.assert_not_called()

    def test_pending_writes_are_isolated_by_group_and_member(self):
        active = [
            config.PendingHistoryWrite("group_100", 201),
            config.PendingHistoryWrite("group_100", 202),
            config.PendingHistoryWrite("group_100_201", 201),
            config.PendingHistoryWrite("group_1000", 201),
            config.PendingHistoryWrite("group_1000_201", 201),
            config.PendingHistoryWrite("private_201", 201),
        ]
        config.clear_group_history(100, "201")
        self.assertEqual([w.cleared for w in active], [True, False, True, False, False, False])
        config.clear_group_history(100)
        self.assertEqual([w.cleared for w in active], [True, True, True, False, False, False])
        config.clear_private_history("private_201")
        self.assertEqual([w.cleared for w in active], [True, True, True, False, False, True])

    async def test_image_only_does_not_restore_history_cleared_during_generation(self):
        async def draw(*args, **kwargs):
            config.clear_group_history(100, 201)
            return b"cat", "image/png"

        matcher = SimpleNamespace(send=AsyncMock(), finish=AsyncMock(side_effect=FinishedException))
        with (
            patch.object(handlers, "_start_thinking_hint", return_value=None),
            patch.object(handlers, "_remember_imagine_prompt"),
            patch.object(handlers, "_get_imagine_pending", return_value=None),
            patch.object(handlers.imagine_intent, "resolve_image_request", return_value=("猫", False)),
            patch.object(handlers.imagine_intent, "needs_chat_reply", return_value=False),
            patch.object(handlers.cc_imagine, "generate", side_effect=draw),
            patch.object(handlers.followup, "note_addressed"),
            patch.object(handlers.loop_guard, "note_user_reply"),
            self.assertRaises(FinishedException),
        ):
            await handlers._chat(None, self.event, matcher, {}, "画一只猫", "")
        matcher.send.assert_awaited_once()
        self.assertEqual(self.history, {})
        self.save.assert_not_called()

    def test_legacy_sender_prefix_wins_over_mentioned_account_in_body(self):
        rows = [
            {"role": "user", "content": "QQ：201：请问乙（QQ：202）"},
            {"role": "assistant", "content": "甲的答复"},
            {"role": "user", "content": "乙（QQ：202）：你好"},
            {"role": "assistant", "content": "乙的答复"},
            {"role": "user", "content": "提到了 @乙（QQ：202）"},
            {"role": "assistant", "content": "无法确定是谁问的"},
        ]
        self.history["group_100"] = {config.HISTORY_KEY: rows}
        self.assertEqual(config.clear_group_history(100, 202), 1)
        self.assertEqual(self.history["group_100"][config.HISTORY_KEY], rows[:2] + rows[4:])
        self.assertEqual(config.clear_group_history(100, 201), 1)
        self.assertEqual(self.history["group_100"][config.HISTORY_KEY], rows[4:])

    async def test_failed_followup_leaves_previous_image_turn_intact(self):
        await handlers._record_imagine_turn(self.event, "画图", use_persona=False)
        session = self.event.get_session_id()
        previous = [dict(row) for row in self.history[session][config.HISTORY_KEY]]
        self.save.reset_mock()
        self.call.return_value = config.LLM_SERVER_FAIL_REPLY
        result = await self.reply("关于这张图", use_persona=False)
        self.assertEqual(result.reply, config.LLM_SERVER_FAIL_REPLY)
        self.assertEqual(self.history[session][config.HISTORY_KEY], previous)
        self.save.assert_not_called()

    async def mixed_reply(self, *, send_image=None, draw_error=None):
        session = self.event.get_session_id()

        async def send(message, **kwargs):
            if any(segment.type == "image" for segment in Message(message)):
                self.assertEqual(self.history[session][config.HISTORY_KEY][-1]["content"], "答复")
                if send_image:
                    await send_image()

        matcher = SimpleNamespace(send=send, finish=AsyncMock(side_effect=FinishedException))
        with (
            patch.object(handlers, "_start_thinking_hint", return_value=None),
            patch.object(handlers, "_remember_imagine_prompt"),
            patch.object(handlers, "_get_imagine_pending", return_value=None),
            patch.object(handlers.imagine_intent, "resolve_image_request", return_value=("猫", False)),
            patch.object(handlers.imagine_intent, "needs_chat_reply", return_value=True),
            patch.object(handlers.cc_imagine, "generate", return_value=(b"cat", "image/png"), side_effect=draw_error),
            patch.object(handlers, "_imagine_user_error", return_value="生图失败"),
            patch.object(handlers.followup, "note_addressed"),
            self.assertRaises(FinishedException),
        ):
            await handlers._chat(
                None, self.event, matcher, {}, "介绍一下猫，再画一张", "",
                with_group_context=False, use_persona=False, thinking=False, message_ids=["49", "50"],
            )

    async def test_mixed_image_marks_only_its_own_turn_after_a_new_reply(self):
        async def new_turn():
            await self.reply("下一轮", use_persona=False, message_ids=["51"])

        await self.mixed_reply(send_image=new_turn)
        first, image, following, answer = self.history[self.event.get_session_id()][config.HISTORY_KEY]
        self.assertEqual(first["message_ids"], ["49", "50"])
        self.assertEqual(image["content"], "答复\n（已按描述另发一张生成的图）")
        self.assertEqual(following["message_id"], "51")
        self.assertEqual(answer["content"], "答复")

    async def test_mixed_image_does_not_restore_cleared_history(self):
        async def clear():
            self.history.clear()

        await self.mixed_reply(send_image=clear)
        self.assertEqual(self.history, {})
        self.save.assert_called_once()

    async def test_mixed_image_updates_one_existing_answer_in_temporary_sqlite(self):
        session = self.event.get_session_id()

        async def before_delivery():
            question, answer = config.stored_history()[session][config.HISTORY_KEY]
            self.assertEqual(question["message_ids"], ["49", "50"])
            self.assertEqual(answer["content"], "答复")

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "chat_history.json"
            with patch.object(config, "_HISTORY_FILE", path):
                self.assertEqual(config._history_db().resolve(), path.with_suffix(".db").resolve())
                self.save.side_effect = self.persist
                await self.mixed_reply(send_image=before_delivery)
                question, answer = config.stored_history()[session][config.HISTORY_KEY]
                self.assertEqual(question["message_ids"], ["49", "50"])
                self.assertEqual(answer["content"], "答复\n（已按描述另发一张生成的图）")

    async def test_mixed_image_does_not_restore_a_trimmed_turn(self):
        async def new_turn():
            await self.reply("下一轮", use_persona=False, message_ids=["51"])

        with patch.object(config, "MAX_HISTORY", 1):
            await self.mixed_reply(send_image=new_turn)
        question, answer = self.history[self.event.get_session_id()][config.HISTORY_KEY]
        self.assertEqual(question["message_id"], "51")
        self.assertEqual(answer["content"], "答复")

    async def test_failed_drawing_keeps_text_without_an_image_success_note(self):
        await self.mixed_reply(draw_error=handlers.llm.ImagineError("生图失败"))
        self.assertEqual(self.history[self.event.get_session_id()][config.HISTORY_KEY][-1]["content"], "答复")
        self.save.assert_called_once()

    async def test_failed_image_send_keeps_text_without_an_image_success_note(self):
        async def fail():
            raise OSError("图片未送达")

        with self.assertRaisesRegex(OSError, "图片未送达"):
            await self.mixed_reply(send_image=fail)
        self.assertEqual(self.history[self.event.get_session_id()][config.HISTORY_KEY][-1]["content"], "答复")
        self.save.assert_called_once()

    async def test_only_the_current_request_contains_image_data_and_temporary_notes(self):
        session = config.group_shared_session_id(100)
        self.history[session] = {config.HISTORY_KEY: [
            {"role": "system", "content": "不该恢复的提示"},
            {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "过期图片"}}]},
            {"role": "user", "content": "旧问题", "user_id": "100", "message_id": "5"},
            {"role": "assistant", "content": "旧回答"},
        ]}
        await self.reply("看一下", use_persona=True, images=[(b"abc", "image/png")])
        sent = self.call.await_args.args[1]
        self.assertEqual(sent[-3:-1], [
            {"role": "user", "content": "旧问题"}, {"role": "assistant", "content": "旧回答"},
        ])
        self.assertNotIn("过期图片", str(sent))
        self.assertNotIn("不该恢复的提示", str(sent))
        content = sent[-1]["content"]
        self.assertIn("【本轮附注】", content[0]["text"])
        self.assertEqual(content[1]["image_url"]["url"], "data:image/png;base64,YWJj")
        stored = self.history[session][config.HISTORY_KEY]
        self.assertEqual(len(stored), 4)
        self.assertEqual(stored[-2]["content"], "甲（QQ：201）：看一下")
        self.assertNotIn("image_url", str(stored))
        self.assertNotIn("【本轮附注】", str(stored))

    async def test_overflow_discards_complete_pairs_and_leaves_headroom(self):
        with patch.multiple(config, MAX_HISTORY=3, HISTORY_TRIM_HEADROOM=3):
            for index in range(4):
                await self.reply(f"第{index}轮", use_persona=False)
        stored = self.history[self.event.get_session_id()][config.HISTORY_KEY]
        self.assertEqual([row["content"] for row in stored], ["第2轮", "答复", "第3轮", "答复"])
        self.assertEqual([row["role"] for row in stored], ["user", "assistant"] * 2)
