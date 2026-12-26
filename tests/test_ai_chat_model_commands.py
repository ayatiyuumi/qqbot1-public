"""用合成模型表注册真实命令，检查绑定、独立回复和发送后的旁听状态。"""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, GroupMessageEvent, Message, PrivateMessageEvent
from nonebot.exception import FinishedException
from nonebot.matcher import matchers
from nonebot.rule import TrieRule


def setUpModule():
    global handlers, group_context, command_images
    folder = unittest.enterModuleContext(tempfile.TemporaryDirectory())
    db = Path(folder) / "ai_chat.db"
    unittest.enterModuleContext(patch.dict("os.environ", {"AI_CHAT_DB": str(db)}))
    try:
        nonebot.get_driver()
    except ValueError:
        nonebot.init(_env_file=None, command_start={"/"})
        nonebot.get_driver().register_adapter(Adapter)
    from src.bot_core import sqlite_store
    unittest.enterModuleContext(patch.object(sqlite_store, "DEFAULT_DB", db))
    unittest.addModuleCleanup(sqlite_store.close_all)

    # 注册发生在首次导入时。只提供测试模型，既不打开本机模型表，也不使用真实密钥。
    models = [
        {"command": command, "model": model, "base_url": "https://example.invalid", "api_key": key}
        for command, model, key in (
            ("demoa", "missing", ""), ("demob", "second", "test"),
            ("demoa", "first-ready", "test"), ("demoa", "another", "test"),
            ("unconfigured", "empty", ""),
        )
    ]
    exists, read_text = Path.exists, Path.read_text

    def read(path, *args, **kwargs):
        if path.name == "models.json":
            return json.dumps(models)
        return read_text(path, *args, **kwargs)

    with (
        patch("src.command_registry._load_commands", return_value={}),
        patch.object(Path, "exists", lambda path: path.name == "models.json" or exists(path)),
        patch.object(Path, "read_text", read),
    ):
        from src.plugins.ai_chat import handlers, group_context, command_images


class IndependentModelCommands(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot = SimpleNamespace(self_id=999)
        self.matcher = SimpleNamespace(send=AsyncMock(), finish=AsyncMock(side_effect=FinishedException))
        self.record = self.enterContext(patch.object(handlers.health, "record"))
        self.enterContext(patch.object(group_context, "_own_private", {}))
        self.enterContext(patch.object(handlers.llm, "borrow_http_client", side_effect=AssertionError("禁止联网")))

    async def command(self, name, *, group=False):
        # 用真实前缀选择响应器。仅按函数默认值查找会漏掉同名重复注册。
        raw = f"/{name} 问题"
        common = dict(
            time=0, self_id=999, post_type="message", user_id=201, message_id=10,
            message=Message(raw), original_message=Message(raw), raw_message=raw, font=0, sender={},
        )
        if group:
            event = GroupMessageEvent(**common, message_type="group", sub_type="normal", group_id=100)
        else:
            event = PrivateMessageEvent(**common, message_type="private", sub_type="friend")
        state = {}
        TrieRule.get_value(self.bot, event, state)
        found = []
        for matcher in matchers[5]:
            for dep in matcher.handlers:
                if getattr(dep.call, "__name__", "") == "_handler" and await matcher.rule(self.bot, event, state):
                    found.append(dep.call)
        self.assertEqual(len(found), 1, name)
        return found[0], event

    def note_send(self, text):
        group_context.note_own_send(
            self.bot, "send_private_msg", {"user_id": 201, "message": Message(text)}, {"message_id": 11},
        )

    async def test_each_command_binds_the_first_ready_model_once(self):
        with patch.object(handlers.llm, "call_model", return_value="答复") as call:
            for command, expected in (("demoa", "first-ready"), ("demob", "second")):
                with self.subTest(command=command):
                    handler, event = await self.command(command)
                    model = handler.__defaults__[-1]
                    self.assertEqual(model["model"], expected)
                    call.reset_mock()
                    with self.assertRaises(FinishedException):
                        await handler(self.bot, event, self.matcher, Message("问题"))
                    call.assert_awaited_once_with(
                        model, [{"role": "user", "content": "问题"}], thinking=handlers.config.THINKING_DEFAULT,
                    )
                    self.assertIs(call.await_args.args[0], model)

    async def test_unconfigured_only_command_still_explains_the_missing_key(self):
        handler, event = await self.command("unconfigured")
        with self.assertRaises(FinishedException):
            await handler(self.bot, event, self.matcher, Message("问题"))
        self.matcher.send.assert_awaited_once()
        sent = self.matcher.send.await_args
        text = sent.args[0].data["text"]
        self.assertIn("还没配置密钥", text)
        self.assertNotIn("api_key", text)
        self.assertNotIn("models.json", text)
        self.assertFalse(sent.kwargs["reply_message"])
        handlers.llm.borrow_http_client.assert_not_called()

    async def test_empty_input_only_shows_bound_usage(self):
        handler, event = await self.command("demob", group=True)
        with (
            patch.object(handlers.llm, "call_model") as call,
            patch.object(command_images, "generate") as draw,
            self.assertRaises(FinishedException),
        ):
            await handler(self.bot, event, self.matcher, Message())
        self.matcher.finish.assert_awaited_once_with("用法：/demob 你想说的话", reply_message=True)
        call.assert_not_awaited()
        draw.assert_not_awaited()
        self.record.assert_not_called()

    async def test_group_chunks_are_literal_text_and_only_first_quotes(self):
        handler, event = await self.command("demob", group=True)
        answer = "[CQ:at,qq=all]" + "字" * 4400 + "\n[SEARCH:保留标记]"
        with patch.object(handlers.llm, "call_model", return_value=answer), self.assertRaises(FinishedException):
            await handler(self.bot, event, self.matcher, Message("问题"))
        sent = self.matcher.send.await_args_list
        self.assertGreater(len(sent), 1)
        self.assertTrue(all(c.args[0].type == "text" and len(c.args[0].data["text"]) <= 2200 for c in sent))
        self.assertEqual("".join(c.args[0].data["text"] for c in sent), answer)
        self.assertEqual([c.kwargs["reply_message"] for c in sent], [True] + [False] * (len(sent) - 1))
        self.record.assert_called_once_with("ai_chat", "model", elapsed=ANY)

    async def test_model_exception_records_failure_and_restores_context(self):
        handler, event = await self.command("demob")
        error = RuntimeError("模拟失败")
        with patch.object(handlers.llm, "call_model", side_effect=error), self.assertRaises(RuntimeError) as raised:
            await handler(self.bot, event, self.matcher, Message("问题"))
        self.assertIs(raised.exception, error)
        self.record.assert_called_once_with("ai_chat", "model", ok=False, error=error, elapsed=ANY)
        self.matcher.send.assert_not_awaited()
        self.note_send("后续正常回复")
        self.assertIn("后续正常回复", group_context.format_own_private(201))

    async def test_image_failure_records_only_the_image_stage(self):
        handler, event = await self.command("demob")
        error = ValueError("内部模拟故障")
        with (
            patch.object(command_images, "generate", side_effect=error),
            patch.object(handlers.llm, "call_model") as call,
            self.assertRaises(FinishedException),
        ):
            await handler(self.bot, event, self.matcher, Message("画图"))
        self.record.assert_called_once_with("ai_chat", "command.image", ok=False, error=error)
        call.assert_not_awaited()
        reply = self.matcher.finish.await_args.args[0]
        self.assertEqual(reply.type, "text")
        self.assertNotIn(str(error), reply.data["text"])

    async def test_cancelled_send_restores_context_without_recording_the_command(self):
        handler, event = await self.command("demob")

        async def send(message, **kwargs):
            self.note_send(message)
            raise asyncio.CancelledError()

        self.matcher.send.side_effect = send
        with patch.object(handlers.llm, "call_model", return_value="独立答复"), self.assertRaises(asyncio.CancelledError):
            await handler(self.bot, event, self.matcher, Message("问题"))
        self.matcher.finish.assert_not_awaited()
        self.assertEqual(group_context.format_own_private(201), "")
        self.note_send("后续正常回复")
        self.assertIn("后续正常回复", group_context.format_own_private(201))
