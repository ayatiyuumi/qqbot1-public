"""合成 QQ 事件验证目标群和订阅身份。替换发群、配置文件和第三方请求。"""

from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, GroupMessageEvent, Message
from nonebot.exception import FinishedException

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init(_env_file=None)
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.bilibili_monitor import handlers as bili
from src.plugins.twitter_monitor import handlers as twitter, names


class SubscriptionCommandTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.group = GroupMessageEvent.model_validate(dict(
            time=0, self_id=11, post_type="message", message_type="group", sub_type="normal",
            message_id=88, user_id=101, group_id=12345, message="/test", original_message="/test",
            raw_message="/test", font=0, sender={},
        ))
        self.matcher = SimpleNamespace(send=AsyncMock(), finish=AsyncMock(side_effect=FinishedException))
        self.bili_data = {"subscriptions": [
            {"uid": "1234", "name": "7890", "groups": [12345, 887766]},
            {"uid": "7890", "name": "作者", "groups": [12345, 887766]},
        ]}
        self.x_data = {"subscriptions": [{"screen_name": "example", "groups": [12345, 887766]}]}
        for mod, data in ((bili, self.bili_data), (twitter, self.x_data)):
            self.enterContext(patch.object(mod.config, "_load_config", side_effect=lambda data=data: deepcopy(data)))
            self.enterContext(patch.object(mod.config, "_feed_url", return_value=""))
            self.enterContext(patch.object(mod, "_is_admin", return_value=False))
            self.enterContext(patch.object(mod.config, "_save_config"))
        self.enterContext(patch.object(names, "_display_names", {}))
        self.enterContext(patch.object(names, "_refresh_missing", AsyncMock()))
        self.enterContext(patch.object(bili.api, "_fetch_dynamics", AsyncMock(return_value=[{"guid": "101"}])))
        self.enterContext(patch.object(bili.forward, "_send_one", AsyncMock(return_value=True)))

    async def reply(self, handler, *args):
        self.matcher.send.reset_mock()
        self.matcher.finish.reset_mock()
        with self.assertRaises(FinishedException):
            await handler(args[0], self.matcher, *args[1:])
        return str(self.matcher.finish.await_args.args[0])

    def test_uid_always_wins_over_a_numeric_nickname(self):
        for uid in ("7890", "００７８９０"):
            with self.subTest(uid=uid):
                self.assertEqual(bili.config._find_sub(self.bili_data, uid)["name"], "作者")
        self.assertIsNone(bili.config._find_sub({"subscriptions": self.bili_data["subscriptions"][:1]}, "7890"))

    async def test_ambiguous_name_does_not_cancel_the_first_subscription(self):
        bili._is_admin.return_value = True
        self.bili_data["subscriptions"][0]["name"] = "作者"
        result = await self.reply(bili.handle_unsubscribe, self.group, Message("作者"))
        self.assertIn("UID", result)
        bili.config._save_config.assert_not_called()

    async def test_only_subscription_admin_can_trigger_a_push_to_another_group(self):
        for event in (self.group, SimpleNamespace(user_id=101)):
            with self.subTest(group=getattr(event, "group_id", None)):
                result = await self.reply(bili.handle_test, event, Message("7890 887766"))
                self.assertIn("权限", result)
                bili.api._fetch_dynamics.assert_not_awaited()
                bili.forward._send_one.assert_not_awaited()
        await self.reply(bili.handle_test, self.group, Message("7890"))
        self.assertEqual(bili.forward._send_one.await_args.args[0], 12345)
        bili._is_admin.return_value = True
        await self.reply(bili.handle_test, self.group, Message("7890 887766"))
        self.assertEqual(bili.forward._send_one.await_args.args[0], 887766)

    async def test_list_and_detail_do_not_disclose_other_group_numbers(self):
        for mod, entry in ((bili, "作者"), (twitter, "@example")):
            params = [{}] if mod is twitter else []
            for raw in ("", entry):
                with self.subTest(source=mod.__name__, query=raw):
                    mod._is_admin.return_value = False
                    text = await self.reply(mod.handle_list, self.group, *params, Message(raw))
                    self.assertNotIn("887766", text)
                    self.assertIn("本群", text)
                    mod._is_admin.return_value = True
                    text = await self.reply(mod.handle_list, self.group, *params, Message(raw))
                    self.assertIn("887766", text)

    async def test_long_subscription_list_arrives_in_order(self):
        self.bili_data["subscriptions"] = [
            {"uid": str(i), "name": f"样例作者{i}", "groups": [12345]} for i in range(100, 300)
        ]
        last = await self.reply(bili.handle_list, self.group, Message())
        chunks = [str(call.args[0]) for call in self.matcher.send.await_args_list] + [last]
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(0 < len(part) <= 2200 for part in chunks))
        self.assertEqual("".join(chunks).count("样例作者"), 200)

    async def test_failed_save_does_not_report_success(self):
        for mod, user in ((bili, "7890"), (twitter, "@example")):
            mod._is_admin.return_value = True
            mod.config._save_config.side_effect = OSError("mock disk full")
            with self.subTest(source=mod.__name__):
                text = await self.reply(mod.handle_unsubscribe, self.group, Message(user))
                self.assertIn("保存", text)
                self.assertNotIn("mock disk", text)
                self.assertNotIn("已取消", text)

    def test_bad_links_and_unrelated_x_pages_never_become_accounts(self):
        for raw in ("https://[", "https://x.com/i/status/123", "https://x.com/home",
                    "https://other.invalid/abc", "https://x.com/explore", "https://x.com/"):
            with self.subTest(raw=raw):
                self.assertTrue(names._is_account_input(raw))
                self.assertFalse(names._valid_new_account(names._account_input(raw)))
        for raw in ("＠example", "x.com/example", "https://mobile.twitter.com/example/status/123"):
            self.assertTrue(names._is_account_input(raw))
            self.assertEqual(names._account_input(raw), "example")

    def test_broken_feed_entry_does_not_suppress_the_next_valid_name(self):
        names._remember_name(self.x_data["subscriptions"][0], [
            {"link": "https://[", "author": "坏链接"},
            {"link": "https://x.com/example/status/123", "status_id": "bad", "author": "旧"},
            {"link": "https://x.com/example/status/456", "status_id": "456", "author": "新"},
        ])
        self.assertEqual(names._display_names["example"], "新")
