"""限时答题的计分、单次结算、停机清理、发图回退与本群开关。"""

import asyncio
import json
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, Bot, Message
from nonebot.adapters.onebot.v11.exception import ActionFailed

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init(log_level="WARNING")
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.quote_quiz import cards, game, questions

SCOPE = (999, 70)


class GameTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.send = AsyncMock(return_value={"message_id": 108})
        self.bot = SimpleNamespace(send_group_msg=self.send)
        self.session = game.Game(11, questions.demo_questions(), set(), demo=True, text_only=True)
        self.skip = self.enterContext(patch.object(game, "should_skip_push", return_value=False))
        self.addAsyncCleanup(game.shutdown)

    def messages(self):
        return [call.kwargs["message"] for call in self.send.await_args_list]

    async def test_timeout_auto_advance_then_empty_round_stops(self):
        with patch.object(cards, "SECONDS", 0.05):
            await game.start(self.bot, SCOPE, self.session)
            first = self.session.timer
            selected = questions.LETTERS[self.session.current.answer]
            self.session.vote(11, "小明", selected)
            self.session.vote(22, "小明", selected)
            await asyncio.wait_for(first, 2)
            self.assertIsNot(self.session.timer, first)
            self.assertEqual(self.session.index, 1)
            self.assertEqual(self.session.points, {11: 1, 22: 1})
            await asyncio.wait_for(self.session.timer, 2)
        self.assertFalse(game.active)
        self.assertEqual(len(self.messages()), 4)
        self.assertIn("无人作答", str(self.messages()[-1]))
        self.assertIn("小明·1", str(self.messages()[-1]))
        self.assertIn("小明·2", str(self.messages()[-1]))
        self.assertNotIn("3/3", str(self.messages()[-1]))
        self.assertTrue(all(call.kwargs["group_id"] == 70 for call in self.send.await_args_list))

    async def test_manual_advance_cancels_timer_and_finishes_exactly_once(self):
        await game.start(self.bot, SCOPE, self.session)
        timer = self.session.timer
        self.session.vote(22, "小白", questions.LETTERS[self.session.current.answer])
        await game.advance(self.bot, SCOPE, self.session, end=True)
        await asyncio.gather(timer, return_exceptions=True)
        await game.advance(self.bot, SCOPE, self.session)
        self.assertTrue(timer.cancelled())
        self.assertFalse(game.active)
        self.assertEqual(self.send.await_count, 2)
        self.assertEqual(self.session.points, {22: 1})

    async def test_expired_vote_and_invalid_or_duplicate_never_add_points(self):
        q = questions.Question("记忆挑战", "说过吗", ("说过", "没说过"), 0, "揭晓", frozenset({11}))
        session = game.Game(11, [q], {11, 22})
        await game.start(self.bot, SCOPE, session)
        self.assertIn("没有提供", session.vote(33, "阿丁", "B"))
        self.assertIn("A / B", session.vote(22, "小方", "D"))
        self.assertIn("已记下", session.vote(22, "小方", "B"))
        self.assertIn("第一次", session.vote(22, "小方", "A"))
        session.vote(11, "小明", "A")
        session.deadline = time.monotonic() - 1
        self.assertIn("没有在收", session.vote(33, "阿丁", "B"))
        await game.advance(self.bot, SCOPE, session)
        self.assertEqual(session.points, {11: 1, 22: 1})
        self.assertEqual(session.attempts, session.points)
        self.assertFalse(game.active)

    async def test_quiet_or_disabled_while_waiting_skips_announcement(self):
        await game.start(self.bot, SCOPE, self.session)
        self.session.vote(11, "玩家", "A")
        self.skip.return_value = True
        await game.advance(self.bot, SCOPE, self.session)
        self.assertFalse(game.active)
        self.assertEqual(self.send.await_count, 1)
        self.skip.assert_called_with(70, "quote_quiz")

    async def test_group_rechecked_between_announcement_and_new_question(self):
        await game.start(self.bot, SCOPE, self.session)
        self.session.vote(11, "玩家", "A")
        self.skip.side_effect = [False, True]
        await game.advance(self.bot, SCOPE, self.session)
        self.assertFalse(game.active)
        self.assertEqual(self.send.await_count, 2)
        self.assertIn("揭晓", str(self.messages()[1]))

    async def test_picture_and_literal_text_fallback_when_qq_rejects_image(self):
        self.session.text_only = False
        self.send.side_effect = [ActionFailed(retcode=100), {"message_id": 567}]
        await game.start(self.bot, SCOPE, self.session)
        picture, fallback = self.messages()
        self.assertIsInstance(picture, Message)
        self.assertEqual([s.type for s in picture], ["image"])
        self.assertTrue(picture[0].data["file"].startswith("base64://"))
        self.assertIsInstance(fallback, Message)
        self.assertEqual([s.type for s in fallback], ["text"])
        self.assertIn("小明", str(fallback))
        self.assertEqual(self.session.message_id, 567)

    async def test_onebot_serializes_first_and_timed_questions_as_arrays(self):
        adapter = Adapter(nonebot.get_driver())
        bot = Bot(adapter, "999")
        wire = []

        async def fake_socket_send(data):
            packet = json.loads(data)
            wire.append(packet)
            asyncio.get_running_loop().call_soon(adapter.json_to_event, {
                "echo": packet["echo"], "status": "ok", "data": {"message_id": len(wire)},
            })

        adapter.connections[bot.self_id] = SimpleNamespace(send=fake_socket_send)
        self.session.text_only = False
        with patch.object(cards, "SECONDS", 0.1):
            await game.start(bot, SCOPE, self.session)
            timer = self.session.timer
            self.session.vote(11, "小明", "B")
            await asyncio.wait_for(timer, 3)
        self.assertEqual(len(wire), 3)
        for packet, kind in zip(wire, ("image", "text", "image")):
            self.assertEqual(packet["action"], "send_group_msg")
            self.assertEqual(packet["params"]["group_id"], 70)
            msg = packet["params"]["message"]
            self.assertIsInstance(msg, list)
            self.assertEqual([seg["type"] for seg in msg], [kind])

    async def test_render_failure_and_cq_like_text_do_not_create_segments(self):
        self.session.text_only = False
        self.session.questions = [questions.Question("猜人", "[CQ:at,qq=all]", ("一", "二"), 1, "解析")]
        with patch.object(cards, "render_card", side_effect=RuntimeError("no fonts")):
            await game.start(self.bot, SCOPE, self.session)
        self.assertEqual(self.send.await_count, 1)
        self.assertEqual([s.type for s in self.messages()[0]], ["text"])
        self.assertIn("[CQ:at,qq=all]", self.messages()[0].extract_plain_text())

    async def test_send_failure_removes_game_and_does_not_retry_uncertain_delivery(self):
        self.send.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            await game.start(self.bot, SCOPE, self.session)
        self.assertEqual(self.send.await_count, 1)
        self.assertFalse(game.active)
        self.send.side_effect = None
        await game.start(self.bot, SCOPE, self.session)
        self.send.side_effect = ActionFailed(retcode=100)
        with self.assertRaises(ActionFailed):
            await game.advance(self.bot, SCOPE, self.session)
        self.assertFalse(game.active)

    async def test_shutdown_disarms_all_timers(self):
        await game.start(self.bot, SCOPE, self.session)
        other = game.Game(22, questions.demo_questions(), set(), text_only=True)
        await game.start(self.bot, (888, 70), other)
        await game.shutdown()
        self.assertTrue(self.session.timer.done())
        self.assertTrue(other.timer.done())
        self.assertFalse(game.active)
        self.assertEqual(len(self.messages()), 2)

    async def test_shutdown_during_first_send_does_not_arm_a_late_timer(self):
        started, release = asyncio.Event(), asyncio.Event()

        async def delay(**kwargs):
            started.set()
            await release.wait()

        self.send.side_effect = delay
        task = asyncio.create_task(game.start(self.bot, SCOPE, self.session))
        await asyncio.wait_for(started.wait(), 3)
        await game.shutdown()
        release.set()
        await task
        self.assertFalse(game.active)
        self.assertIsNone(self.session.timer)
