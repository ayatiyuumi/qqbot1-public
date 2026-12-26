"""使用真实 NoneBot 路由和模拟 OneBot，逐条检查用户输入、会话隔离和回复次数。"""

import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import nonebot
from nonebot.adapters.onebot.v11 import (
    Adapter, Bot, GroupMessageEvent, Message, MessageSegment, PrivateMessageEvent,
)
from nonebot.message import handle_event

from src.bot_core import json_store

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init(_env_file=None, log_level="WARNING", command_start={"/"})
    nonebot.get_driver().register_adapter(Adapter)

# 导入时只建空集合。后面的增删都使用各测试自己的临时路径。
with patch.object(json_store.JsonCollection, "load", side_effect=lambda path, current, logger: current):
    for plugin in ("group_settings", "group_knowledge", "chat_summary", "group_quotes", "reminders", "pick_one"):
        if not nonebot.get_plugin(plugin):
            nonebot.load_plugin("src.plugins." + plugin)

from src.bot_core import debug_trace
from src.plugins.chat_summary import handlers as summary
from src.plugins.group_knowledge import config as knowledge
from src.plugins.group_quotes import store as quotes
from src.plugins.group_settings import config as settings
from src.plugins.reminders import config as reminders


class UserCommandDispatchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for module, field, value in (
            (knowledge, "DATA_FILE", root / "knowledge.json"),
            (knowledge, "_data", {"entries": []}),
            (reminders, "DATA_FILE", root / "reminders.json"),
            (reminders, "_data", {"reminders": []}),
            (settings, "_data", {"groups": {}}),
            (quotes, "_records", json_store.GroupRecords(root / "quotes.json")),
            (debug_trace, "ROOT", root / "trace"),
            (summary, "_call_llm", AsyncMock(side_effect=AssertionError("unexpected model call"))),
        ):
            self.enterContext(patch.object(module, field, value))
        self.bot = Bot(Adapter(nonebot.get_driver()), "901")
        self.sent = []
        self.mid = 0

        async def api(bot, api, **data):
            self.assertIn(api, {"send_msg", "send_group_msg", "send_private_msg"})
            self.sent.append(data)
            return {"message_id": len(self.sent)}

        self.enterContext(patch.object(Adapter, "_call_api", side_effect=api))

    async def send(self, text, *, group=70, user=11, to_me=False, pages=False):
        self.mid += 1
        message = Message(MessageSegment.text(text))
        common = dict(time=int(time.time()), self_id=901, post_type="message", user_id=user,
                      message_id=self.mid, message=message, original_message=message.copy(),
                      raw_message=str(message), font=0, to_me=to_me or group is None,
                      sender={"user_id": user, "nickname": "测试", "role": "member"})
        if group is None:
            event = PrivateMessageEvent(**common, message_type="private", sub_type="friend")
        else:
            event = GroupMessageEvent(**common, message_type="group", sub_type="normal", group_id=group)
        previous = len(self.sent)
        await handle_event(self.bot, event)
        messages = [Message(row["message"]) for row in self.sent[previous:]]
        if pages:
            self.assertGreaterEqual(len(messages), 1)
        else:
            self.assertEqual(len(messages), 1, text[:64])
        for msg in messages:
            self.assertLessEqual(len(msg.extract_plain_text()), 2200)
            self.assertFalse(any(seg.type == "at" and str(seg.data.get("qq")) == "all" for seg in msg))
        return "".join(msg.extract_plain_text() for msg in messages)

    async def test_community_queries_do_not_search_the_local_knowledge_base(self):
        for text in ("/查看棋盘", "/查看棋局", "/查看订阅 示例"):
            event = GroupMessageEvent.model_validate(dict(
                time=0, self_id=901, post_type="message", message_type="group", sub_type="normal",
                message_id=121, user_id=11, group_id=70, message=text, original_message=text,
                raw_message=text, font=0, sender={},
            ))
            with self.subTest(text=text), patch.object(knowledge, "search_entries") as local:
                await handle_event(self.bot, event)
                local.assert_not_called()
        self.assertIn("没有找到", await self.send("/查 看棋盘"))

    async def test_group_only_commands_explain_the_scope_in_private(self):
        for text in ("/总结", "/群设置"):
            with self.subTest(text=text):
                self.assertIn("群", await self.send(text, group=None))
        summary._call_llm.assert_not_awaited()

    async def test_copy_id_from_knowledge_list_and_remove_only_one(self):
        self.assertIn("#1", await self.send("/记住 示例地址 #服务器"))
        self.assertIn("#2", await self.send("/记住 示例时间"))
        self.assertIn("#1", await self.send("/群记忆"))
        self.assertNotIn("示例地址", await self.send("/群记忆", group=71))
        self.assertNotIn("已删除", await self.send("/忘记 #1", group=71))
        self.assertNotIn("已删除", await self.send("/忘记 1 2"))
        self.assertIn("已删除", await self.send("/忘记 #1"))
        self.assertIn("示例时间", await self.send("/群记忆"))

    async def test_natural_knowledge_keeps_second_line_and_requires_content(self):
        await self.send("记住，第一行\n第二行 #测试", to_me=True)
        self.assertIn("第二行", await self.send("/查 #测试"))
        self.assertIn("内容", await self.send("记住，#标签", to_me=True))
        self.assertEqual(len(knowledge._data["entries"]), 1)

    async def test_page_numbers_and_tag_filters_survive_next_page(self):
        for i in range(knowledge.PAGE_SIZE + 1):
            knowledge.add_entry("group:70", f"集合{i}号", ["样本"], "11")
        knowledge.add_entry("group:70", "其它记录", ["其它"], "11")
        quick = await self.send("/查 #样本")
        self.assertIn("/群记忆", quick)
        self.assertIn("#样本", quick.split("/群记忆")[-1])
        self.assertIn("/群记忆 2 #样本", await self.send("/群记忆 #样本"))
        last = await self.send("/群记忆 2 #样本")
        self.assertIn("第 2/2 页", last)
        self.assertNotIn("其它记录", last)
        for query in ("/群记忆 0", "/群记忆 3", "/群记忆 9 #样本"):
            with self.subTest(query=query):
                self.assertIn("页", await self.send(query))

    async def test_long_confirmation_and_literal_qq_text(self):
        text = "盒子[CQ:at,qq=all]" + "测" * 2400
        self.assertIn(text, await self.send("/记住 " + text, pages=True))
        self.assertIn(text, await self.send("/查 盒子", pages=True))

    async def test_reminders_in_group_and_private(self):
        self.assertIn("15:30", await self.send("/提醒 明天下午三点半 看书"))
        self.assertNotIn("看书", await self.send("/我的提醒", group=None))
        self.assertNotIn("已删除", await self.send("/取消提醒 #1", user=12))
        self.assertIn("已删除", await self.send("/取消提醒 #1"))
        self.assertIn("周期", await self.send("每天14:30提醒我喝水", group=None))
        self.assertNotIn("喝水", await self.send("/我的提醒"))

    async def test_write_failure_does_not_look_successful(self):
        await self.send("/记住 甲")
        for text in ("/记住 乙", "/忘记 1", "/语录加 一句话", "/提醒 5分钟后 喝水"):
            with self.subTest(text=text), patch.object(
                knowledge if text.startswith(("/记住", "/忘记")) else
                reminders if text.startswith("/提醒") else json_store,
                "atomic_write_json", side_effect=OSError("mock disk full"),
            ):
                result = await self.send(text)
                self.assertRegex(result, "失败|没能保存|未保存|暂时无法")
        self.assertEqual([row["content"] for row in knowledge.list_entries("group:70")[0]], ["甲"])
        self.assertFalse(reminders._data["reminders"])

    async def test_literal_draw_and_copy_pasted_quote_number(self):
        self.assertIn("#1", await self.send("/语录加 示例"))
        self.assertIn("示例", await self.send("/语录 ＃１"))
        self.assertIn("已删", await self.send("/语录删 ＃１"))
        self.assertIn("[CQ:at,qq=all]", await self.send("/抽人 [CQ:at,qq=all] [CQ:at,qq=all]"))


if __name__ == "__main__":
    unittest.main()
