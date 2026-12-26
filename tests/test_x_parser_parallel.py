"""通过真实 NoneBot 分发验证连续推特；只替换网络和 QQ 发送，不连接真实服务。"""
import asyncio
import unittest
from unittest.mock import AsyncMock, patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, Bot, GroupMessageEvent
from nonebot.matcher import matchers
from nonebot.message import handle_event

from src.bot_core import parsed_share
from src.bot_core.workload import Gate

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init(_env_file=None, driver="~fastapi+~httpx", command_start={"/"})
try:
    adapter = nonebot.get_adapter(Adapter)
except ValueError:
    nonebot.get_driver().register_adapter(Adapter)
    adapter = nonebot.get_adapter(Adapter)

from src import runtime_control
from src.plugins.group_settings import config
from src.plugins.x_parser import handlers, parser

runtime_control.install_runtime_control()


class ParallelTweetTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.object(handlers, "first_available_proxy", return_value=""))
        self.gate = Gate()
        self.bot = Bot(adapter, "11")
        saved = {priority: list(items) for priority, items in matchers.items()}

        def restore():
            matchers.clear()
            for priority, items in saved.items():
                matchers[priority] = items

        self.addCleanup(restore)
        matchers.clear()
        matchers[10] = [handlers.x_post]
        patches = [patch.object(runtime_control, "gate", self.gate),
                   patch.object(runtime_control, "local_plugin_name", return_value="x_parser"),
                   patch.object(runtime_control, "command_allowed", return_value=True),
                   patch.object(config, "is_plugin_disabled", return_value=False),
                   patch.object(config, "is_quiet_blocking_plugin", return_value=False),
                   patch.object(parsed_share, "cache", parsed_share.ShareCache()),
                   patch.object(handlers, "download_images", AsyncMock(return_value=[])),
                   patch.object(handlers, "setting", return_value="")]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

    def event(self, index=0, *, user=101, group=202):
        url = f"https://x.com/offline/status/{1900000000000000000 + index}"
        return GroupMessageEvent.model_validate(dict(
            time=0, self_id=11, post_type="message", message_type="group", sub_type="normal",
            message_id=index + 1, user_id=user, group_id=group, message=url,
            original_message=url, raw_message=url, font=0, sender={}))

    def result(self, share):
        return {"author": "离线作者", "text": "离线帖子 " + share.url,
                "images": [], "source": "api"}

    async def parse_pair(self, *, second_user=101, second_group=202):
        first_started, both_started, finish = asyncio.Event(), asyncio.Event(), asyncio.Event()
        entered = []

        async def fetch(share):
            entered.append(share.url)
            first_started.set()
            if len(entered) == 2:
                both_started.set()
            await finish.wait()
            return self.result(share)

        with patch.object(parser, "fetch_post", side_effect=fetch) as request, \
                patch.object(Bot, "call_api", AsyncMock(return_value={"message_id": 2})) as send:
            tasks = [asyncio.create_task(handle_event(self.bot, self.event()))]
            try:
                await asyncio.wait_for(first_started.wait(), 2)
                tasks.append(asyncio.create_task(handle_event(
                    self.bot, self.event(1, user=second_user, group=second_group))))
                # 前一帖仍停在 fetch 内；后一帖必须实际开始，不能只是不显示繁忙提示。
                await asyncio.wait_for(both_started.wait(), 2)
                self.assertEqual(self.gate.snapshot()["active"]["parser"], 2)
                send.assert_not_awaited()
            finally:
                finish.set()
                await asyncio.wait_for(asyncio.gather(*tasks), 3)
        self.assertEqual(request.await_count, 2)
        self.assertEqual(send.await_count, 2)
        replies = [str(call.kwargs) for call in send.call_args_list]
        self.assertTrue(all("离线帖子" in reply for reply in replies))
        self.assertEqual(self.gate.active, {})
        self.assertEqual(parsed_share.cache.active, {})

    async def test_same_user_can_parse_two_tweets_together(self):
        await self.parse_pair()

    async def test_two_friends_can_parse_tweets_in_one_group(self):
        await self.parse_pair(second_user=102)

    async def test_same_user_can_parse_tweets_in_different_groups(self):
        await self.parse_pair(second_group=203)

    async def test_twelve_tweets_do_not_hit_a_minute_quota(self):
        with patch.object(parser, "fetch_post", AsyncMock(side_effect=self.result)) as request, \
                patch.object(Bot, "call_api", AsyncMock(return_value={"message_id": 2})) as send:
            for index in range(12):
                await handle_event(self.bot, self.event(index))
        self.assertEqual(request.await_count, 12)
        self.assertEqual(send.await_count, 12)
        self.assertEqual(self.gate.active, {})

    async def test_identical_tweet_is_deduplicated_while_different_tweets_can_run(self):
        started, finish = asyncio.Event(), asyncio.Event()

        async def fetch(share):
            started.set()
            await finish.wait()
            return self.result(share)

        with patch.object(parser, "fetch_post", side_effect=fetch) as request, \
                patch.object(Bot, "call_api", AsyncMock(return_value={"message_id": 2})) as send:
            task = asyncio.create_task(handle_event(self.bot, self.event()))
            try:
                await asyncio.wait_for(started.wait(), 2)
                await asyncio.wait_for(handle_event(self.bot, self.event()), 2)
                request.assert_awaited_once()
                send.assert_not_awaited()
            finally:
                finish.set()
                await asyncio.wait_for(task, 3)
        send.assert_awaited_once()
        self.assertEqual(self.gate.active, {})

    async def test_failed_tweet_can_be_retried(self):
        share = parser.classify(self.event().get_plaintext())
        result = {"author": "离线作者", "text": "重试成功", "images": [], "source": "api"}
        self.assertIsNotNone(share)
        with patch.object(parser, "fetch_post", AsyncMock(side_effect=[ValueError("离线失败"), result])) as request, \
                patch.object(Bot, "call_api", AsyncMock(return_value={"message_id": 2})) as send:
            await handle_event(self.bot, self.event())
            await handle_event(self.bot, self.event())
        self.assertEqual(request.await_count, 2)
        self.assertEqual(send.await_count, 2)
        self.assertIn("重试成功", str(send.call_args.kwargs))
        self.assertEqual(self.gate.active, {})


if __name__ == "__main__":
    unittest.main()
