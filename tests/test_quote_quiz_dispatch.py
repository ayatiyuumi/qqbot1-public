"""真实 NoneBot 命令分发，使用模拟 OneBot API、测试群和独立题库。"""

import asyncio
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import nonebot
from nonebot.adapters.onebot.v11 import (
    Adapter, Bot, GroupDecreaseNoticeEvent, GroupMessageEvent, GroupRecallNoticeEvent,
    Message, MessageSegment, PrivateMessageEvent,
)
from nonebot.message import handle_event

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init(log_level="WARNING")
    nonebot.get_driver().register_adapter(Adapter)

for plugin in ("group_settings", "whitelist", "quote_quiz", "answer_book", "group_quotes"):
    if not nonebot.get_plugin(plugin):
        nonebot.load_plugin("src.plugins." + plugin)

from src import command_access, group_settings_access
from src.bot_core import debug_trace
from src.plugins.group_settings import config
from src.plugins.quote_quiz import game, handlers, history, store
from src.plugins.quote_quiz.questions import LETTERS

SCOPE = (999, 70)


def event(text, uid=11, *, group=70, role="member", mid=100, **kwargs):
    message = Message(text)
    if not message:
        message.append(MessageSegment.text(""))
    common = dict(time=int(time.time()), self_id=999, post_type="message", user_id=uid,
                  message_id=mid, message=message, original_message=message, raw_message=str(message),
                  font=0, sender={"user_id": uid, "nickname": f"玩家{uid}", "role": role})
    if group is None:
        return PrivateMessageEvent(**common, message_type="private", sub_type="friend")
    return GroupMessageEvent(**common, message_type="group", sub_type="normal", group_id=group, **kwargs)


def reply(uid=11, group=70, mid=5):
    return dict(time=int(time.time()) - 30, message_type="group", message_id=mid, real_id=mid,
                sender={"user_id": uid}, group_id=group, message=Message("我今天保证不熬夜"))


class DispatchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        root = Path(self.folder.name)
        self.groups = {}
        for target, key, value in [
            (store, "ROOT", root / "game"), (history, "DATABASE", root / "no.db"),
            (debug_trace, "ROOT", root / "trace"), (config, "_data", {"groups": self.groups}),
            (group_settings_access, "_load_groups", lambda: self.groups),
            (command_access, "load_config", lambda _: {}),
        ]:
            self.enterContext(patch.object(target, key, value))
        self.sent = []
        self.bot = Bot(Adapter(nonebot.get_driver()), "999")

        async def api(bot, api, **data):
            self.assertIn(api, {"send_group_msg", "send_msg"})
            self.sent.append(data)
            return {"message_id": len(self.sent)}

        self.enterContext(patch.object(Adapter, "_call_api", side_effect=api))
        self.addAsyncCleanup(game.shutdown)

    async def send(self, *args, **kwargs):
        before = len(self.sent)
        await handle_event(self.bot, event(*args, **kwargs))
        return "\n".join(str(call["message"]) for call in self.sent[before:])

    async def test_plugin_identity_and_private_entry(self):
        self.assertEqual(handlers.quiz.plugin_name, "quote_quiz")
        self.assertEqual(handlers.quick.plugin_name, "quote_quiz")
        self.assertIn("只能在群里", await self.send("/猜群友 同意历史", group=None))
        self.assertFalse(store.ROOT.exists())
        self.assertIn("请在群里", await self.send("/答 A", group=None))
        self.assertFalse(game.active)

    async def test_longer_commands_still_go_to_their_own_plugins(self):
        from src.plugins.group_quotes import store as quotes
        from src.plugins.answer_book import handlers as book
        with (patch.object(book, "_last_used", {}),
              patch.object(quotes, "pick_quote", return_value=None)):
            self.assertIn("答案之书", await self.send("/答案之书 帮助"))
            self.assertIn("语录加", await self.send("/语录"))
        self.assertFalse(game.active)
        self.assertFalse(store.ROOT.exists())

    async def test_demo_real_commands_bare_letters_and_once_only(self):
        with patch.object(history, "load_bank", side_effect=AssertionError("demo read history")):
            self.assertIn("虚构", await self.send("/谁说的 试玩 文字"))
        session = game.active[SCOPE]
        correct = LETTERS[session.current.answer]
        self.assertEqual(await self.send(correct.lower(), 22), "")
        self.assertIn("第一次", await self.send("/答 A", 22))
        self.assertIn("已记下", await self.send("/答题 " + correct, 33))
        self.assertIn("只有发起人", await self.send("/猜群友 揭晓", 22))
        outcome = await self.send("/猜群友 揭晓")
        self.assertIn("2/2 人答对", outcome)
        self.assertIn("2/3", outcome)
        self.assertIn("玩家22", await self.send("/猜群友 排行"))
        self.assertIn("本局排行", await self.send("/猜群友 结束", 44, role="admin"))
        self.assertFalse(game.active)
        self.assertFalse(store.ROOT.exists())
        self.assertEqual(await self.send("B"), "")

    async def test_unrelated_messages_no_other_group_or_stale_quoted_vote(self):
        await self.send("/猜群友 试玩 文字")
        for text in ("今天选A", "AA", "", "a\nB", MessageSegment.image(b"mock") + "A"):
            await self.send(text)
        await self.send("a", group=80)
        await self.send("C", reply=reply(999, mid=1000))
        await self.send("B", uid=999)
        self.assertEqual(game.active[SCOPE].votes, {})
        await self.send("Ｃ")
        self.assertEqual(game.active[SCOPE].votes, {11: 2})

    async def test_opt_in_requires_exact_text_and_manual_has_no_history_access(self):
        for cmd in ("/猜群友", "/猜群友 授权", "/猜群友 同意历史 22", "/猜群友 同意历史" + MessageSegment.at(22)):
            await self.send(cmd)
        self.assertEqual(store.read(SCOPE), {})
        self.assertIn("仍未授权", await self.send("/猜群友 投稿 这把真是最后一把"))
        self.assertIn("仍未授权", await self.send("/猜群友 投稿 令我惊讶的操作", uid=22))
        with patch.object(history, "sqlite3", wraps=history.sqlite3) as database:
            self.assertIn("2 人", await self.send("/猜群友 题库"))
            self.assertIn("最后一把", await self.send("/猜群友 年度总结"))
            self.assertIn("猜人", await self.send("/猜群友 猜人 1 文字"))
            database.connect.assert_not_called()
        self.assertIn("不再揭晓", await self.send("/猜群友 退出"))
        self.assertFalse(game.active)
        self.assertEqual(list(store.read(SCOPE)), [22])
        self.assertIn("已同意", await self.send("/猜群友 同意历史", uid=22))
        self.assertTrue(store.read(SCOPE)[22]["history"])
        self.assertIn("暂不可用", await self.send("/猜群友 题库"))
        self.assertIn("撤销", await self.send("/猜群友 退出", uid=22))
        self.assertEqual(store.read(SCOPE), {})

    async def test_cannot_attribute_other_people_or_other_groups(self):
        for sample in [reply(22), reply(group=80), {**reply(), "message_type": "private"},
                       {**reply(), "message": Message(MessageSegment.image(b"sample"))},
                       {**reply(), "group_id": None}]:
            self.assertIn("引用本人", await self.send("/猜群友 投稿", reply=sample))
        self.assertFalse(store.ROOT.exists())
        self.assertIn("第 1 句", await self.send("/猜群友 投稿", reply=reply()))
        self.assertEqual(store.read(SCOPE)[11]["posts"][0]["mid"], 5)

    async def test_failed_withdraw_disarms_game_and_can_be_retried(self):
        await self.send("/猜群友 投稿", reply=reply())
        await self.send("/猜群友 投稿 今晚这把我来开", 22)
        await self.send("/猜群友 猜原话 文字")
        original = store.path_for(SCOPE).read_bytes()
        with patch.object(store, "atomic_write_json", side_effect=OSError("synthetic")):
            result = await self.send("/猜群友 退出")
            self.assertNotIn(SCOPE, game.active)
            self.assertIn("未保存", result)
            self.assertIn("本局已停止", result)
            self.assertNotIn(11, history.load_bank(SCOPE).names)
            self.assertEqual(store.path_for(SCOPE).read_bytes(), original)
        self.assertIn("已撤销", await self.send("/猜群友 退出"))
        self.assertNotIn(11, store.read(SCOPE))

    async def test_disabled_quiz_still_honours_recall_without_sending(self):
        await self.send("/猜群友 投稿", reply=reply())
        self.groups["group_70"] = {"disabled_plugins": ["quote_quiz"]}
        before = len(self.sent)
        await handle_event(self.bot, GroupRecallNoticeEvent(
            time=int(time.time()), self_id=999, group_id=70, post_type="notice", operator_id=11,
            notice_type="group_recall", user_id=11, message_id=5,
        ))
        self.assertEqual(len(self.sent), before)
        self.assertEqual(store.read(SCOPE)[11]["posts"], [])
        self.assertEqual(await self.send("/猜群友 试玩"), "")

    async def test_string_receipt_does_not_reject_a_reply_to_the_current_question(self):
        await self.send("/猜群友 试玩 文字")
        session = game.active[SCOPE]
        session.message_id = "123456789123456789"
        await self.send("A", reply=reply(999, mid=123456789123456789))
        self.assertEqual(session.votes, {11: 0})
        await self.send("/答 B", 22, reply=reply(999, mid=123456789123456788))
        self.assertEqual(session.votes, {11: 0})

    async def test_decrease_and_recall_notice_stop_authorized_content(self):
        await self.send("/猜群友 投稿", reply=reply())
        await self.send("/猜群友 投稿 今晚这把我来开", 22)
        await self.send("/猜群友 猜原话 文字")
        self.assertIn(SCOPE, game.active)
        notice = dict(time=int(time.time()), self_id=999, group_id=70, post_type="notice", operator_id=11)
        await handle_event(self.bot, GroupRecallNoticeEvent(
            **notice, notice_type="group_recall", user_id=11, message_id=5))
        self.assertNotIn(SCOPE, game.active)
        self.assertEqual(store.read(SCOPE)[11]["posts"], [])
        await handle_event(self.bot, GroupDecreaseNoticeEvent(
            **notice, notice_type="group_decrease", user_id=22, sub_type="leave"))
        self.assertNotIn(22, store.read(SCOPE))

    async def test_group_switch_quiet_and_whitelist(self):
        self.groups["group_70"] = {"disabled_plugins": ["quote_quiz"]}
        self.assertEqual(await self.send("/猜群友 试玩 文字"), "")
        self.groups["group_70"] = {"quiet_until": time.time() + 30}
        self.assertEqual(await self.send("/猜群友 试玩 文字"), "")
        self.groups.clear()
        self.assertFalse(game.active)
        from src import runtime_control
        from src.plugins import whitelist
        allowed = {"quote_quiz": [11]}
        with (patch.object(runtime_control, "load_config", return_value=allowed),
              patch.object(whitelist, "_load_config", return_value=allowed),
              patch.object(command_access, "load_config", return_value=allowed)):
            self.assertEqual(await self.send("/猜群友 试玩 文字", 22), "")
            await self.send("/猜群友 试玩 文字")
            await self.send("B", 22)
            await self.send("/答 C", 22)
            self.assertEqual(game.active[SCOPE].votes, {})
            await self.send("A")
            self.assertEqual(game.active[SCOPE].votes, {11: 0})

    async def test_concurrent_starts_one_per_group_and_separate_other_group(self):
        results = await asyncio.gather(self.send("/猜群友 试玩 文字"), self.send("/猜群友 试玩 文字", 22))
        self.assertIn("正在答", "".join(results))
        self.assertEqual(len(game.active), 1)
        await self.send("/猜群友 试玩 文字", group=71)
        self.assertEqual(set(game.active), {(999, 70), (999, 71)})
        await self.send("A")
        self.assertFalse(game.active[999, 71].votes)
        self.assertEqual(game.active[SCOPE].votes, {11: 0})

    async def test_simultaneous_votes_count_one_per_player(self):
        await self.send("/猜群友 试玩 1 文字")
        current = game.active[SCOPE]
        choice = LETTERS[current.current.answer]
        await asyncio.gather(*(self.send(choice, uid=uid, mid=mid)
                               for mid, uid in enumerate([*range(12, 24)] * 2, 300)))
        self.assertEqual(len(current.votes), 12)
        outcome = await self.send("/猜群友 揭晓")
        self.assertIn("12/12 人答对", outcome)
        self.assertEqual(sum(current.points.values()), 12)
        self.assertFalse(game.active)

    async def test_two_early_reveals_do_not_settle_the_following_question(self):
        await self.send("/猜群友 试玩 文字")
        await self.send("A", uid=22)
        started, release = asyncio.Event(), asyncio.Event()
        normal_send = game._send

        async def delay(bot, scope, message):
            if "揭晓" in str(message):
                started.set()
                await release.wait()
            return await normal_send(bot, scope, message)

        with patch.object(game, "_send", side_effect=delay):
            first = asyncio.create_task(self.send("/猜群友 揭晓"))
            await asyncio.wait_for(started.wait(), 3)
            try:
                await asyncio.wait_for(self.send("/猜群友 揭晓", 22, role="admin"), 3)
            finally:
                release.set()
                await first
        self.assertEqual(game.active[SCOPE].index, 1)
        self.assertEqual(sum("揭晓" in str(msg["message"]) for msg in self.sent), 1)

    async def test_unrelated_recall_does_not_abort_authorized_game(self):
        await self.send("/猜群友 投稿 我去洗把脸", 11)
        await self.send("/猜群友 投稿 今晚这把我来开", 22, mid=101)
        await self.send("/猜群友 同意历史", 11)
        await self.send("/猜群友 猜人 文字")
        await handle_event(self.bot, GroupRecallNoticeEvent(
            time=int(time.time()), self_id=999, group_id=70, post_type="notice", operator_id=11,
            notice_type="group_recall", user_id=11, message_id=300))
        self.assertIn(SCOPE, game.active)
        self.assertIn(300, store.read(SCOPE)[11]["excluded"])
