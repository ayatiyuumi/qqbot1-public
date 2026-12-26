"""模拟聊天模型与 QQ，核对头像表情的触发、权限降级和历史边界。"""

import asyncio
import base64
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, GroupMessageEvent, Message, PrivateMessageEvent


def setUpModule():
    global config, cs, handlers
    root = unittest.enterModuleContext(tempfile.TemporaryDirectory())
    db = Path(root) / "chat.db"
    unittest.enterModuleContext(patch.dict("os.environ", {"AI_CHAT_DB": str(db)}))
    try:
        nonebot.get_driver()
    except ValueError:
        nonebot.init(_env_file=None)
        nonebot.get_driver().register_adapter(Adapter)
    from src.bot_core import sqlite_store
    unittest.enterModuleContext(patch.object(sqlite_store, "DEFAULT_DB", db))
    unittest.addModuleCleanup(sqlite_store.close_all)
    exists = Path.exists
    with patch.object(Path, "exists", lambda p: p.name not in {"models.json", "chat_history.json"} and exists(p)):
        from src.plugins.ai_chat import config, contextual_sticker as cs, handlers


class AvatarMemeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.group = GroupMessageEvent.model_construct(group_id=102, user_id=201, self_id=11,
                                                       message=Message("滚个雪球"), message_id=301)
        self.private = PrivateMessageEvent.model_construct(user_id=202, self_id=11,
                                                          message=Message("抱抱"), message_id=302)
        self.bot = SimpleNamespace(send=AsyncMock())
        self.history = {}
        self.enterContext(patch.multiple(config, _history=self.history, _MODELS=[], SLANG_INJECT=False,
                                         STICKER_REPLY_ENABLED=True, AI_CHAT_AVATAR_MEME_ENABLED=True))
        self.enterContext(patch.multiple(handlers, _session_locks={}, _last_thoughts={}))
        self.enterContext(patch.object(handlers, "_memory_injection", return_value=""))
        self.enterContext(patch.object(handlers, "_knowledge_hint", return_value=""))
        self.enterContext(patch.object(handlers, "_memory_note_turn"))
        self.enterContext(patch.object(handlers.health, "record"))
        self.enterContext(patch.object(handlers, "_reaction_for_reply", return_value=None))
        self.enterContext(patch.object(handlers.group_context, "format_own_private", return_value=""))
        self.enterContext(patch.object(cs, "sticker_catalog_block", return_value=""))
        self.enterContext(patch.object(cs, "sticker_tag_hint", return_value=""))
        self.enterContext(patch.object(cs, "_last_sent_by_scope", {"group_102": "old", "user_202": "other"}))
        self.save = self.enterContext(patch.object(config, "save_history"))
        self.model = self.enterContext(patch.object(handlers.llm, "call_model"))
        self.cc = self.enterContext(patch.object(handlers.cc_sticker, "choose_for_chat", return_value=None))
        self.align = self.enterContext(patch.object(cs, "align_reply_with_sticker", return_value=("好呀", "cat")))
        self.library = self.enterContext(patch.object(cs, "send_chosen_sticker"))
        self.late = self.enterContext(patch.object(cs, "maybe_send_contextual_sticker"))
        self.make = self.enterContext(patch.object(cs.avatar_meme, "make_avatar_meme", return_value=b"image"))

    async def generate(self, raw="出发咯[STICKER:头像/roll]", *, event=None, natural=True, **kwargs):
        event = event or self.group
        self.model.return_value = raw
        return await handlers._generate_reply(
            event, {"command": "fixture", "system_prompt": "合成人设"}, event.get_plaintext(),
            with_group_context=False, thinking=False, model_fallbacks=[],
            cc_sticker_text=event.get_plaintext() if natural else None, **kwargs,
        )

    async def deliver(self, result, event=None):
        event = event or self.group
        await handlers._send_reply_sticker(self.bot, event, result, event.get_plaintext())

    def assert_no_library(self):
        self.cc.assert_not_awaited()
        self.align.assert_not_awaited()
        self.library.assert_not_awaited()
        self.late.assert_not_awaited()

    async def test_group_single_model_call_no_marker_in_history_and_one_image(self):
        result = await self.generate()
        self.model.assert_awaited_once()
        self.assertIn("[STICKER:头像/petpet]", str(self.model.await_args.args[1]))
        self.assertEqual(result.reply, "出发咯")
        self.assertNotIn("STICKER", str(self.history))
        self.assertIn("出发咯", str(self.history))
        self.make.assert_not_awaited()
        await self.deliver(result)
        self.make.assert_awaited_once_with(self.bot, self.group, key="roll")
        self.bot.send.assert_awaited_once()
        segment = self.bot.send.await_args.args[1]
        self.assertEqual(segment.type, "image")
        self.assertEqual(segment.data["file"], "base64://" + base64.b64encode(b"image").decode())
        self.assertEqual(cs._last_sent_by_scope, {"user_202": "other"})
        self.assert_no_library()

    async def test_private_chat_two_markers_use_last_only(self):
        result = await self.generate("抱一下[STICKER:安慰][STICKER:头像/hug]", event=self.private)
        await self.deliver(result, self.private)
        self.make.assert_awaited_once_with(self.bot, self.private, key="hug")
        self.bot.send.assert_awaited_once()
        self.assert_no_library()

    async def test_reject_unknown_key_account_path_and_command_like_reply(self):
        for raw in ("试试[STICKER:头像/../file]", "试试[STICKER:头像/roll 10001]",
                    "试试[STICKER:头像/unknown]", "/帮助[STICKER:头像/hug]"):
            await self.deliver(await self.generate(raw))
        self.make.assert_not_awaited()
        self.bot.send.assert_not_awaited()
        self.assert_no_library()

    async def test_placeholder_command_directed_and_drawing_cannot_trigger(self):
        await self.deliver(await self.generate("[STICKER:头像/petpet]"))
        self.save.assert_not_called()
        for options in ({"natural": False}, {"use_persona": False}, {"directed_target": "202"},
                        {"imagine_prompt": "画只猫"}):
            await self.deliver(await self.generate(**options))
            self.assertNotIn("[STICKER:头像/petpet]", str(self.model.await_args.args[1]))
        self.assert_no_library()
        self.make.assert_not_awaited()
        self.bot.send.assert_not_awaited()

    async def test_settings_disable_before_and_after_selection(self):
        for name in ("STICKER_REPLY_ENABLED", "AI_CHAT_AVATAR_MEME_ENABLED"):
            with patch.dict("os.environ", {name: "off"}):
                await self.deliver(await self.generate())
                self.assertNotIn("[STICKER:头像/petpet]", str(self.model.await_args.args[1]))
            result = await self.generate()
            # NoneBot 会将 .env 里的 0 和 false 解析为数字或布尔值。
            with patch.object(nonebot.get_driver().config, name.lower(), 0, create=True):
                await self.deliver(result)
        self.make.assert_not_awaited()
        self.bot.send.assert_not_awaited()
        self.assert_no_library()

    async def test_denied_or_generation_or_delivery_failure_keeps_text(self):
        result = await self.generate()
        self.make.side_effect = [None, OSError("图片不可用"), b"image"]
        self.bot.send.side_effect = OSError("QQ 不可用")
        for _ in range(3):
            await self.deliver(result)
        self.bot.send.assert_awaited_once()
        self.assertEqual(result.reply, "出发咯")
        self.assertEqual(cs._last_sent_by_scope["group_102"], "old")
        self.assert_no_library()

    async def test_cancelled_during_generation_propagates(self):
        self.make.side_effect = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await self.deliver(await self.generate())
        self.bot.send.assert_not_awaited()

    async def test_ordinary_sticker_keeps_existing_selection_and_sender(self):
        result = await self.generate("好呀[STICKER:笑]")
        await self.deliver(result)
        self.cc.assert_awaited_once()
        self.align.assert_awaited_once()
        self.library.assert_awaited_once_with(self.bot, self.group, "cat")
        self.make.assert_not_awaited()
        self.bot.send.assert_not_awaited()
