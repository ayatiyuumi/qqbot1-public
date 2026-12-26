"""用合成 QQ 事件核对 /clrm 的操作范围，清除和保存接口均使用测试替身。"""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call, patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, GroupMessageEvent, Message, PrivateMessageEvent
from nonebot.exception import FinishedException


def setUpModule():
    global admin_console, config, handlers, group_context, group_diary, group_memes
    folder = unittest.enterModuleContext(tempfile.TemporaryDirectory())
    path = Path(folder) / "ai_chat.db"
    unittest.enterModuleContext(patch.dict("os.environ", {"AI_CHAT_DB": str(path)}))
    try:
        nonebot.get_driver()
    except ValueError:
        nonebot.init(_env_file=None)
        nonebot.get_driver().register_adapter(Adapter)
    from src.bot_core import interaction_text, sqlite_store
    unittest.enterModuleContext(patch.object(sqlite_store, "DEFAULT_DB", path))
    unittest.addModuleCleanup(sqlite_store.close_all)
    unittest.enterModuleContext(patch.object(interaction_text, "fill_self_name", return_value="测试"))
    from src import admin_console
    from src.bot_core import group_memes
    exists = Path.exists
    with patch.object(Path, "exists", lambda p: p.name != "models.json" and exists(p)):
        from src.plugins.ai_chat import config, handlers, group_context, group_diary


def message_event(*, group):
    common = dict(
        time=0, self_id=999, post_type="message", user_id=101, message_id=50,
        message=Message("/clrm"), original_message=Message("/clrm"), raw_message="/clrm",
        font=0, sender={"user_id": 101},
    )
    if group:
        return GroupMessageEvent(**common, message_type="group", sub_type="normal", group_id=200)
    return PrivateMessageEvent(**common, message_type="private", sub_type="friend")


class MemoryCommandTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.group = message_event(group=True)
        self.private = message_event(group=False)
        self.history = {self.private.get_session_id(): {}, "other": {"unrelated": True}}
        self.enterContext(patch.object(config, "_history", self.history))
        self.allowed = self.enterContext(patch.object(admin_console, "has_admin_role", return_value=True))
        # 共用一份调用记录，既核对顺序，也检查有没有误清其它层。
        self.writes = Mock()
        for module, attr, name, count in (
            (config, "clear_group_history", "history", 1),
            (group_context, "clear_group_context", "context", 2),
            (group_memes, "clear_group", "memes", 3),
            (group_diary, "clear_group", "diary", 4),
            (config, "save_history", "save", None),
        ):
            method = self.enterContext(patch.object(module, attr, return_value=count))
            self.writes.attach_mock(method, name)

    async def send(self, event, args, *, personal=False):
        matcher = SimpleNamespace(finish=AsyncMock(side_effect=FinishedException))
        self.allowed.reset_mock()
        self.writes.reset_mock()
        with self.assertRaises(FinishedException):
            if personal:
                await handlers.handle_clear_personal(event, matcher, Message(args))
            else:
                await admin_console.dispatch_admin_command("clrm", event, matcher, args)
        if personal:
            self.allowed.assert_not_called()
        else:
            self.allowed.assert_called_once_with(event.user_id, "ai_memory")
        matcher.finish.assert_awaited_once()
        return str(matcher.finish.await_args.args[0])

    async def test_personal_requires_only_me(self):
        for args in ("", "me extra", "group", "101"):
            with self.subTest(args=args):
                self.assertIn(" me，清除自己的长期对话记忆", await self.send(self.private, args, personal=True))
                self.assertEqual(self.writes.mock_calls, [])
                self.assertIn(self.private.get_session_id(), self.history)

    async def test_personal_private_only_removes_this_session(self):
        for expected in ("已清除你的全部长期对话记忆", "没有找到你的长期对话记忆"):
            self.assertIn(expected, await self.send(self.private, "  ME  ", personal=True))
            self.assertEqual(self.writes.mock_calls, [call.save()])
            self.assertEqual(self.history, {"other": {"unrelated": True}})

    async def test_personal_group_only_targets_sender_in_current_group(self):
        for count, expected in ((1, "已清除你在本群共用记忆里的发言"), (0, "没有找到你在本群的长期对话记忆")):
            self.writes.history.return_value = count
            self.assertIn(expected, await self.send(self.group, "me", personal=True))
            self.assertEqual(self.writes.mock_calls, [call.history(200, 101), call.save()])
            self.assertIn(self.private.get_session_id(), self.history)

    async def test_member_uses_requested_qq_in_current_or_explicit_group(self):
        for event, args, target, label in (
            (self.group, "301", 200, "当前群"),
            (self.group, "301 400", 400, "群 400"),
            (self.private, "301 400", 400, "群 400"),
        ):
            with self.subTest(args=args, label=label):
                result = await self.send(event, args)
                self.assertIn(f"QQ 301 在{label}的长期对话记忆（1 个会话）", result)
                self.assertIn("未修改近期群聊上下文", result)
                self.assertEqual(self.writes.mock_calls, [call.history(target, "301"), call.save()])

    async def test_single_layer_aliases_do_not_touch_other_layers(self):
        for aliases, operation, message in (
            (("CTX",), call.context, "近期聊天上下文，共删除 2 条临时记录"),
            (("memes", "MEME", "梗", "高频梗"), call.memes, "高频梗旁听标签（3 条）"),
            (("DIARY", "摘要", "近日摘要"), call.diary, "近日摘要（4 条）"),
        ):
            for action in aliases:
                for event, suffix, target, label in (
                    (self.group, "", 200, "当前群"), (self.private, " 400", 400, "群 400"),
                ):
                    with self.subTest(args=action + suffix):
                        result = await self.send(event, action + suffix)
                        self.assertIn(f"已清空{label}的{message}", result)
                        self.assertEqual(self.writes.mock_calls, [operation(target)])

    async def test_group_clears_four_layers_then_saves_once(self):
        for args, target, label in (("group", 200, "当前群"), ("GROUP 400", 400, "群 400")):
            with self.subTest(args=args):
                result = await self.send(self.group, args)
                self.assertEqual(self.writes.mock_calls, [
                    call.history(target), call.context(target), call.memes(target), call.diary(target), call.save(),
                ])
                self.assertIn(f"已清除{label}全部对话记忆", result)
                for count in ("成员长期会话：1 个", "近期群聊记录：2 条", "高频梗标签：3 条", "近日摘要：4 条"):
                    self.assertIn(count, result)

    async def test_failed_diary_clear_never_reports_full_success(self):
        self.writes.diary.side_effect = group_diary.DiaryStorageError("模拟读写失败")
        result = await self.send(self.group, "diary")
        self.assertIn("近日摘要未清除", result)
        self.assertEqual(self.writes.mock_calls, [call.diary(200)])
        result = await self.send(self.group, "group 400")
        self.assertNotIn("全部对话记忆", result)
        self.assertIn("群 400", result)
        self.assertIn("近日摘要未清除", result)
        self.assertEqual(self.writes.mock_calls, [
            call.history(400), call.context(400), call.memes(400), call.diary(400), call.save(),
        ])

    async def test_no_admin_role_prevents_all_changes(self):
        self.allowed.return_value = False
        self.assertIn("没有这条命令的管理权限", await self.send(self.group, "group 400"))
        self.assertEqual(self.writes.mock_calls, [])

    async def test_private_requires_a_group_and_bad_arguments_never_fall_back_to_current_group(self):
        for action in ("ctx", "memes", "diary", "group", "301"):
            with self.subTest(private=action):
                self.assertIn("省略群号时", await self.send(self.private, action))
                self.assertEqual(self.writes.mock_calls, [])
            # 上标 ² 的 isdigit() 为真，但 int("²") 会抛 ValueError。
            for suffix in ("400 extra", "abc", "-1", "²"):
                with self.subTest(action=action, suffix=suffix):
                    self.assertIn("清除 AI 记忆的用法", await self.send(self.group, f"{action} {suffix}"))
                    self.assertEqual(self.writes.mock_calls, [])

    async def test_empty_or_unknown_admin_action_cannot_become_a_member_id(self):
        for args in ("", "unknown", "301x 400", "² 400"):
            with self.subTest(args=args):
                self.assertIn("清除 AI 记忆的用法", await self.send(self.group, args))
                self.assertEqual(self.writes.mock_calls, [])
