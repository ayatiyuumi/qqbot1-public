"""执行真实 NoneBot 钩子，验证被其它前置检查拒绝、取消和正常结束的清理。"""
import asyncio
import json
import tempfile
import unittest
from contextlib import AsyncExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import nonebot
from nonebot.adapters.onebot.v11 import Adapter, Bot, GroupMessageEvent, Message, MessageSegment
from nonebot.exception import IgnoredException
from nonebot.matcher import Matcher
from nonebot.message import _apply_run_preprocessors, _apply_run_postprocessors, handle_event, run_preprocessor
from src.bot_core import parsed_share
from src.bot_core.workload import Gate

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init(_env_file=None)
try:
    adapter = nonebot.get_adapter(Adapter)
except ValueError:
    nonebot.get_driver().register_adapter(Adapter)
    adapter = nonebot.get_adapter(Adapter)

from src import runtime_control
runtime_control.install_runtime_control()


class HookTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.gate = Gate(config_path=Path(self.temp.name) / "none")
        self.bot = Bot(adapter, "11")
        self.event = GroupMessageEvent.model_validate(dict(time=0, self_id=11, post_type="message",
            message_type="group", sub_type="normal", message_id=1, user_id=101, group_id=202,
            message="/视频转GIF", original_message="/视频转GIF", raw_message="/视频转GIF", font=0, sender={}))
        self.matcher = Matcher()
        patches = [patch.object(runtime_control, "gate", self.gate),
                   patch.object(runtime_control, "local_plugin_name", return_value="video_gif"),
                   patch.object(runtime_control, "command_allowed", return_value=True)]
        from src.plugins.group_settings import config
        patches += [patch.object(config, "is_plugin_disabled", return_value=False),
                    patch.object(config, "is_quiet_blocking_plugin", return_value=False)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_opt_in_switch_bypasses_only_its_disabled_state(self):
        from src.command_access import register_opt_in_switch
        from src.plugins.group_settings import config

        class Entry(Matcher):
            pass

        register_opt_in_switch(Entry)
        switch = Entry()
        with patch.object(config, "is_plugin_disabled", return_value=True):
            check = runtime_control._check_access
            check("antirecall", "/开启本群防撤回", self.event, switch)
            with self.assertRaises(IgnoredException):
                check("antirecall", "/开启本群防撤回", self.event, self.matcher)
            with self.assertRaises(IgnoredException):
                check("image_store", "/开启本群防撤回", self.event, switch)
            with patch.object(config, "is_quiet_blocking_plugin", return_value=True):
                with self.assertRaises(IgnoredException):
                    check("antirecall", "/开启本群防撤回", self.event, switch)
            with patch.object(runtime_control, "command_allowed", return_value=False):
                with self.assertRaises(IgnoredException):
                    check("antirecall", "/开启本群防撤回", self.event, switch)

    def test_boardgame_shortcuts_have_the_same_whitelist_as_commands(self):
        with patch.object(runtime_control, "command_allowed", return_value=False):
            for text in ("五子棋", "落子 A1", "重载黑白棋棋局", "/显示棋盘"):
                with self.subTest(text=text), self.assertRaises(IgnoredException):
                    runtime_control._check_access("boardgame", text, self.event, self.matcher)

    async def test_normal_postprocessor_releases_before_event_exit(self):
        async with AsyncExitStack() as stack:
            ok = await _apply_run_preprocessors(self.bot, self.event, {}, self.matcher, stack, {})
            self.assertTrue(ok)
            self.assertEqual(self.gate.snapshot()["active"]["video"], 1)
            await _apply_run_postprocessors(self.bot, self.event, self.matcher, None, stack, {})
            self.assertEqual(self.gate.snapshot()["active"]["video"], 0)

    async def test_other_preprocessor_rejection_still_releases_on_event_exit(self):
        import nonebot.message as message
        old = message._run_preprocessors.copy()
        @run_preprocessor
        async def reject():
            await asyncio.sleep(0.01)
            raise IgnoredException("test rejection")
        try:
            async with AsyncExitStack() as stack:
                ok = await _apply_run_preprocessors(self.bot, self.event, {}, self.matcher, stack, {})
                self.assertFalse(ok)
            self.assertEqual(self.gate.active, {})
        finally:
            message._run_preprocessors.clear()
            message._run_preprocessors.update(old)

    async def test_admin_route_bypasses_ordinary_whitelist_without_using_ai_capacity(self):
        from src import admin_console
        from tests.test_ai_chat_help import handlers
        matcher = admin_console._root_matchers["clrm"]()
        with patch.object(runtime_control, "local_plugin_name", return_value="ai_chat"), patch.object(
            runtime_control, "command_allowed", return_value=False
        ):
            async with AsyncExitStack() as stack:
                ok = await _apply_run_preprocessors(self.bot, self.event, {}, matcher, stack, {})
                self.assertTrue(ok)
            self.assertEqual(self.gate.active, {})

    async def test_another_video_runs_without_a_busy_message(self):
        lease = self.gate.acquire("video", ("other", "user"))
        try:
            with patch.object(Bot, "send", AsyncMock()) as send:
                async with AsyncExitStack() as stack:
                    ok = await _apply_run_preprocessors(self.bot, self.event, {}, self.matcher, stack, {})
                self.assertTrue(ok)
                send.assert_not_awaited()
                self.assertEqual(self.gate.snapshot()["active"]["video"], 1)
        finally:
            lease.release()
        self.assertEqual(self.gate.active, {})

    def test_aliases_use_handler_identity_and_help_is_not_expensive(self):
        self.assertEqual(runtime_control.category_for("image_store", ["handle_meme"], "/caption hi"), "memes")
        self.assertEqual(runtime_control.category_for("image_store", ["handle_search_img"], "/imgsearch hi"), "search")
        self.assertIsNone(runtime_control.category_for("ai_chat", ["handle_help"], "/help"))


class SharePreviewHookTests(unittest.IsolatedAsyncioTestCase):
    """下载未结束时，真实 B 站消息分发仍应允许普通预览；不连接 QQ 或 B 站。"""

    def setUp(self):
        from nonebot.matcher import matchers
        from src.plugins.bilibili_parser import handlers, parser
        from src.plugins.group_settings import config

        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.gate = Gate(config_path=Path(self.temp.name) / "missing")
        self.bot = Bot(adapter, "11")
        self.user, self.group = ("11", "101"), ("11", "202")
        self.url = "https://www.bilibili.com/video/BV17x411w7KC"
        self.handlers, self.parser = handlers, parser
        self.matchers = matchers
        old = {priority: list(items) for priority, items in matchers.items()}

        def restore_matchers():
            matchers.clear()
            for priority, items in old.items():
                matchers[priority] = items

        self.addCleanup(restore_matchers)
        matchers.clear()
        matchers[10] = [handlers.bilibili]
        patches = [patch.object(runtime_control, "gate", self.gate),
                   # 其它测试可能直接导入插件；只替换归属识别，仍执行真实规则和处理器。
                   patch.object(runtime_control, "local_plugin_name", return_value="bilibili_parser"),
                   patch.object(runtime_control, "command_allowed", return_value=True),
                   patch.object(config, "is_plugin_disabled", return_value=False),
                   patch.object(config, "is_quiet_blocking_plugin", return_value=False),
                   patch.object(parsed_share, "cache", parsed_share.ShareCache())]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def event(self, message=None, *, private=False):
        from nonebot.adapters.onebot.v11 import PrivateMessageEvent

        message = Message(self.url) if message is None else Message(message)
        data = dict(time=0, self_id=11, post_type="message", sub_type="normal", message_id=1,
                    user_id=101, message=message, original_message=message,
                    raw_message=str(message), font=0, sender={})
        if private:
            data.update(message_type="private", sub_type="friend")
            return PrivateMessageEvent.model_validate(data)
        data.update(message_type="group", group_id=202)
        return GroupMessageEvent.model_validate(data)

    def video_lease(self):
        lease = self.gate.acquire("video", self.user, self.group)
        self.addCleanup(lease.release)
        return lease

    async def test_bilibili_link_runs_while_same_user_video_is_active(self):
        video = self.video_lease()
        result = {"label": "B站视频", "title": "离线预览", "link": self.url, "cover": ""}
        with patch.object(self.parser, "_resolve_url", AsyncMock(return_value=("bvid", "BV17x411w7KC"))), \
                patch.object(self.parser, "_fetch_video", AsyncMock(return_value=result)) as fetch, \
                patch.object(self.parser, "_download_cover", AsyncMock(return_value=None)), \
                patch.object(self.parser, "_result_to_text", return_value="离线预览"), \
                patch.object(Bot, "call_api", AsyncMock(return_value={"message_id": 2})) as api:
            await handle_event(self.bot, self.event())
        fetch.assert_awaited_once()
        self.assertEqual(api.await_count, 1)
        self.assertIn("离线预览", str(api.call_args))
        self.assertFalse(video.released)
        self.assertEqual(self.gate.snapshot()["active"]["video"], 1)
        self.assertEqual(self.gate.snapshot()["active"]["parser"], 0)
        self.assertEqual(self.gate.snapshot()["queries"], 1)

    async def test_short_links_cards_bv_and_private_previews_are_independent(self):
        video = self.video_lease()
        card = MessageSegment.json(json.dumps({"meta": {"detail_1": {"qqdocurl": self.url}}}))
        messages = [Message("https://b23.tv/offline"), Message(card), Message("BV17x411w7KC")]
        for index, message in enumerate(messages):
            with self.subTest(message=str(message)):
                result = {"label": "B站视频", "title": "离线预览", "link": self.url, "cover": ""}
                with patch.object(parsed_share, "cache", parsed_share.ShareCache()), \
                        patch.object(self.parser, "_resolve_url", AsyncMock(return_value=("bvid", "BV17x411w7KC"))), \
                        patch.object(self.parser, "_fetch_video", AsyncMock(return_value=result)) as fetch, \
                        patch.object(self.parser, "_download_cover", AsyncMock(return_value=None)), \
                        patch.object(self.parser, "_result_to_text", return_value="离线预览"), \
                        patch.object(Bot, "call_api", AsyncMock(return_value={"message_id": 2})):
                    await handle_event(self.bot, self.event(message, private=index == 2))
                fetch.assert_awaited_once()
                self.assertFalse(video.released)
                self.assertEqual(self.gate.snapshot()["active"]["parser"], 0)

    async def test_second_preview_runs_and_each_completion_ends_only_its_record(self):
        video = self.video_lease()
        first, second = self.handlers.bilibili(), self.handlers.bilibili()
        async with AsyncExitStack() as stack:
            self.assertTrue(await _apply_run_preprocessors(self.bot, self.event(), {}, first, stack, {}))
            self.assertEqual(self.gate.snapshot()["queries"], 2)
            with patch.object(Bot, "send", AsyncMock()) as send:
                async with AsyncExitStack() as second_stack:
                    ok = await _apply_run_preprocessors(self.bot, self.event("BV17x411w7KD"), {},
                                                       second, second_stack, {})
                    self.assertTrue(ok)
                    self.assertEqual(self.gate.snapshot()["queries"], 3)
                    self.assertEqual(self.gate.snapshot()["active"]["parser"], 2)
                    await _apply_run_postprocessors(self.bot, self.event("BV17x411w7KD"),
                                                   second, None, second_stack, {})
                send.assert_not_awaited()
                self.assertEqual(self.gate.snapshot()["queries"], 2)
            await _apply_run_postprocessors(self.bot, self.event(), first, None, stack, {})
            self.assertEqual(self.gate.snapshot()["active"]["parser"], 0)
            self.assertFalse(video.released)
        self.assertEqual(self.gate.snapshot()["queries"], 1)

    async def test_failed_preview_releases_its_slot_and_can_retry_during_download(self):
        video = self.video_lease()
        with patch.object(self.parser, "_resolve_url", AsyncMock(return_value=("bvid", "BV17x411w7KC"))), \
                patch.object(self.parser, "_fetch_video", AsyncMock(side_effect=ValueError("离线模拟失败"))) as fetch, \
                patch.object(Bot, "call_api", AsyncMock(return_value={"message_id": 2})) as api:
            await handle_event(self.bot, self.event())
            await handle_event(self.bot, self.event())
        self.assertEqual(fetch.await_count, 2)
        self.assertEqual(api.await_count, 2)
        self.assertEqual(parsed_share.cache.active, {})
        self.assertFalse(video.released)
        self.assertEqual(self.gate.snapshot()["active"]["parser"], 0)
        self.assertEqual(self.gate.snapshot()["queries"], 1)

    async def test_cancelled_preview_releases_its_slot_without_releasing_download(self):
        video = self.video_lease()
        started, proceed = asyncio.Event(), asyncio.Event()

        async def fetch(*args):
            started.set()
            await proceed.wait()

        async def run_preview():
            # 取消直接送到业务协程；真实生成器依赖退出时必须归还预览名额。
            # 整个 handle_event 的取消分发由框架另行管理，这里精确检查本项目的清理路径。
            matcher = self.handlers.bilibili()
            event = self.event()
            async with AsyncExitStack() as stack:
                self.assertTrue(await _apply_run_preprocessors(self.bot, event, {}, matcher, stack, {}))
                await self.handlers.handle_bilibili(self.bot, event, matcher)

        with patch.object(self.parser, "_resolve_url", AsyncMock(return_value=("bvid", "BV17x411w7KC"))), \
                patch.object(self.parser, "_fetch_video", side_effect=fetch), \
                patch.object(Bot, "call_api", AsyncMock(return_value={"message_id": 2})):
            task = asyncio.create_task(run_preview())
            try:
                await asyncio.wait_for(started.wait(), timeout=2)
                self.assertEqual(self.gate.snapshot()["active"]["parser"], 1)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            finally:
                proceed.set()
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(parsed_share.cache.active, {})
        self.assertFalse(video.released)
        self.assertEqual(self.gate.snapshot()["active"]["parser"], 0)
        self.assertEqual(self.gate.snapshot()["queries"], 1)

    async def test_expensive_parser_queries_can_run_during_the_same_users_video(self):
        self.video_lease()
        # 评论分析、仓库截图、Pixiv 搜索也允许开始，不仅仅放开普通分享预览。
        for plugin, handler_name, platform in (("comment_analysis", "handle_analysis", None),
                                               ("github_parser", "handle_github", "github"),
                                               ("gitee_parser", "handle_gitee", "gitee"),
                                               ("pixiv_parser", "handle_pixivai", "pixiv")):
            async def handler():
                pass
            handler.__name__ = handler_name
            if platform:
                handler._share_platform = platform
            matcher = Matcher()
            matcher.handlers = [SimpleNamespace(call=handler)]
            with self.subTest(plugin=plugin), \
                    patch.object(runtime_control, "local_plugin_name", return_value=plugin), \
                    patch.object(Bot, "send", AsyncMock()) as send:
                async with AsyncExitStack() as stack:
                    self.assertTrue(await _apply_run_preprocessors(self.bot, self.event(), {}, matcher, stack, {}))
                send.assert_not_awaited()
        self.assertEqual(self.gate.snapshot()["queries"], 1)
