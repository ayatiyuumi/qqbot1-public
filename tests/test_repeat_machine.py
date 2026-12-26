"""复读门槛的离线回归：真实消息模型、临时名单与受控发送，不注册机器人入口。"""

import ast
import asyncio
import json
from pathlib import Path
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message, MessageSegment, PrivateMessageEvent


def load_repeat_module(config_file: Path) -> ModuleType:
    """执行真实源码函数；仅移除响应器注册和装饰器，避免导入期注册真实插件。"""
    source = Path(__file__).resolve().parents[1] / "src/plugins/repeat_machine/__init__.py"
    tree = ast.parse(source.read_text(encoding="utf-8"), filename=str(source))
    selected = []
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "repeat_machine"
            for target in node.targets
        ):
            continue
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            node.decorator_list = []
        selected.append(node)
    tree.body = selected
    module = ModuleType("repeat_machine_test_module")
    module.__file__ = str(config_file.with_name("__init__.py"))
    exec(compile(ast.fix_missing_locations(tree), str(source), "exec"), module.__dict__)
    module._CONFIG_FILE = config_file
    return module


class RepeatMachineTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        # 所有配置读取和改写都落到临时目录；生产 QQ 名单不会被测试读取或覆盖。
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.config_file = Path(self.temp.name) / "config.json"
        self.module = load_repeat_module(self.config_file)
        self.configure([10001])
        self.matcher = SimpleNamespace(send=AsyncMock())

    def configure(self, users) -> None:
        self.config_file.write_text(
            json.dumps({"early_repeat_users": users}, ensure_ascii=False), encoding="utf-8"
        )

    def event(self, user: int, content="早", *, group: int | None = 202):
        message = Message(content)
        payload = dict(
            time=0, self_id=11, post_type="message", message_id=1, user_id=user,
            message=message, original_message=message, raw_message=str(message), font=0, sender={},
        )
        if group is not None:
            payload.update(message_type="group", sub_type="normal", group_id=group)
            return GroupMessageEvent.model_validate(payload)
        payload.update(message_type="private", sub_type="friend")
        return PrivateMessageEvent.model_validate(payload)

    async def receive(self, user: int, content="早", *, group: int | None = 202) -> None:
        await self.module.handle_repeat(self.event(user, content, group=group), self.matcher)

    async def test_configured_whitelisted_current_sender_repeats_second_message(self) -> None:
        await self.receive(101)
        self.matcher.send.assert_not_awaited()
        await self.receive(10001)
        self.matcher.send.assert_awaited_once_with(Message("早"))

    async def test_whitelisted_first_author_does_not_lower_next_senders_threshold(self) -> None:
        await self.receive(10001)
        await self.receive(101)
        self.matcher.send.assert_not_awaited()
        await self.receive(102)
        self.matcher.send.assert_awaited_once_with(Message("早"))

    async def test_other_people_repeat_only_on_third_message(self) -> None:
        await self.receive(101)
        await self.receive(102)
        self.matcher.send.assert_not_awaited()
        # 不要求三个不同的人；A、B、A 的连续接话同样是第三条。
        await self.receive(101)
        self.matcher.send.assert_awaited_once_with(Message("早"))

    async def test_same_sender_spam_does_not_advance_repeat_count(self) -> None:
        for _ in range(5):
            await self.receive(101)
        await self.receive(102)
        self.matcher.send.assert_not_awaited()
        for _ in range(5):
            await self.receive(102)
        self.matcher.send.assert_not_awaited()
        await self.receive(101)
        self.matcher.send.assert_awaited_once_with(Message("早"))

    async def test_whitelisted_sender_cannot_trigger_by_self_spamming(self) -> None:
        for _ in range(5):
            await self.receive(10001)
        await self.receive(101)
        self.matcher.send.assert_not_awaited()
        await self.receive(10001)
        self.matcher.send.assert_awaited_once_with(Message("早"))

    async def test_one_round_sends_once_even_when_more_people_join(self) -> None:
        await self.receive(101)
        await self.receive(10001)
        for user in (102, 103, 10001, 101):
            await self.receive(user)
        self.matcher.send.assert_awaited_once_with(Message("早"))

    async def test_different_text_starts_new_round(self) -> None:
        await self.receive(101)
        await self.receive(10001)
        await self.receive(102, "晚安")
        await self.receive(103, "晚安")
        self.assertEqual(self.matcher.send.await_count, 1)
        await self.receive(104, "晚安")
        self.assertEqual(self.matcher.send.await_count, 2)
        self.assertEqual(self.matcher.send.await_args.args[0], Message("晚安"))

    async def test_command_pure_image_at_and_blank_message_break_continuity(self) -> None:
        for interruption in (" /help", MessageSegment.image("fixture.png"),
                             MessageSegment.at(101), "　 "):
            with self.subTest(interruption=str(interruption)):
                self.module._last.clear()
                self.matcher.send.reset_mock()
                await self.receive(101)
                await self.receive(102)
                await self.receive(103, interruption)
                await self.receive(104)
                await self.receive(105)
                self.matcher.send.assert_not_awaited()
                await self.receive(106)
                self.matcher.send.assert_awaited_once_with(Message("早"))

    async def test_earlier_matcher_stopping_a_command_still_interrupts_previous_round(self):
        await self.receive(101)
        await self.receive(102)
        # /本群设置 在更前的响应器中结束，复读机的 handler 不会被调用。
        await self.module.break_interrupted_round(self.event(103, "/本群设置"))
        await self.receive(104)
        self.matcher.send.assert_not_awaited()
        await self.receive(105)
        await self.receive(106)
        self.matcher.send.assert_awaited_once_with(Message("早"))

    async def test_same_caption_on_different_pictures_is_not_a_text_chain(self):
        for index in (101, 102, 103):
            await self.receive(index, Message("这张") + MessageSegment.image(f"{index}.png"))
        self.matcher.send.assert_not_awaited()
        for index in (104, 105, 106):
            await self.receive(index, MessageSegment.at(index) + Message("帮一下"))
        self.matcher.send.assert_not_awaited()

    async def test_bot_message_neither_starts_nor_breaks_a_round(self) -> None:
        await self.receive(11)
        self.assertEqual(self.module._last, {})
        await self.receive(101)
        await self.receive(11, "机器人其它回复")
        await self.receive(10001)
        self.matcher.send.assert_awaited_once_with(Message("早"))

    async def test_group_counts_are_independent(self) -> None:
        await self.receive(101, group=202)
        await self.receive(102, group=303)
        await self.receive(103, group=202)
        self.matcher.send.assert_not_awaited()
        await self.receive(104, group=202)
        self.assertEqual(self.matcher.send.await_count, 1)
        await self.receive(10001, group=303)
        self.assertEqual(self.matcher.send.await_count, 2)

    async def test_private_messages_are_ignored_by_default(self) -> None:
        for user in (101, 10001, 101):
            await self.receive(user, group=None)
        self.matcher.send.assert_not_awaited()
        self.assertEqual(self.module._last, {})

    async def test_qq_faces_repeat_with_original_supported_segments(self) -> None:
        content = Message("好") + MessageSegment.face(76)
        await self.receive(101, content)
        await self.receive(102, content)
        self.matcher.send.assert_not_awaited()
        await self.receive(103, content)
        self.matcher.send.assert_awaited_once_with(content)

    async def test_different_qq_face_breaks_previous_round(self) -> None:
        await self.receive(101, MessageSegment.face(76))
        await self.receive(102, MessageSegment.face(76))
        await self.receive(103, MessageSegment.face(77))
        await self.receive(104, MessageSegment.face(77))
        self.matcher.send.assert_not_awaited()
        await self.receive(105, MessageSegment.face(77))
        self.matcher.send.assert_awaited_once_with(Message(MessageSegment.face(77)))

    async def test_too_short_content_breaks_previous_round(self) -> None:
        self.module.MIN_LENGTH = 2
        await self.receive(101, "早安")
        await self.receive(102, "早安")
        await self.receive(103, "好")
        await self.receive(104, "早安")
        await self.receive(105, "早安")
        self.matcher.send.assert_not_awaited()
        await self.receive(106, "早安")
        self.matcher.send.assert_awaited_once_with(Message("早安"))

    async def test_explicit_empty_whitelist_removes_default_early_repeat(self) -> None:
        self.configure([])
        await self.receive(101)
        await self.receive(10001)
        self.matcher.send.assert_not_awaited()
        await self.receive(102)
        self.matcher.send.assert_awaited_once_with(Message("早"))

    async def test_config_change_takes_effect_on_next_qualifying_message(self) -> None:
        self.configure([])
        await self.receive(101)
        self.configure([102])
        await self.receive(102)
        self.assertEqual(self.matcher.send.await_count, 1)
        # 新一轮撤销快捷名单后，原名单用户第二条也必须等待第三条。
        await self.receive(101, "新一轮")
        self.configure([])
        await self.receive(102, "新一轮")
        self.assertEqual(self.matcher.send.await_count, 1)
        await self.receive(103, "新一轮")
        self.assertEqual(self.matcher.send.await_count, 2)

    def test_config_normalizes_numeric_ids_and_ignores_invalid_entries(self) -> None:
        self.configure([10001, " 10001 ", "00102", 0, -1, True,
                        False, None, {}, "name", "", 12.5])
        self.assertEqual(self.module._load_early_repeat_users(), {"10001", "102"})

    def test_missing_config_has_no_early_repeat_users(self) -> None:
        self.module._CONFIG_FILE = self.config_file.with_name("absent.json")
        self.assertEqual(self.module._load_early_repeat_users(), set())

    def test_malformed_config_uses_normal_threshold_instead_of_default(self) -> None:
        for content in ('{"early_repeat_users": ', '[]', '{}',
                        '{"early_repeat_users": "10001"}', 'null'):
            with self.subTest(content=content):
                self.config_file.write_text(content, encoding="utf-8")
                self.assertEqual(self.module._load_early_repeat_users(), set())

    async def test_in_flight_send_does_not_duplicate_or_overwrite_newer_content(self) -> None:
        entered, release = asyncio.Event(), asyncio.Event()

        async def delayed_send(message):
            entered.set()
            await release.wait()

        self.matcher.send.side_effect = delayed_send
        await self.receive(101)
        task = asyncio.create_task(self.receive(10001))
        try:
            await asyncio.wait_for(entered.wait(), timeout=1)
            # 发送尚未返回，后续相同内容也不能让这一轮再次发送。
            await self.receive(102)
            self.matcher.send.assert_awaited_once()
            # 更晚的新内容先落入状态；旧 send 完成后不能覆盖它。
            await self.receive(103, "新内容")
            release.set()
            await task
            self.assertEqual(self.module._last["group_202"]["sig"], "t:新内容")
        finally:
            release.set()
            if not task.done():
                await task
        self.matcher.send.side_effect = None
        await self.receive(104, "新内容")
        self.assertEqual(self.matcher.send.await_count, 1)
        await self.receive(105, "新内容")
        self.assertEqual(self.matcher.send.await_count, 2)


if __name__ == "__main__":
    unittest.main()
