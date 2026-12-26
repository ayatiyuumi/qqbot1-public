"""图库单字母命令不能截走以同一字母开头的更长指令。"""

import unittest
from unittest.mock import Mock

import nonebot
from nonebot.adapters.onebot.v11 import PrivateMessageEvent
from nonebot.rule import TrieRule

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init(_env_file=None, driver="~fastapi+~httpx", command_start={"/"}, superusers=set())

from src.plugins.image_store import handlers


def event(text):
    return PrivateMessageEvent.model_validate(dict(
        time=0, self_id=11, post_type="message", message_type="private", sub_type="friend",
        message_id=1, user_id=101, message=text, original_message=text, raw_message=text,
        font=0, sender={},
    ))


class ShortCommandBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def matches(self, matcher, text):
        message = event(text)
        state = {}
        TrieRule.get_value(Mock(), message, state)
        return await matcher.check_rule(Mock(), message, state)

    async def test_longer_community_names_are_not_gallery_actions(self):
        for local, text in (
            (handlers.r_cmd, "/随机表情"), (handlers.r_cmd, "/随机表情 示例"),
            (handlers.del_cmd, "/删除词云形状"), (handlers.del_cmd, "/删除问候"),
            (handlers.del_cmd, "/删除订阅 名称"), (handlers.del_cmd, "/deldy sample"),
            (handlers.l_cmd, "/搜源 -h"),
        ):
            with self.subTest(text=text):
                self.assertFalse(await self.matches(local, text))
        self.assertTrue(await self.matches(handlers.r_cmd, "/随机 表情"))
        self.assertTrue(await self.matches(handlers.del_cmd, "/删除 [abcd1234]"))
        self.assertTrue(await self.matches(handlers.l_cmd, "/搜 源"))

    async def test_gif_commands_are_not_taken_by_get_alias(self):
        for text in ("/gif变速 2x", "/gif倒放", "/gif分解", "/gif合成 0.1", "/google"):
            with self.subTest(text=text):
                self.assertFalse(await self.matches(handlers.get_cmd, text))

    async def test_spaced_and_cjk_image_commands_still_match(self):
        cases = (
            (handlers.get_cmd, "/g a1b2c3d4"),
            (handlers.get_cmd, "/get a1b2c3d4"),
            (handlers.get_cmd, "/geta1b2c3d4"),
            (handlers.get_cmd, "/取 a1b2c3d4"),
            (handlers.get_cmd, "/g"),
            (handlers.l_cmd, "/l 猫"),
            (handlers.l_cmd, "/l猫"),
            (handlers.l_cmd, "/list 猫"),
            (handlers.l_cmd, "/搜索猫"),
            (handlers.r_cmd, "/r 猫"),
            (handlers.r_cmd, "/r"),
            (handlers.r_cmd, "/random 猫"),
            (handlers.f_cmd, "/f 猫"),
            (handlers.f_cmd, "/f猫"),
            (handlers.f_cmd, "/模糊 猫"),
            (handlers.save, "/s 猫"),
            (handlers.save, "/s猫"),
            (handlers.save, "/save 猫"),
        )
        for matcher, text in cases:
            with self.subTest(text=text):
                self.assertTrue(await self.matches(matcher, text))

    async def test_glued_ascii_is_left_for_longer_commands(self):
        self.assertFalse(await self.matches(handlers.r_cmd, "/rua"))
        self.assertFalse(await self.matches(handlers.save, "/steam消息"))
        self.assertFalse(await self.matches(handlers.l_cmd, "/lcat"))
        self.assertFalse(await self.matches(handlers.f_cmd, "/forget"))
        self.assertFalse(await self.matches(handlers.f_cmd, "/fcat"))
        self.assertFalse(await self.matches(handlers.get_cmd, "/ga1b2c3d4"))
