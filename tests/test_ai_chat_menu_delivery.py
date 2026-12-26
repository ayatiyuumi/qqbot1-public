"""用合成菜单检查群聊入口、文字选项及图片回退，不向 QQ 发送消息。"""

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, GroupMessageEvent, Message, MessageSegment
from nonebot.exception import FinishedException


def setUpModule():
    global handlers, HelpImagePage, HelpMenu
    folder = unittest.enterModuleContext(tempfile.TemporaryDirectory())
    path = Path(folder) / "ai_chat.db"
    unittest.enterModuleContext(patch.dict("os.environ", {"AI_CHAT_DB": str(path)}))
    try:
        nonebot.get_driver()
    except ValueError:
        nonebot.init(_env_file=None)
        nonebot.get_driver().register_adapter(Adapter)
    from src.bot_core import sqlite_store
    from src.bot_core.help_image import HelpImagePage
    from src.bot_core.help_menu import HelpMenu
    unittest.enterModuleContext(patch.object(sqlite_store, "DEFAULT_DB", path))
    unittest.addModuleCleanup(sqlite_store.close_all)
    exists = Path.exists
    with (
        patch("src.command_registry._load_commands", return_value={}),
        patch.object(Path, "exists", lambda p: p.name != "models.json" and exists(p)),
    ):
        from src.plugins.ai_chat import handlers


class MenuDeliveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.event = GroupMessageEvent.model_construct(user_id=201, group_id=100)
        self.matcher = SimpleNamespace(send=AsyncMock(), finish=AsyncMock(side_effect=FinishedException))
        self.render = self.enterContext(patch.object(handlers, "render_help_images"))

    def sent(self):
        return [call.args[0] for call in self.matcher.send.await_args_list]

    def assert_plain_chunks(self, messages, original):
        self.assertGreater(len(messages), 1)
        for message in messages:
            self.assertEqual([segment.type for segment in message], ["text"])
            self.assertLessEqual(len(message.extract_plain_text()), 2200)
        self.assertEqual("".join(m.extract_plain_text() for m in messages), original)

    async def test_empty_render_falls_back_to_complete_copyable_text(self):
        expected = "菜单 [CQ:at,qq=all]\n" + "普通用法\n" * 600 + "末行"
        self.render.return_value = []
        with self.assertRaises(FinishedException):
            await handlers._send_help_menu(self.matcher, expected, title="帮助")
        self.assert_plain_chunks(self.sent(), expected)
        self.matcher.finish.assert_awaited_once_with()

    async def test_failed_middle_page_sends_literal_continuation_then_next_image(self):
        fallback = "续页 [CQ:at,qq=all]\n" + "参数" * 1400
        self.render.return_value = [
            HelpImagePage(b"first", "首页"),
            HelpImagePage(b"middle", "", fallback),
            HelpImagePage(b"last", "尾页"),
        ]

        async def send(message):
            if message[0] == MessageSegment.image(b"middle"):
                raise OSError("模拟单页图片发送失败")

        self.matcher.send.side_effect = send
        with self.assertRaises(FinishedException):
            await handlers._send_help_menu(self.matcher, "首页尾页", title="帮助")
        first, failed, *chunks, last = self.sent()
        self.assertEqual(first[0], MessageSegment.image(b"first"))
        self.assertEqual(failed[0], MessageSegment.image(b"middle"))
        self.assert_plain_chunks(chunks, fallback)
        self.assertEqual(last[0], MessageSegment.image(b"last"))
        self.matcher.finish.assert_awaited_once_with()

    async def test_cancelled_send_does_not_start_text_fallback(self):
        self.render.return_value = [HelpImagePage(b"page", "菜单")]
        self.matcher.send.side_effect = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await handlers._send_help_menu(self.matcher, "菜单", title="帮助")
        self.matcher.send.assert_awaited_once()
        self.matcher.finish.assert_not_awaited()

    async def test_group_admin_picture_keeps_topic_and_admin_scope(self):
        menu = HelpMenu("管理命令", ("允许查看的命令",), ())
        self.render.return_value = [HelpImagePage(b"png", menu.text)]
        with patch.object(handlers, "build_command_menu", return_value=menu) as build:
            with self.assertRaises(FinishedException):
                await handlers.handle_admin_menu(self.event, self.matcher, Message("  CmD   text  话题  "))
        build.assert_called_once_with(201, is_group=True, topic="text 话题", admin_only=True)
        self.render.assert_called_once_with(menu.text, title="管理命令", menu=menu)
        self.assertEqual(self.sent()[0][0].type, "image")

    async def test_only_confirmed_group_roles_show_group_admin_entries(self):
        for role in ("owner", "admin", "member", None, ["admin"]):
            event = self.event.model_copy(update={"sender": SimpleNamespace(role=role)})
            with self.subTest(role=role), patch.object(handlers, "build_command_text", return_value="菜单") as build:
                with self.assertRaises(FinishedException):
                    await handlers.handle_admin_menu(event, self.matcher, Message("cmd 文字"))
                self.assertEqual(build.call_args.kwargs.get("is_group_admin", False), role in ("admin", "owner"))

    async def test_help_and_regular_group_commands_accept_english_text_suffixes(self):
        with (
            patch.object(handlers, "build_help_text", return_value="概览") as overview,
            patch.object(handlers, "build_command_text", return_value="普通") as ordinary,
        ):
            with self.assertRaises(FinishedException):
                await handlers.handle_help(self.event, self.matcher, Message("TeXt"))
            with self.assertRaises(FinishedException):
                await handlers.handle_cmd(self.event, self.matcher, Message("图片   分类   --TEXT"))
        overview.assert_called_once_with(201, is_group=True)
        ordinary.assert_called_once_with(201, is_group=True, topic="图片 分类")
        self.render.assert_not_called()
        self.assertEqual([msg.extract_plain_text() for msg in self.sent()], ["概览", "普通"])

    async def test_admin_menu_requires_exact_cmd_token(self):
        with (
            patch.object(handlers, "build_command_menu") as build,
            patch.object(handlers, "build_command_text") as text,
        ):
            for raw in ("", "cmdx 文字", "cmd/twitter"):
                with self.subTest(raw=raw), self.assertRaises(FinishedException):
                    await handlers.handle_admin_menu(self.event, self.matcher, Message(raw))
                self.assertIn("只查看菜单", str(self.matcher.finish.await_args.args[0]))
        build.assert_not_called()
        text.assert_not_called()
        self.matcher.send.assert_not_awaited()
        self.render.assert_not_called()
