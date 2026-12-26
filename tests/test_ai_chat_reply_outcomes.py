"""从回复入口核对模型回答如何影响角色想法、表情选择和长期记忆。"""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter


def setUpModule():
    global config, handlers, model_turn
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
    with patch.object(Path, "exists", lambda p: p.name not in {"models.json", "chat_history.json"} and exists(p)):
        from src.plugins.ai_chat import config, handlers, model_turn


class ReplyOutcomeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.event = SimpleNamespace(user_id=201, get_session_id=lambda: "session")
        self.model = {"command": "fixture", "system_prompt": "合成人设"}
        self.text = "引用的内容\n终于完工了"
        self.history = {}
        self.thoughts = {"session": "上一句", "other": "其它会话"}
        self.enterContext(patch.multiple(config, _history=self.history, _MODELS=[],
                                         SLANG_INJECT=False, REACTION_ENABLED=True))
        self.enterContext(patch.multiple(handlers, _session_locks={}, _last_thoughts=self.thoughts))
        self.enterContext(patch.object(handlers.health, "record"))
        self.enterContext(patch.object(handlers, "_memory_injection", return_value=""))
        self.enterContext(patch.object(handlers, "_knowledge_hint", return_value=""))
        self.enterContext(patch.object(handlers.group_context, "format_own_private", return_value=""))
        self.enterContext(patch.object(handlers.contextual_sticker, "outbound_sticker_instruction", return_value=""))
        self.choose = self.enterContext(patch.object(handlers.cc_sticker, "choose_for_chat", return_value=None))
        self.align = self.enterContext(patch.object(handlers.contextual_sticker, "align_reply_with_sticker",
                                                    return_value=("配文", "local")))
        self.save = self.enterContext(patch.object(config, "save_history"))
        self.note = self.enterContext(patch.object(handlers, "_memory_note_turn"))

    async def generate(self, answer, **kwargs):
        with patch.object(model_turn, "run", return_value=answer) as run:
            result = await handlers._generate_reply(
                self.event, self.model, self.text, with_group_context=False, thinking=False,
                cc_sticker_text="终于完工了", **kwargs,
            )
        run.assert_awaited_once()
        self.assertEqual(self.thoughts["other"], "其它会话")
        return result

    def assert_no_commit_or_sticker(self):
        self.save.assert_not_called()
        self.note.assert_not_called()
        self.assertFalse(self.history.get("session", {}).get(config.HISTORY_KEY))
        self.choose.assert_not_awaited()
        self.align.assert_not_awaited()

    async def test_unavailable_plugin_clears_only_this_sessions_thought(self):
        result = await self.generate(model_turn.ModelAnswer("请手动使用命令", plugin_unavailable=True))
        self.assertEqual(tuple(result), ("请手动使用命令", None, None))
        self.assertNotIn("session", self.thoughts)
        self.assert_no_commit_or_sticker()

    async def test_model_failures_keep_previous_thought_and_ignore_new_markers(self):
        for text in (config.LLM_NETWORK_FAIL_REPLY, config.LLM_SERVER_FAIL_REPLY):
            with self.subTest(text=text):
                result = await self.generate(model_turn.ModelAnswer(text, face_id="66", think_line="忽略"))
                self.assertEqual(tuple(result), (text, None, None))
                self.assertEqual(self.thoughts["session"], "上一句")
                self.assert_no_commit_or_sticker()

    async def test_failed_model_response_does_not_store_error_or_select_stickers(self):
        failure = handlers.llm.ModelReply("这个模型暂时不可用[THINK:不要保存]", failed=True)
        with patch.object(handlers.llm, "call_model", return_value=failure):
            result = await handlers._generate_reply(
                self.event, self.model, self.text, with_group_context=False, cc_sticker_text="终于完工了",
            )
        self.assertEqual(tuple(result), ("这个模型暂时不可用", None, None))
        self.assertEqual(self.thoughts["session"], "上一句")
        self.assertTrue(result.sticker_checked)
        self.assert_no_commit_or_sticker()

    async def test_model_system_prompt_excludes_default_persona_and_owner_voice(self):
        with (
            patch.object(handlers, "_natural_persona_prompt") as persona,
            patch.object(handlers.owner_voice, "prompt_block") as voice,
            patch.object(model_turn, "run", return_value=model_turn.ModelAnswer("收到")) as run,
        ):
            await handlers._generate_reply(self.event, self.model, self.text, with_group_context=False)
        messages = run.await_args.args[1]
        self.assertEqual(messages[0], {"role": "system", "content": "合成人设"})
        self.assertEqual(messages[-1], {"role": "user", "content": self.text})
        persona.assert_not_called()
        voice.assert_not_called()

    async def test_placeholder_keeps_reaction_but_discards_thought_and_tool_notes(self):
        result = await self.generate(model_turn.ModelAnswer(
            "嗯，我在听。", face_id="66", sticker_query="倾听", think_line="忽略",
            tool_notes=["临时工具记录"], placeholder=True,
        ))
        self.assertEqual(tuple(result), ("嗯，我在听。", "66", "倾听"))
        self.assertFalse(result.sticker_checked)
        self.assertNotIn("session", self.thoughts)
        self.assert_no_commit_or_sticker()

    async def test_fallback_wording_is_saved_but_tool_notes_stay_out_of_reply_and_topic(self):
        result = await self.generate(model_turn.ModelAnswer(
            "原答", sticker_query="庆祝", think_line="真不错", tool_notes=["查过公告", "读过原文"],
        ))
        self.choose.assert_awaited_once_with(self.event, "终于完工了", "原答", "庆祝")
        self.align.assert_awaited_once_with(self.model, "原答", query="庆祝", user_text=self.text)
        self.assertEqual(tuple(result), ("配文", None, "庆祝"))
        self.assertTrue(result.sticker_checked)
        self.assertEqual(result.sticker_id, "local")
        self.assertEqual(result.thought, self.thoughts["session"])
        self.assertEqual(result.thought, "真不错")
        self.assertIsNone(result.pending_image)
        self.save.assert_called_once_with()
        self.assertEqual(self.history["session"][config.HISTORY_KEY], [
            {"role": "user", "content": self.text},
            {"role": "assistant", "content": "配文\n查过公告\n读过原文"},
        ])
        self.note.assert_called_once_with(self.event, self.text, "配文")

    async def test_drawing_skips_both_sticker_selectors_and_retains_saved_turn(self):
        result = await self.generate(model_turn.ModelAnswer("准备好了", sticker_query="庆祝"),
                                     imagine_prompt="画一只猫")
        self.choose.assert_not_awaited()
        self.align.assert_not_awaited()
        self.assertFalse(result.sticker_checked)
        self.assertIs(result.pending_image.session, self.history["session"])
        self.assertEqual(result.pending_image.answer["content"], "准备好了")
        self.note.assert_called_once_with(self.event, self.text, "准备好了")

    async def test_clear_during_sticker_selection_suppresses_history_and_topic_but_preserves_choice(self):
        async def choose(*args):
            self.assertTrue(config.clear_private_history("session"))
            return "cat"

        self.choose.side_effect = choose
        result = await self.generate(model_turn.ModelAnswer("原答", sticker_query="庆祝"))
        self.align.assert_not_awaited()
        self.assertEqual((result.reply, result.sticker_id), ("原答", "cat"))
        self.assertTrue(result.sticker_checked)
        self.assertNotIn("session", self.history)
        self.save.assert_not_called()
        self.note.assert_not_called()
