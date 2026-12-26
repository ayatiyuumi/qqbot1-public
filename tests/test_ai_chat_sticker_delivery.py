"""用临时图库和 SQLite 检查发送结果、最近使用记录与改标目标。"""

import asyncio
import base64
import hashlib
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, GroupMessageEvent, Message, MessageSegment, PrivateMessageEvent


def setUpModule():
    global cs, sqlite_store, vision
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
        from src.plugins.ai_chat import contextual_sticker as cs, vision


def group_event(group=101, user=201):
    return GroupMessageEvent.model_construct(group_id=group, user_id=user, message=Message())


class StickerDeliveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        bank = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.multiple(
            cs, _BANK_DIR=bank, _IMAGES_DIR=bank / "images", _DB_FILE=bank / "stickers.db",
            _INDEX_FILE=bank / "index.json", _index_loaded=False, _index={"items": []},
            _recent_ids=[], _last_sent_by_scope={}, _index_lock=asyncio.Lock(),
        ))
        self.addCleanup(sqlite_store.close_all)
        self.enterContext(patch.object(cs, "_ensure_backfill"))
        self.enterContext(patch.object(cs.config, "_env_setting", return_value=""))
        self.enterContext(patch.object(cs.config, "STICKER_REPLY_ENABLED", True))
        self.choose = self.enterContext(patch.object(cs, "choose_sticker_async", return_value=None))
        self.bot = SimpleNamespace(send=AsyncMock())
        self.group = group_event()
        self.private = PrivateMessageEvent.model_construct(user_id=101, message=Message())
        cs._load_index()
        for sid in ("cat", "dog", "duck"):
            data = sid.encode()
            (cs._IMAGES_DIR / f"{sid}.png").write_bytes(data)
            cs._index["items"].append({
                "id": sid, "hash": hashlib.md5(data).hexdigest(), "filename": f"{sid}.png",
                "caption": "开心", "text": "这是一行超过十个字的表情文字",
            })
        self.cat = cs._index["items"][0]
        cs._save_index()

    def assert_no_delivery(self):
        self.assertEqual(cs._recent_ids, [])
        self.assertEqual(cs._last_sent_by_scope, {})
        self.assertNotIn("last_used_at", self.cat)
        self.assertEqual(cs.sticker_usage_stats(), {})

    async def test_rejected_uri_then_bytes_counts_only_one_delivery(self):
        self.bot.send.side_effect = [OSError("拒绝本地路径"), None]
        self.choose.return_value = self.cat
        self.assertTrue(await cs.maybe_send_contextual_sticker(self.bot, self.group, "来了", query="开心"))
        self.choose.assert_awaited_once_with("开心", fallback_any=False)
        first, second = self.bot.send.await_args_list
        custom, plain = first.args[1][0], second.args[1][0]
        self.assertEqual(custom.data["sub_type"], 1)
        self.assertEqual(custom.data["summary"], self.cat["text"][:10])
        self.assertEqual(plain.data["file"], "base64://" + base64.b64encode(b"cat").decode())
        self.assertEqual(cs._recent_ids, ["cat"])
        self.assertEqual(cs.sticker_usage_stats(), {"cat": {
            "use_count": 1, "last_scope": "group_101", "last_used_at": self.cat["last_used_at"],
        }})

    async def test_disabled_while_sending_does_not_retry_with_bytes(self):
        async def disable_and_fail(event, message):
            cs.set_sticker_disabled("cat", True)
            raise OSError("拒绝本地路径")

        self.bot.send.side_effect = disable_and_fail
        self.assertFalse(await cs.send_chosen_sticker(self.bot, self.group, "cat"))
        self.assertEqual(self.bot.send.await_count, 1)
        self.assert_no_delivery()

    async def test_both_attempts_fail_without_replacing_previous_target(self):
        self.assertTrue(await cs.send_chosen_sticker(self.bot, self.group, "dog"))
        previous = cs.sticker_usage_stats()
        self.bot.send.reset_mock()
        self.bot.send.side_effect = OSError("模拟失败")
        self.assertFalse(await cs.send_chosen_sticker(self.bot, self.group, "cat"))
        self.assertEqual(self.bot.send.await_count, 2)
        self.assertEqual(cs._recent_ids, ["dog"])
        self.assertEqual((await cs.resolve_sticker_item(self.group))["id"], "dog")
        self.assertEqual(cs.sticker_usage_stats(), previous)
        self.assertNotIn("last_used_at", self.cat)

    async def test_cancellation_propagates_on_either_attempt(self):
        for attempts in ([asyncio.CancelledError()], [OSError(), asyncio.CancelledError()]):
            with self.subTest(attempts=len(attempts)):
                self.bot.send.reset_mock()
                self.bot.send.side_effect = attempts
                with self.assertRaises(asyncio.CancelledError):
                    await cs.send_chosen_sticker(self.bot, self.group, "cat")
                self.assertEqual(self.bot.send.await_count, len(attempts))
                self.assert_no_delivery()

    async def test_selected_sticker_is_rechecked_without_substitution(self):
        for change in ({"disabled": True}, {"pending": True}, {"filename": "missing.png"}):
            with self.subTest(change=change), patch.dict(self.cat, change):
                self.assertFalse(await cs.send_chosen_sticker(self.bot, self.group, "cat"))
        self.assertFalse(await cs.send_chosen_sticker(self.bot, self.group, "unknown"))
        self.choose.assert_not_awaited()
        self.bot.send.assert_not_awaited()
        self.assert_no_delivery()

    async def test_disabled_and_command_like_replies_never_choose_or_send(self):
        with patch.object(cs.config, "STICKER_REPLY_ENABLED", False):
            self.assertFalse(await cs.send_chosen_sticker(self.bot, self.group, "cat"))
            self.assertFalse(await cs.maybe_send_contextual_sticker(self.bot, self.group, "来了", query="开心"))
        self.assertFalse(await cs.maybe_send_contextual_sticker(self.bot, self.group, " /帮助", query="开心"))
        self.choose.assert_not_awaited()
        self.bot.send.assert_not_awaited()
        self.assert_no_delivery()

    async def test_group_and_private_last_sent_targets_are_independent(self):
        await cs.send_chosen_sticker(self.bot, self.group, "cat")
        await cs.send_chosen_sticker(self.bot, self.private, "dog")
        self.assertEqual((await cs.resolve_sticker_item(group_event(user=202)))["id"], "cat")
        self.assertEqual((await cs.resolve_sticker_item(self.private))["id"], "dog")
        self.assertIsNone(await cs.resolve_sticker_item(group_event(group=102)))
        other = PrivateMessageEvent.model_construct(user_id=102, message=Message())
        self.assertIsNone(await cs.resolve_sticker_item(other))

    async def test_attached_then_quoted_image_take_priority_over_last_sent(self):
        await cs.send_chosen_sticker(self.bot, self.group, "duck")
        self.group.message = Message(MessageSegment.image("attached.png"))
        self.group.reply = SimpleNamespace(message=Message(MessageSegment.image("quoted.png")))
        with patch.object(vision, "_get_image_bytes", side_effect=[b"cat", b"dog"]) as read:
            self.assertEqual((await cs.resolve_sticker_item(self.group, self.bot))["id"], "cat")
            read.assert_awaited_once_with(self.bot, self.group.message[0])
            self.group.message = Message()
            self.assertEqual((await cs.resolve_sticker_item(self.group, self.bot))["id"], "dog")
            read.assert_awaited_with(self.bot, self.group.reply.message[0])
        self.assertEqual(cs._last_sent_by_scope, {"group_101": "duck"})

    async def test_recent_queue_limit_does_not_reset_persistent_use_count(self):
        with patch.object(cs, "_RECENT_MAX", 2):
            await cs.send_chosen_sticker(self.bot, self.group, "cat")
            await cs.send_chosen_sticker(self.bot, self.group, "dog")
            await cs.send_chosen_sticker(self.bot, self.private, "cat")
        self.assertEqual(cs._recent_ids, ["dog", "cat"])
        cs._index_loaded = False
        cs._load_index()
        usage = cs.sticker_usage_stats()["cat"]
        self.assertEqual((usage["use_count"], usage["last_scope"]), (2, "user_101"))
        self.assertEqual(usage["last_used_at"], cs._find_by_id("cat")["last_used_at"])
