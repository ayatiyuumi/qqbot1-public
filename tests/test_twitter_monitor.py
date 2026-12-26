"""X 昵称解析的回归测试；不访问网络、不改订阅、不发群消息。"""

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, GroupMessageEvent, Message
from nonebot.rule import TrieRule

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.twitter_monitor import handlers, names


class TwitterNameTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.cache_patch = patch.object(names, "_display_names", {})
        self.cache_patch.start()
        self.addCleanup(self.cache_patch.stop)
        self.sub = {"screen_name": "demo_user", "groups": [123]}
        self.cfg = {"subscriptions": [self.sub]}

    def list_event(self, text):
        """让测试消息经过真实命令前缀解析，保留命令和参数之间的空白信息。"""
        event = GroupMessageEvent.model_validate(dict(time=0, self_id=11, post_type="message",
            message_type="group", sub_type="normal", message_id=1, user_id=101, group_id=123,
            message=text, original_message=text, raw_message=text, font=0, sender={}))
        state = {}
        TrieRule.get_value(None, event, state)
        return event, state

    async def test_old_chinese_commands_only_show_the_english_migration(self) -> None:
        """旧动作不能被短别名误当昵称，也不能调用查询、联网或管理业务。"""
        replacements = {"测试": "/twitter test", "订阅": "/twitter sub",
                        "取消": "/twitter unsub", "取消订阅": "/twitter unsub", "退订": "/twitter unsub"}
        for action, replacement in replacements.items():
            with self.subTest(action=action):
                event, state = self.list_event(f"/推特{action} @demo_user")
                self.assertTrue(await handlers.list_cmd.rule(None, event, state))
                matcher = SimpleNamespace(finish=AsyncMock(side_effect=RuntimeError("finished")))
                with patch.object(handlers.config, "_load_config") as load, patch.object(
                    handlers.config, "_save_config"
                ) as save, patch.object(handlers, "_resolve_subscription", new=AsyncMock()) as resolve, patch.object(
                    handlers.feed, "_fetch_feed", new=AsyncMock()
                ) as fetch, patch.object(handlers.forward, "_send_one", new=AsyncMock()) as send:
                    with self.assertRaisesRegex(RuntimeError, "finished"):
                        await handlers.handle_list(event, matcher, state, state["_prefix"]["command_arg"])
                load.assert_not_called()
                save.assert_not_called()
                resolve.assert_not_awaited()
                fetch.assert_not_awaited()
                send.assert_not_awaited()
                self.assertIn(replacement, matcher.finish.await_args.args[0])

    async def test_list_preserves_account_marker_and_multiword_nickname(self) -> None:
        """列表按 @账号精确查询；去掉 @ 后才是昵称，不混淆两种身份。"""
        other = {"screen_name": "Su", "groups": [123]}
        self.cfg["subscriptions"].append(other)
        names._display_names.update({"demo_user": "Su example", "su": "Different nickname"})
        for command, expected in (("/推特列表 @demo_user", "Su example（@demo_user）"),
                                  ("/推特 @Su", "Different nickname（@Su）"),
                                  ("/推特列表 Su example", "Su example（@demo_user）")):
            with self.subTest(command=command):
                event, state = self.list_event(command)
                self.assertTrue(await handlers.list_cmd.rule(None, event, state))
                matcher = SimpleNamespace(finish=AsyncMock(side_effect=RuntimeError("finished")))
                with patch.object(handlers.config, "_load_config", return_value=self.cfg), patch.object(
                    names, "_refresh_missing", new=AsyncMock()
                ), patch.object(handlers.config, "_feed_url", return_value="http://local/feed"):
                    with self.assertRaisesRegex(RuntimeError, "finished"):
                        await handlers.handle_list(event, matcher, state, state["_prefix"]["command_arg"])
                self.assertIn(expected, matcher.finish.await_args.args[0])

    async def test_explicit_space_and_longer_nickname_are_not_old_commands(self) -> None:
        """保留正常昵称查询：空格后的“测试”与紧接别名的“测试用户”都有效。"""
        for command, nickname in (("/推特 测试", "测试"), ("/推特测试用户", "测试用户")):
            with self.subTest(command=command):
                names._display_names["demo_user"] = nickname
                event, state = self.list_event(command)
                self.assertTrue(await handlers.list_cmd.rule(None, event, state))
                matcher = SimpleNamespace(finish=AsyncMock(side_effect=RuntimeError("finished")))
                with patch.object(handlers.config, "_load_config", return_value=self.cfg), patch.object(
                    names, "_refresh_missing", new=AsyncMock()
                ), patch.object(handlers.config, "_feed_url", return_value="http://local/feed"):
                    with self.assertRaisesRegex(RuntimeError, "finished"):
                        await handlers.handle_list(event, matcher, state, state["_prefix"]["command_arg"])
                self.assertIn(f"{nickname}（@demo_user）", matcher.finish.await_args.args[0])
                self.assertNotIn("旧指令", matcher.finish.await_args.args[0])

    async def test_nickname_is_learned_from_own_tweet(self) -> None:
        item = {"link": "https://x.com/demo_user/status/123", "status_id": "123", "author": "Su"}
        with patch.object(names.config, "_feed_url", return_value="http://local/feed"), patch.object(
            names.feed, "_fetch_feed", new=AsyncMock(return_value=[item])
        ):
            found = await names._resolve_sub(self.cfg, "su")
        self.assertIs(found, self.sub)
        self.assertEqual(names._label(self.sub), "Su（@demo_user）")

    async def test_at_sign_distinguishes_account_from_nickname(self) -> None:
        other = {"screen_name": "Su"}
        self.cfg["subscriptions"].append(other)
        names._display_names["demo_user"] = "Su"
        names._display_names["su"] = "Different nickname"
        with patch.object(names, "_refresh_missing", new=AsyncMock()) as refresh:
            self.assertIs(await names._resolve_sub(self.cfg, "@SU"), other)
            self.assertIs(await names._resolve_sub(self.cfg, "https://x.com/demo_user/status/123"), self.sub)
        refresh.assert_not_awaited()
        self.assertIs(await names._resolve_sub(self.cfg, "Su"), self.sub)

    async def test_duplicate_nickname_is_rejected_and_partial_name_is_not_guessed(self) -> None:
        self.cfg["subscriptions"].append({"screen_name": "another"})
        names._display_names.update({"demo_user": "Su", "another": "SU"})
        with self.assertRaisesRegex(names.AmbiguousNameError, "@demo_user.*@another"):
            await names._resolve_sub(self.cfg, "su")
        self.assertIsNone(await names._resolve_sub(self.cfg, "s"))

    async def test_retweeted_author_does_not_become_subscribed_nickname(self) -> None:
        names._remember_name(self.sub, [
            {"link": "https://x.com/other/status/999", "status_id": "999", "author": "Wrong"},
            {"link": "https://x.com/demo_user/status/123", "status_id": "123", "author": "Su"},
        ])
        self.assertEqual(names._display_names, {"demo_user": "Su"})

    async def test_test_command_resolves_multiword_nickname_before_sending(self) -> None:
        names._display_names["demo_user"] = "Su example"
        item = {"status_id": "123"}
        matcher = SimpleNamespace(send=AsyncMock(), finish=AsyncMock(side_effect=RuntimeError("finished")))
        with patch.object(handlers.config, "_load_config", return_value=self.cfg), patch.object(
            handlers.config, "_feed_url", return_value="http://local/feed"
        ), patch.object(handlers.feed, "_fetch_feed", new=AsyncMock(return_value=[item])), patch.object(
            handlers.forward, "_send_one", new=AsyncMock(return_value=True)
        ) as send:
            with self.assertRaisesRegex(RuntimeError, "finished"):
                await handlers.handle_test(SimpleNamespace(user_id=1), matcher, Message("su example 123"))
        send.assert_awaited_once_with(123, self.sub, item)

    async def test_nickname_lookup_does_not_overwrite_a_concurrent_subscription(self):
        latest = {"subscriptions": [{"screen_name": "demo_user", "groups": [123, 456]}]}
        matcher = SimpleNamespace(finish=AsyncMock(side_effect=RuntimeError("finished")))
        names._display_names["demo_user"] = "Su"
        with (
            patch.object(handlers, "_is_admin", return_value=True),
            patch.object(handlers.config, "_load_config", side_effect=[self.cfg, latest]),
            patch.object(handlers.config, "_save_config") as save,
            patch.object(names, "_refresh_missing", new=AsyncMock()),
            self.assertRaisesRegex(RuntimeError, "finished"),
        ):
            await handlers.handle_unsubscribe(SimpleNamespace(user_id=1), matcher, Message("Su 123"))
        save.assert_called_once_with({"subscriptions": [{"screen_name": "demo_user", "groups": [456]}]})

    async def test_old_unsubscribe_cannot_remove_a_new_target_or_source(self):
        names._display_names["demo_user"] = "Su"
        for change in ({"target_tokens": {"123": "new"}}, {"feed_url": "https://example.invalid/new"}):
            latest = {"subscriptions": [{**self.sub, **change}]}
            matcher = SimpleNamespace(finish=AsyncMock(side_effect=RuntimeError("finished")))
            with (
                self.subTest(change=change),
                patch.object(handlers, "_is_admin", return_value=True),
                patch.object(handlers.config, "_load_config", side_effect=[self.cfg, latest]),
                patch.object(handlers.config, "_save_config") as save,
                patch.object(names, "_refresh_missing", new=AsyncMock()),
                self.assertRaisesRegex(RuntimeError, "finished"),
            ):
                await handlers.handle_unsubscribe(SimpleNamespace(user_id=1), matcher, Message("Su 123"))
            save.assert_not_called()
            self.assertIn("订阅已有变化", matcher.finish.await_args.args[0])

    async def test_existing_string_group_is_not_duplicated_and_unsubscribes(self):
        self.sub["groups"] = ["123"]
        matcher = SimpleNamespace(finish=AsyncMock(side_effect=RuntimeError("finished")))
        with (
            patch.object(handlers, "_is_admin", return_value=True),
            patch.object(handlers.config, "_load_config", return_value=self.cfg),
            patch.object(handlers.config, "_save_config") as save,
            patch.object(handlers.config, "_feed_url", return_value=""),
        ):
            with self.assertRaisesRegex(RuntimeError, "finished"):
                await handlers.handle_subscribe(SimpleNamespace(user_id=1), matcher, Message("@demo_user 123"))
            save.assert_not_called()
            with self.assertRaisesRegex(RuntimeError, "finished"):
                await handlers.handle_unsubscribe(SimpleNamespace(user_id=1), matcher, Message("@demo_user 123"))
        save.assert_called_once_with({"subscriptions": []})

    async def test_subscribe_and_unsubscribe_use_the_canonical_account(self) -> None:
        """用昵称给现有订阅增删目标群，不创建同名的第二个账号。"""
        names._display_names["demo_user"] = "Su"
        for handler, expected in [(handlers.handle_subscribe, [123, 456]), (handlers.handle_unsubscribe, [123])]:
            matcher = SimpleNamespace(finish=AsyncMock(side_effect=RuntimeError("finished")))
            with patch.object(handlers, "_is_admin", return_value=True), patch.object(
                handlers.config, "_load_config", return_value=self.cfg
            ), patch.object(handlers.config, "_save_config") as save, patch.object(
                handlers.config, "_feed_url", return_value="http://local/feed"
            ):
                with self.assertRaisesRegex(RuntimeError, "finished"):
                    value = "@demo_user 456" if handler is handlers.handle_subscribe else "su 456"
                    await handler(SimpleNamespace(user_id=1), matcher, Message(value))
            save.assert_called_once_with(self.cfg)
            self.assertEqual(self.sub["groups"], expected)
            self.assertEqual(len(self.cfg["subscriptions"]), 1)
            self.assertIn("@demo_user", matcher.finish.await_args.args[0])

    async def test_nickname_subscription_searches_without_saving_even_one_match(self) -> None:
        matcher = SimpleNamespace(send=AsyncMock(), finish=AsyncMock(side_effect=RuntimeError("finished")))
        user = {"screen_name": "new_account", "name": "Su", "followers": 12000, "description": "Test bio"}
        with patch.object(handlers, "_is_admin", return_value=True), patch.object(
            handlers.config, "_load_config", return_value=self.cfg
        ), patch.object(handlers.names, "_refresh_missing", new=AsyncMock()), patch.object(
            handlers.user_search, "search_people", new=AsyncMock(return_value=[user])
        ) as search, patch.object(handlers.config, "_save_config") as save:
            with self.assertRaisesRegex(RuntimeError, "finished"):
                await handlers.handle_subscribe(SimpleNamespace(user_id=1), matcher, Message("Su 456"))
        search.assert_awaited_once_with("Su", [])
        save.assert_not_called()
        text = matcher.finish.await_args.args[0]
        self.assertIn("12,000", text)
        self.assertIn("https://x.com/new_account", text)
        self.assertIn("/twitter sub @账号名 456", text)
        self.assertEqual(self.sub["groups"], [123])

    async def test_search_failure_does_not_create_account_from_nickname(self) -> None:
        matcher = SimpleNamespace(send=AsyncMock(), finish=AsyncMock(side_effect=RuntimeError("finished")))
        with patch.object(handlers, "_is_admin", return_value=True), patch.object(
            handlers.config, "_load_config", return_value=self.cfg
        ), patch.object(handlers.names, "_refresh_missing", new=AsyncMock()), patch.object(
            handlers.user_search, "search_people", new=AsyncMock(side_effect=handlers.user_search.UserSearchError("已限流"))
        ), patch.object(handlers.config, "_save_config") as save:
            with self.assertRaisesRegex(RuntimeError, "finished"):
                await handlers.handle_subscribe(SimpleNamespace(user_id=1), matcher, Message("Su 456"))
        save.assert_not_called()
        self.assertIn("已限流", matcher.finish.await_args.args[0])


if __name__ == "__main__":
    unittest.main()
