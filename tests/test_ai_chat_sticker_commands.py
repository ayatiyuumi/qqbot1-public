"""表情管理指令走真实管理路由，替换权限、图库读写和 QQ 发送。"""

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, PrivateMessageEvent
from nonebot.rule import TrieRule
from nonebot.exception import FinishedException

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src import admin_console
from src.plugins.ai_chat import contextual_sticker as stickers, sticker_commands


class StickerCommandTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.event = SimpleNamespace(user_id=101)
        self.allowed = self.enterContext(patch.object(admin_console, "has_admin_role", return_value=True))
        self.enterContext(patch.object(sticker_commands, "cute_reply", side_effect=lambda text, kind: text))
        self.resolve = self.enterContext(patch.object(stickers, "resolve_sticker_item", return_value={"id": 7}))
        self.correct = self.enterContext(patch.object(stickers, "correct_sticker", return_value={"id": 7}))
        self.toggle = self.enterContext(patch.object(stickers, "set_sticker_disabled", return_value={"id": 7}))
        self.format = self.enterContext(patch.object(stickers, "format_sticker_annotation", return_value="测试标注"))
        self.report = self.enterContext(patch.object(stickers, "format_sticker_usage_report", return_value="测试统计"))

    async def test_admin_root_does_not_steal_public_meme_commands(self):
        root = admin_console._root_matchers["表情"]
        for text, expected in (
            ("/表情", True), ("/表情 查看", True), ("/表情 修改 名字", True),
            ("/表情搜索 猫", False), ("/表情列表", False), ("/表情包制作", False),
            ("/表情详情 摸", False), ("/表情使用统计", False), ("/表情调用统计", False),
            ("/表情帮助 摸", False), ("/表情示例 摸", False),
            ("/表情查找 喵", False), ("/表情查询 喵", False),
        ):
            event = PrivateMessageEvent.model_validate(dict(
                time=0, self_id=11, post_type="message", message_type="private", sub_type="friend",
                message_id=1, user_id=101, message=text, original_message=text, raw_message=text,
                font=0, sender={},
            ))
            state = {}
            TrieRule.get_value(None, event, state)
            with self.subTest(text=text):
                self.assertEqual(await root.rule(None, event, state), expected)
        self.allowed.assert_not_called()

    async def send(self, root: str, args: str = "") -> str:
        matcher = SimpleNamespace(finish=AsyncMock(side_effect=FinishedException))
        with self.assertRaises(FinishedException):
            await admin_console.dispatch_admin_command(root, self.event, matcher, args)
        self.allowed.assert_called_once_with(101, "ai_memory")
        self.allowed.reset_mock()
        matcher.finish.assert_awaited_once()
        return str(matcher.finish.await_args.args[0])

    async def test_view_and_usage_do_not_change_the_sticker(self):
        for root, args in (("表情", ""), ("表情看", ""), ("表情", "查看"), ("表情", "看")):
            with self.subTest(root=root, args=args):
                self.assertEqual(await self.send(root, args), "这张表情包现在的标注：\n测试标注")
                self.resolve.assert_awaited_once_with(self.event, None)
                self.resolve.reset_mock()
        self.assertEqual(await self.send("表情用量"), "测试统计")
        self.report.assert_called_once_with()
        self.resolve.assert_not_awaited()
        self.correct.assert_not_called()
        self.toggle.assert_not_called()

    async def test_edit_aliases_forward_fields_to_the_same_target(self):
        fields = {"name": "Demo"}
        with patch.object(stickers, "parse_sticker_correction", return_value=fields) as parse:
            for root, action in (("表情改", ""), ("改标", ""), ("表情", "改"), ("表情", "标注")):
                with self.subTest(root=root, action=action):
                    self.assertEqual(await self.send(root, f"{action}  短名 Demo"), "已改标注：\n测试标注")
                    parse.assert_called_once_with("短名 Demo")
                    self.correct.assert_called_once_with("7", fields)
                    parse.reset_mock()
                    self.correct.reset_mock()

    async def test_enable_and_disable_preserve_direction_and_response(self):
        for root, action, disabled in (
            ("表情禁用", "", True), ("表情", "禁用", True), ("表情", "停用", True),
            ("表情启用", "", False), ("表情", "启用", False),
        ):
            with self.subTest(root=root, action=action):
                prefix = "已禁用，以后不会再发出：" if disabled else "已恢复发送："
                self.assertEqual(await self.send(root, action), prefix + "\n测试标注")
                self.toggle.assert_called_once_with("7", disabled)
                self.toggle.reset_mock()

    async def test_invalid_or_missing_target_never_writes(self):
        self.assertEqual(await self.send("表情", "未知操作"), sticker_commands._STICKER_USAGE)
        self.assertEqual(await self.send("表情改"), sticker_commands._STICKER_USAGE)
        self.resolve.assert_not_awaited()
        self.resolve.return_value = None
        self.assertIn("没对上图库里的表情包", await self.send("表情禁用"))
        self.correct.assert_not_called()
        self.toggle.assert_not_called()

    async def test_failed_changes_do_not_show_success_annotation(self):
        self.correct.return_value = self.toggle.return_value = None
        with patch.object(stickers, "parse_sticker_correction", return_value={"name": "Demo"}):
            self.assertEqual(await self.send("表情改", "短名 Demo"), "没能写入标注，请再试一次。")
        self.assertEqual(await self.send("表情禁用"), "没能禁用这张表情包。")
        self.assertEqual(await self.send("表情启用"), "没能启用这张表情包。")
        self.format.assert_not_called()

    async def test_missing_role_blocks_lookup_and_changes(self):
        self.allowed.return_value = False
        await self.send("表情", "停用")
        await self.send("表情用量")
        self.resolve.assert_not_awaited()
        self.report.assert_not_called()
        self.correct.assert_not_called()
        self.toggle.assert_not_called()
