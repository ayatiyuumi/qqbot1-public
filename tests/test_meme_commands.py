"""真实 NoneBot 分发。使用临时配置、模拟 QQ 接口和内存中的测试图片。"""

import itertools
import tempfile
import unittest
from contextlib import chdir
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, Bot, GroupMessageEvent, Message, MessageSegment
from nonebot.message import handle_event


def setUpModule():
    global commands, upstream, manager, access
    sandbox = tempfile.TemporaryDirectory()
    unittest.addModuleCleanup(sandbox.cleanup)
    with chdir(sandbox.name):
        try:
            nonebot.get_driver()
        except ValueError:
            nonebot.init(_env_file=None, driver="~fastapi+~httpx", command_start={"/"}, log_level="WARNING",
                         localstore_use_cwd=True, memes_check_resources_on_startup=False,
                         sqlalchemy_database_url="sqlite+aiosqlite:///" + str(Path(sandbox.name) / "test.db"))
            nonebot.get_driver().register_adapter(Adapter)
        for name in ("image_store", "memes"):
            if not nonebot.get_plugin(name) and not nonebot.load_plugin("src.plugins." + name):
                raise RuntimeError(f"{name} 加载失败")

    from src import runtime_control as access
    from src.plugins.memes import template_commands as commands
    from nonebot_plugin_memes.matchers import command as upstream
    manager = commands.meme_manager
    access.install_runtime_control()


class TemplateCommands(unittest.IsolatedAsyncioTestCase):
    ids = itertools.count(10000)

    def setUp(self):
        self.bot = Bot(nonebot.get_adapter(Adapter), "999")
        self.sent = []

        async def api(bot, api, **data):
            if api == "get_group_info":
                return {"group_name": "测试群", "group_id": 70}
            if api in {"get_group_member_info", "get_stranger_info"}:
                return {"user_id": data["user_id"], "nickname": "测试", "card": "", "sex": "unknown",
                        "role": "member", "join_time": 0}
            if api in {"send_group_msg", "send_msg"}:
                self.sent.append(data["message"])
                return {"message_id": len(self.sent)}
            raise AssertionError(api)

        self.enterContext(patch.object(Adapter, "_call_api", side_effect=api))
        self.policy = self.enterContext(patch.object(access, "load_config", return_value={}))
        from src.plugins.group_settings import config
        self.enterContext(patch.object(config, "_data", {"groups": {}}))
        self.record = self.enterContext(patch.object(upstream, "record_meme_generation", new_callable=AsyncMock))
        self.fetch = self.enterContext(patch.object(upstream, "image_fetch", AsyncMock(return_value=b"picture")))
        self.render = Mock(return_value=b"test image")
        # 保留真实模板参数和上游 process。只替换绘图操作，验证上游会记一次、发一次。
        self.items = {
            key: SimpleNamespace(key=key, info=manager.get_meme(key).info, generate=self.render,
                                 generate_preview=Mock(return_value=b"preview"))
            for key in ("roll", "hug", "petpet")
        }
        self.enterContext(patch.object(manager, "get_meme", side_effect=self.items.get))
        self.enterContext(patch.object(manager, "get_memes", return_value=list(self.items.values())))

    async def send(self, content, **kwargs):
        message = Message(content)
        ev = GroupMessageEvent(time=1, self_id=999, post_type="message", user_id=101, group_id=70,
                               message_id=next(self.ids), message_type="group", sub_type="normal", font=0,
                               message=message, original_message=message, raw_message=str(message),
                               sender={"user_id": 101, "nickname": "测试", "role": "member"}, **kwargs)
        self.sent.clear()
        await handle_event(self.bot, ev)
        self.assertLessEqual(len(self.sent), 1, self.sent)
        return str(self.sent[0]) if self.sent else ""

    async def test_at_and_title_in_one_reply(self):
        self.assertEqual(commands._fixed.plugin_name, "memes")
        sent = await self.send(Message("/meme roll ") + MessageSegment.at(202))
        self.assertIn("key：roll\n别名：滚\n", sent)
        self.assertIn("[CQ:image", sent)
        self.assertIn("202", self.fetch.await_args.args[-1].url)
        self.assertEqual(self.record.await_args.args[-1], "roll")

    async def test_double_and_missing_avatar(self):
        self.assertIn("[CQ:image", await self.send("/meme hug 自己"))
        self.assertEqual(len(self.render.call_args.args[0]), 2)
        with patch.object(commands, "handle_params", AsyncMock(return_value=([], [], []))):
            self.assertIn("没有取到", await self.send(Message("/meme roll ") + MessageSegment.at(202)))
        self.render.assert_called_once()

    async def test_typed_nickname_does_not_silently_use_sender(self):
        self.assertIn("用 QQ 的 @", await self.send("/meme roll @这是文字"))
        self.fetch.assert_not_awaited()
        self.render.assert_not_called()

    async def test_random_fills_self_and_skips_disabled(self):
        with patch.object(manager, "check", side_effect=lambda user, key: key == "roll"):
            self.assertIn("key：roll", await self.send("/meme.random"))
            self.assertIn("101", self.fetch.await_args.args[-1].url)
            self.assertIn("key：roll", await self.send(Message("/meme.random ") + MessageSegment.at(202)))
            self.assertIn("202", self.fetch.await_args.args[-1].url)
        with patch.object(manager, "check", return_value=False):
            self.assertIn("没有匹配", await self.send("/meme.random"))
        self.assertEqual(self.render.call_count, 2)

    async def test_reply_image_and_attached_image(self):
        picture = Message(MessageSegment.image(b"synthetic"))
        reply = dict(message_type="group", message_id=55, real_id=55, time=1,
                     sender={"user_id": 303}, group_id=70, message=picture)
        for sent in [await self.send("/meme roll", reply=reply), await self.send(Message("/meme roll ") + picture)]:
            self.assertIn("key：roll", sent)
        self.assertEqual(self.fetch.await_count, 2)
        for call in self.fetch.await_args_list:
            self.assertEqual(call.args[-1].url, picture[0].data["file"])

    async def test_no_caption_takeover_and_no_permission_fallback(self):
        for text in ("/meme 问题不大", "/meme rolling", "/配字 roll", "/caption roll"):
            self.assertIn("图片", await self.send(text))
        with patch.object(manager, "check", return_value=False):
            self.assertIn("不可用", await self.send("/meme roll"))
        self.policy.return_value = {"memes": [555]}
        for text in ("/meme roll", "/meme.random", "/meme.info roll", "/meme.preview roll", "/meme.list"):
            self.assertEqual("", await self.send(text), text)
        self.fetch.assert_not_awaited()

    async def test_list_info_preview_and_search(self):
        with patch.object(manager, "check", side_effect=lambda user, key: key != "hug"):
            listing = await self.send("/meme.list")
            self.assertIn("roll  滚", listing)
            self.assertNotIn("hug", listing)
            self.assertIn("页码范围", await self.send("/meme.list 2"))
        with patch.object(manager, "find", return_value=[self.items["roll"]]):
            for cmd in ("/meme.info roll", "/meme.preview roll", "/表情详情 滚"):
                self.assertIn("表情名：roll", await self.send(cmd), cmd)
        self.assertIn("roll (滚)", await self.send("/meme.search roll"))
        self.assertIn("/meme.preview", await self.send("/meme.info"))
        self.record.assert_not_awaited()

    async def test_old_chinese_and_wrong_parameter_count(self):
        with patch.object(upstream, "process", new_callable=AsyncMock) as process:
            await self.send("/滚 自己")
            self.assertEqual(process.await_args.args[5].key, "roll")
        self.assertIn("/meme.info roll", await self.send("/meme roll 我是多余的文字"))
        self.assertEqual("", await self.send("meme roll"))
        self.render.assert_not_called()
