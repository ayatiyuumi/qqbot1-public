"""用合成群消息核对旁听、提示词和续话快照，摘要、档案和群梗均在内存模拟。"""

import tempfile
import time
import unittest
from collections import deque
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, GroupMessageEvent, PrivateMessageEvent


def setUpModule():
    global config, group_context, group_diary, group_memes, group_roster
    folder = unittest.enterModuleContext(tempfile.TemporaryDirectory())
    db = Path(folder) / "ai_chat.db"
    unittest.enterModuleContext(patch.dict("os.environ", {"AI_CHAT_DB": str(db)}))
    try:
        nonebot.get_driver()
    except ValueError:
        nonebot.init(_env_file=None)
        nonebot.get_driver().register_adapter(Adapter)
    from src.bot_core import group_memes, sqlite_store
    unittest.enterModuleContext(patch.object(sqlite_store, "DEFAULT_DB", db))
    unittest.addModuleCleanup(sqlite_store.close_all)
    exists = Path.exists
    with (
        patch("src.command_registry._load_commands", return_value={}),
        patch.object(Path, "exists", lambda p: p.name not in {"models.json", "chat_history.json"} and exists(p)),
    ):
        from src.plugins.ai_chat import config, group_context, group_diary, group_roster


class GroupContextRenderTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.event = GroupMessageEvent.model_construct(group_id=310, message_id=99, user_id=10001, self_id=90001)
        self.now = time.time()
        self.time_label = datetime.fromtimestamp(self.now).strftime("%H:%M")
        self.enterContext(patch.dict(group_context._group_buffer, clear=True))
        self.enterContext(patch.dict(group_context._speakers, clear=True))
        self.enterContext(patch.multiple(
            config, GROUP_CONTEXT_MAX_CHARS=2000, GROUP_CONTEXT_MAX_MESSAGES=10,
            GROUP_CONTEXT_MAX_AGE_SECONDS=3600, GROUP_DIARY_INJECT=True,
            GROUP_ROSTER_INJECT=True, GROUP_MEMES_INJECT=True,
        ))
        self.fold = self.enterContext(patch.object(group_diary, "fold_entries"))
        self.diary = self.enterContext(patch.object(group_diary, "format_diary", return_value=""))
        self.roster = self.enterContext(patch.object(group_roster, "format_roster", return_value=""))
        self.tags = self.enterContext(patch.object(group_memes, "format_tags", return_value=""))
        self.enterContext(patch.object(group_roster, "diary_name_accounts", return_value=({}, {})))

    def add(self, message_id, text, *, group=310, **fields):
        queue = group_context._group_buffer.setdefault(group, deque(maxlen=config.GROUP_CONTEXT_MAX_MESSAGES))
        entry = {
            "message_id": message_id, "timestamp": self.now, "text": text,
            "user_id": 10001, "name": "小松", "image": "", **fields,
        }
        queue.append(entry)
        return entry

    async def test_current_merged_and_same_user_history_are_excluded_together(self):
        repeated = "今天晚上我们去哪里吃饭"
        self.add(1, repeated)
        self.add(2, repeated, user_id=10002, name="小夏")
        self.add(3, "好啊")
        self.add(4, "合并的第一句")
        self.add("5", "合并的第二句")
        self.add("99", "这次提问")
        self.add(6, "另一个群的内容", group=311)
        result = await group_context.build_group_context(
            self.event, skip_message_ids={"4", "5"}, skip_user_texts={"10001": [repeated, "好啊"]},
        )
        self.assertEqual(result.splitlines(), [
            "【当前群近期公开聊天】",
            f"[{self.time_label}] 小夏（QQ：10002）：{repeated}",
            f"[{self.time_label}] 小松（QQ：10001）：好啊",
        ])

    async def test_fill_bare_mentions_without_guessing_between_same_names(self):
        self.add(1, "请 @QQ：10002 看看 @原名（QQ：10003） 的消息")
        self.add(2, "在", user_id=10002, name="小夏")
        self.add(3, "我也在", user_id=10004, name="小夏")
        group_context.remember_speaker(311, 10002, "另一个群的名片")
        group_context.remember_speaker(310, 10003, "新名")
        result = await group_context.build_group_context(self.event)
        self.assertIn("请 @小夏（QQ：10002） 看看 @原名（QQ：10003） 的消息", result)
        unique, ambiguous = group_context.identity_partitions(310)
        self.assertNotIn("小夏", unique)
        self.assertEqual(set(ambiguous["小夏"]), {"10002", "10004"})
        self.assertNotIn("小夏", self.roster.call_args.kwargs["name_to_qq"])
        self.assertIn("小夏", self.roster.call_args.kwargs["ambiguous"])

    async def test_image_placeholders_description_and_bot_text_keep_message_order(self):
        self.add(1, "", image="图片")
        self.add(2, "看这里", image="图片")
        self.add(3, "找到了", from_bot=True, user_id=90001)
        group_context.remember_image_description(310, "2", "两只猫")
        result = await group_context.build_group_context(self.event)
        self.assertEqual(result.splitlines()[1:], [
            f"[{self.time_label}] 小松（QQ：10001）：[图片，未识别]",
            f"[{self.time_label}] 小松（QQ：10001）：看这里　[图片识别：两只猫]",
            f"[{self.time_label}] 你发出：找到了",
        ])

    async def test_budget_keeps_newest_whole_line_and_preserves_extras(self):
        self.add(1, "前一句")
        self.add(2, "最后一句")
        self.diary.return_value = "近日摘要"
        self.roster.return_value = "成员档案"
        self.tags.return_value = "群梗"
        latest = f"[{self.time_label}] 小松（QQ：10001）：最后一句"
        config.GROUP_CONTEXT_MAX_CHARS = len(latest)
        result = await group_context.build_group_context(self.event)
        self.assertEqual(result.splitlines(), ["【当前群近期公开聊天】", latest, "近日摘要", "成员档案", "群梗"])
        config.GROUP_CONTEXT_MAX_CHARS -= 1
        self.assertEqual(await group_context.build_group_context(self.event), "近日摘要\n成员档案\n群梗")

    async def test_unavailable_diary_does_not_hide_other_extras_with_no_messages(self):
        self.diary.side_effect = OSError("模拟摘要暂不可读")
        self.roster.return_value = "成员档案"
        self.tags.return_value = "群梗"
        self.assertEqual(await group_context.build_group_context(self.event), "成员档案\n群梗")

    def test_snapshot_takes_last_text_lines_without_images_current_message_or_extras(self):
        self.add(1, "更早的内容")
        self.add(2, "稍等一下")
        self.add(3, "好的", from_bot=True, user_id=90001)
        self.add(4, "", image="图片")
        self.add("99", "当前消息")
        result = group_context.recent_chat_snapshot(self.event, limit=2)
        self.assertEqual(result, "小松（QQ：10001）：稍等一下\n你发出：好的")
        self.diary.assert_not_called()
        self.roster.assert_not_called()
        self.tags.assert_not_called()

    async def test_private_event_never_reads_group_with_same_number(self):
        self.add(1, "只属于这个群")
        event = PrivateMessageEvent.model_construct(self_id=90001, user_id=310, message_id=70)
        self.assertEqual(await group_context.build_group_context(event), "")
        self.assertEqual(group_context.recent_chat_snapshot(event), "")
        self.diary.assert_not_called()
        self.roster.assert_not_called()
        self.tags.assert_not_called()

    async def test_expired_and_undated_entries_are_folded_only_once(self):
        expired = self.add(1, "已过期", timestamp=self.now - 4000)
        undated = self.add(2, "旧格式")
        del undated["timestamp"]
        self.add(3, "仍在窗口内")
        self.add(4, "其他群", group=311, timestamp=self.now - 4000)
        result = await group_context.build_group_context(self.event)
        self.assertIn("仍在窗口内", result)
        self.assertNotIn("已过期", result)
        self.assertNotIn("旧格式", result)
        self.assertEqual(group_context.recent_chat_snapshot(self.event), "小松（QQ：10001）：仍在窗口内")
        self.fold.assert_called_once_with(310, [expired, undated])

    def test_mention_of_one_person_does_not_make_a_shared_nickname_unique(self):
        self.add(1, "我说的是 @小夏（QQ：10002）")
        self.add(2, "在", name="小夏", user_id=10002)
        self.add(3, "我也在", name="小夏", user_id=10003)
        names = group_context.recent_name_accounts(310)
        self.assertNotIn("小夏", names)
        self.assertEqual(names["小松"], "10001")

    async def test_name_lookup_does_not_repeat_for_every_chat_line(self):
        for mid in range(10):
            self.add(mid + 1, "好 @QQ：10001")
        with patch.object(group_context, "known_speaker_names", wraps=group_context.known_speaker_names) as names:
            result = await group_context.build_group_context(self.event)
        self.assertEqual(result.count("@小松（QQ：10001）"), 10)
        names.assert_called_once_with(310)

    def test_emoji_reaction_and_own_send_fold_each_evicted_message_once(self):
        config.GROUP_CONTEXT_MAX_MESSAGES = 2
        first = self.add(1, "第一句")
        second = self.add(2, "第二句")
        group_context.record_emoji_reaction(group_id=310, user_id=10002, message_id=2, emoji_id=14, name="小夏")
        self.fold.assert_called_once_with(310, [first])
        group_context.note_own_send(SimpleNamespace(self_id=90001), "send_group_msg",
                                    {"group_id": 310, "message": "知道了"}, {"message_id": 3})
        self.assertEqual(self.fold.call_count, 2)
        self.fold.assert_called_with(310, [second])
        snapshot = group_context.recent_chat_snapshot(self.event)
        self.assertIn("给消息 2 贴了表情", snapshot)
        self.assertTrue(snapshot.endswith("你发出：知道了"))
