"""用真实 OneBot 通知和模拟 QQ 接口验证回戳，隔离群配置、头像与模板。"""

import asyncio
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, call, patch

import nonebot
from nonebot.adapters.onebot.v11 import Message, MessageSegment, PokeNotifyEvent

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init(_env_file=None, driver="~fastapi", command_start={"/"})

from src.plugins import poke_back


def poke(group=202, sender=101, account=11, target=None):
    return PokeNotifyEvent(
        time=1, self_id=account, post_type="notice", notice_type="notify",
        sub_type="poke", user_id=sender, group_id=group,
        target_id=account if target is None else target,
    )


class PokeAvatarTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot = SimpleNamespace(
            call_api=AsyncMock(), send_group_msg=AsyncMock(), send_private_msg=AsyncMock()
        )
        self.make = AsyncMock(return_value=b"GIF89a-test")
        self.message = Message(MessageSegment.image(self.make.return_value))
        self.enterContext(patch.dict(sys.modules, {
            "src.bot_core.avatar_meme": SimpleNamespace(make_avatar_meme=self.make)
        }))
        self.skip = self.enterContext(patch.object(poke_back, "should_skip_push", return_value=False))
        self.enterContext(patch.object(poke_back, "_last_poke", {}))
        self.now = 100
        self.enterContext(patch.object(poke_back, "time", SimpleNamespace(monotonic=lambda: self.now)))

    async def test_group_pokes_once_before_sending_one_image(self):
        event = poke()

        async def generate(bot, source):
            self.assertIs(source, event)
            bot.call_api.assert_awaited_once_with(
                "send_poke", user_id="101", group_id="202", target_id="101"
            )
            return b"GIF89a-test"

        self.make.side_effect = generate
        await asyncio.gather(*(poke_back.handle_poke(event, self.bot) for _ in range(2)))
        self.skip.assert_called_once_with(202, "poke_back")
        self.make.assert_awaited_once_with(self.bot, event)
        self.bot.send_group_msg.assert_awaited_once_with(group_id=202, message=self.message)
        self.bot.send_private_msg.assert_not_awaited()

    async def test_private_poke_only_uses_senders_private_chat(self):
        event = poke(group=None)
        await poke_back.handle_poke(event, self.bot)
        self.bot.call_api.assert_awaited_once_with("send_poke", user_id="101")
        self.skip.assert_not_called()
        self.make.assert_awaited_once_with(self.bot, event)
        self.bot.send_private_msg.assert_awaited_once_with(user_id=101, message=self.message)
        self.bot.send_group_msg.assert_not_awaited()

    async def test_cooldown_isolated_by_account_chat_and_sender(self):
        for event in (poke(), poke(group=None), poke(group=303), poke(sender=102), poke(account=12)):
            await poke_back.handle_poke(event, self.bot)
        self.now += 29
        await poke_back.handle_poke(poke(), self.bot)
        self.assertEqual(self.make.await_count, 5)
        self.now += 1
        await poke_back.handle_poke(poke(), self.bot)
        self.assertEqual(self.make.await_count, 6)
        self.assertEqual(self.bot.call_api.await_count, 6)
        self.assertEqual(self.bot.send_group_msg.await_args_list, [
            call(group_id=group, message=self.message) for group in (202, 303, 202, 202, 202)
        ])

    async def test_ignore_pokes_to_others_and_self_echo(self):
        await poke_back.handle_poke(poke(target=404), self.bot)
        await poke_back.handle_poke(poke(sender=11), self.bot)
        self.bot.call_api.assert_not_awaited()
        self.make.assert_not_awaited()
        self.assertFalse(poke_back._last_poke)

    async def test_quiet_or_disabled_group_keeps_original_poke_only(self):
        self.skip.return_value = True
        await poke_back.handle_poke(poke(), self.bot)
        self.bot.call_api.assert_awaited_once()
        self.make.assert_not_awaited()
        self.bot.send_group_msg.assert_not_awaited()
        self.bot.send_private_msg.assert_not_awaited()

    async def test_unavailable_or_failed_generation_never_sends_error(self):
        self.make.side_effect = [None, OSError("offline")]
        await poke_back.handle_poke(poke(), self.bot)
        await poke_back.handle_poke(poke(group=None), self.bot)
        self.assertEqual(self.bot.call_api.await_count, 2)
        self.assertEqual(self.make.await_count, 2)
        self.bot.send_group_msg.assert_not_awaited()
        self.bot.send_private_msg.assert_not_awaited()

    async def test_failed_delivery_never_retries_or_switches_to_private(self):
        self.bot.send_group_msg.side_effect = TimeoutError()
        await poke_back.handle_poke(poke(), self.bot)
        await poke_back.handle_poke(poke(), self.bot)
        self.bot.call_api.assert_awaited_once()
        self.make.assert_awaited_once()
        self.bot.send_group_msg.assert_awaited_once()
        self.bot.send_private_msg.assert_not_awaited()

    async def test_failed_poke_respects_cooldown_and_skips_generation(self):
        self.bot.call_api.side_effect = OSError("offline")
        await poke_back.handle_poke(poke(), self.bot)
        await poke_back.handle_poke(poke(), self.bot)
        self.bot.call_api.assert_awaited_once()
        self.make.assert_not_awaited()

    async def test_cancellation_propagates_without_fallback(self):
        self.make.side_effect = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await poke_back.handle_poke(poke(), self.bot)
        self.bot.call_api.assert_awaited_once()
        self.bot.send_group_msg.assert_not_awaited()
        self.bot.send_private_msg.assert_not_awaited()
