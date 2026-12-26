"""只用合成群消息和临时名单检验防撤回，不启动 QQ 或读取上游数据。"""

import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, GroupMessageEvent, GroupRecallNoticeEvent, Message, MessageSegment
from nonebot.message import IgnoredException

from src import community_plugins

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init(_env_file=None)
    nonebot.get_driver().register_adapter(Adapter)

fake_plugin = ModuleType("nonebot_plugin_antirecall")
unittest.enterModuleContext(patch.dict(sys.modules, {fake_plugin.__name__: fake_plugin}))
with patch.object(community_plugins, "load_community", return_value=fake_plugin):
    from src.plugins.antirecall import handlers, settings, sync_enablelist_from_group_settings


def recall(group=1, user=3, bot=9, mid=7, operator=None):
    return GroupRecallNoticeEvent.model_construct(
        group_id=group, self_id=bot, user_id=user, message_id=mid,
        operator_id=user if operator is None else operator,
    )


async def cache(text, group=1, user=3, bot=9, mid=7):
    event = GroupMessageEvent.model_construct(
        group_id=group, self_id=bot, user_id=user, message_id=mid,
        message=Message(MessageSegment.text(text)),
    )
    await handlers._antirecall_cache_group_message(event)
    return event


class RecallTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "groups.json"
        self.enterContext(patch.object(settings, "_ENABLELIST", self.path))
        self.disabled = self.enterContext(patch.object(settings, "is_plugin_disabled", return_value=False))
        self.upstream = SimpleNamespace(
            enablelist={}, bypass_admin_list={}, recall=SimpleNamespace(handlers=[Mock()]),
            add_group=SimpleNamespace(permission=None), handle_enablelist=Mock(return_value="已完成"),
        )
        self.enterContext(patch.object(settings, "upstream", self.upstream))
        self.enterContext(patch.dict(handlers._MSG_CACHE, clear=True))
        self.path.write_text('{"grouplist":[1,"2"],"other":true}', encoding="utf-8")
        settings.reload_enablelist_into_upstream()
        self.bot = SimpleNamespace(
            self_id="9", get_msg=AsyncMock(return_value={}), send_group_msg=AsyncMock(),
            get_group_member_info=AsyncMock(return_value={"role": "member"}),
        )

    async def test_rss_credentials_are_never_cached_or_replayed_from_the_api(self):
        for text in ("/add_cookies demo synthetic-value", " /添加cookies demo synthetic-value"):
            await cache(text)
            self.assertFalse(handlers._MSG_CACHE)
            self.bot.get_msg.return_value = {
                "user_id": 3, "group_id": 1, "message": [
                    {"type": "at", "data": {"qq": "9"}}, {"type": "text", "data": {"text": text}},
                ],
            }
            await handlers._handle_group_recall(self.bot, recall())
            self.bot.send_group_msg.assert_not_awaited()
        await cache("讨论 /add_cookies 的用法")
        self.assertEqual(len(handlers._MSG_CACHE), 1)

    async def test_same_number_different_sources_and_snapshot(self):
        original = await cache("原文")
        original.message[0].data["text"] = "后来修改"
        await cache("另一个群", group=2)
        await cache("另一个人", user=4)
        await cache("另一个机器人", bot=8)
        self.assertEqual(len(handlers._MSG_CACHE), 4)
        await handlers._handle_group_recall(self.bot, recall())
        self.bot.send_group_msg.assert_awaited_once_with(group_id=1, message=Message("原文"))
        sync_enablelist_from_group_settings("1", False)
        self.assertEqual(list(handlers._MSG_CACHE), [(9, 2, 3, 7)])

    async def test_cache_excludes_disabled_non_member_and_self_and_evicts_oldest(self):
        await cache("关闭", group=5)
        await cache("自己", user=9)
        await cache("未知", user=0)
        self.disabled.return_value = True
        await cache("未授权")
        self.assertFalse(handlers._MSG_CACHE)
        self.disabled.return_value = False
        with patch.object(handlers, "_MSG_CACHE_MAX", 2):
            for mid in (1, 2, 1, 3):
                await cache("测试", mid=mid)
        self.assertEqual([key[-1] for key in handlers._MSG_CACHE], [1, 3])

    async def test_reject_unverifiable_or_conflicting_source(self):
        for extra in (
            {"user_id": 4}, {"group_id": 2}, {"group_id": None}, {"message_id": 8},
            {"message_type": "private"}, {"sender": {"user_id": 4}}, {"user_id": None},
        ):
            with self.subTest(extra=extra):
                self.bot.get_msg.return_value = {"user_id": 3, "group_id": 1, "message": "不应发送", **extra}
                await handlers._handle_group_recall(self.bot, recall())
        self.bot.send_group_msg.assert_not_awaited()
        await cache("原群")
        await handlers._handle_group_recall(self.bot, recall())
        self.bot.send_group_msg.assert_awaited_once_with(group_id=1, message=Message("原群"))

    async def test_prefer_verified_response_and_sanitize(self):
        await cache("缓存")
        self.bot.get_msg.return_value = {
            "sender": {"user_id": "3"}, "group_id": "1", "message_id": "7",
            "message": [{"type": "text", "data": {"text": "[CQ:at,qq=all]"}},
                        {"type": "json", "data": {"data": "{}"}}, {"type": "at", "data": {"qq": "all"}}],
        }
        await handlers._handle_group_recall(self.bot, recall())
        msg = self.bot.send_group_msg.await_args.kwargs["message"]
        self.assertEqual(msg[0], MessageSegment.text("[CQ:at,qq=all]"))
        self.assertTrue(all(s.type == "text" for s in msg))

    async def test_off_during_fetch(self):
        await cache("测试")

        async def get_msg(**kwargs):
            sync_enablelist_from_group_settings(1, False)
            return {"group_id": 1, "user_id": 3, "message": "失效"}

        self.bot.get_msg.side_effect = get_msg
        await handlers._handle_group_recall(self.bot, recall())
        self.bot.send_group_msg.assert_not_awaited()

    async def test_admin_bypass_requires_confirmed_self_recall(self):
        self.upstream.bypass_admin_list["1"] = True
        for event in (recall(user=9), recall(user=0), recall(operator=4), recall(bot=8)):
            await handlers._handle_group_recall(self.bot, event)
        self.bot.get_group_member_info.assert_not_awaited()
        self.bot.get_group_member_info.side_effect = [TimeoutError(), {}, {"role": "admin"}, {"role": "member"}]
        for _ in range(3):
            await handlers._handle_group_recall(self.bot, recall())
        self.bot.get_msg.assert_not_awaited()
        await handlers._handle_group_recall(self.bot, recall())
        self.bot.get_msg.assert_awaited_once()

    async def test_only_explicit_rejection_gets_one_text_retry(self):
        err = RuntimeError("不要写入日志")
        err.info = {"retcode": "1200"}
        rich = Message(MessageSegment.text("文字")) + MessageSegment.face(1)
        for error, message, count in ((err, rich, 2), (TimeoutError(), rich, 1), (err, Message("文字"), 1)):
            with self.subTest(error=error, count=count), patch.object(handlers, "logger") as logger:
                send = self.bot.send_group_msg
                send.reset_mock()
                send.side_effect = [error, None]
                await handlers._send_recall(self.bot, 1, message)
                self.assertEqual(send.await_count, count)
                if count == 2:
                    self.assertEqual(send.await_args.kwargs["message"], Message("文字"))
                self.assertNotIn("不要写入日志", str(logger.mock_calls))
                self.assertNotIn("文字", str(logger.mock_calls))

    async def test_notice_gate_only_affects_our_plugin(self):
        self.disabled.return_value = True
        await handlers._antirecall_notice_gate(recall(), SimpleNamespace(plugin_name="other"))
        with self.assertRaises(IgnoredException):
            await handlers._antirecall_notice_gate(recall(), SimpleNamespace(plugin_name="nonebot_plugin_antirecall"))

    async def test_invalid_file_blocks_both_write_paths(self):
        settings.patch_upstream_group_commands()
        bad = '{"grouplist":"1"}'
        self.path.write_text(bad, encoding="utf-8")
        with self.assertRaises(ValueError):
            self.upstream.save_enablelist()
        self.assertFalse(settings.enabled(1))
        with self.assertRaises(ValueError):
            sync_enablelist_from_group_settings(1, True)
        self.assertEqual(self.path.read_text(encoding="utf-8"), bad)

    async def test_upstream_patch_is_idempotent_and_clears_removed_groups(self):
        settings.patch_upstream_group_commands()
        handler = self.upstream.handle_enablelist
        settings.patch_upstream_group_commands()
        self.assertIs(self.upstream.handle_enablelist, handler)
        self.assertFalse(self.upstream.recall.handlers)
        self.assertIsNotNone(self.upstream.add_group.permission)
        with patch.object(settings, "has_admin_role", return_value=False) as can:
            self.assertFalse(await settings._group_settings_adm(recall()))
            can.assert_called_once_with(3, "group_settings")
        with patch.object(settings, "_sync_group_commands") as sync:
            self.assertEqual(handler(["2"], "del", "grouplist"), "已完成")
            handler(["3"], "add", "userlist")
            sync.assert_called_once_with(["2"], "del")
        await cache("不再保留")
        self.upstream.enablelist["grouplist"].remove("1")
        self.upstream.save_enablelist()
        self.assertFalse(handlers._MSG_CACHE)
        self.assertTrue(json.loads(self.path.read_text(encoding="utf-8"))["other"])

    async def test_multiple_groups_use_one_copy_and_one_save(self):
        from src.plugins.group_settings import config

        data = {"groups": {}}
        with patch.object(config, "_data", data), patch.object(config, "_save") as save:
            settings._sync_group_commands(["1", "2"], "add")
            save.assert_called_once()
            self.assertEqual(data["groups"], {})
            groups = save.call_args.args[0]["groups"]
            for name in ("group_1", "group_2"):
                self.assertEqual(groups[name]["enabled_opt_in_plugins"], ["antirecall"])
