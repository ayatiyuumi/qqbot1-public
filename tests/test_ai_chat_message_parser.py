"""合成消息回归，覆盖转发展开、图片额度、附件顺序和命令引用范围。"""

import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import call, patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, Message, MessageSegment

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.ai_chat import config, group_context, message_parser, vision  # noqa: E402
from tests.test_ai_chat_mentions import group_event, member_bot  # noqa: E402


class ForwardTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot = member_bot()
        self.event = group_event(MessageSegment.forward("outer"))

    async def test_nested_overflow_stops_the_rest_of_this_record(self):
        # 首行加上 "> " 后只剩 8 个字符，放不下完整的内层记录。
        nested = {"type": "forward", "data": {"content": [{"message": "内层正文"}]}}
        self.bot.get_forward_msg.return_value = {"messages": [
            {"message": [{"type": "text", "data": {"text": "甲" * 3990}}, nested]},
            {"message": "乙"},
            {"message": [{"type": "image", "data": {"file": "skip"}}]},
            {"message": [{"type": "forward", "data": {"id": "skip"}}]},
        ]}
        with patch.object(vision, "prepare_image", return_value=(b"skip", "image/png")) as prepare:
            result = await message_parser.collect_chat(self.bot, self.event, attach_images=True)

        self.assertEqual(result.text.count("…（内容过长，已截断）"), 1)
        self.assertTrue(result.text.endswith("…（内容过长，已截断）\n【聊天记录结束】"))
        self.assertNotIn("乙", result.text)
        self.bot.get_forward_msg.assert_awaited_once_with(id="outer")
        prepare.assert_not_awaited()
        self.assertEqual(result.images, [])

    async def test_exact_limit_fits_and_alternate_api_shape_is_accepted(self):
        body = "甲" * 3998
        self.bot.get_forward_msg.side_effect = [TypeError("id"), {"message": {"message": body}}]
        text = await message_parser.collect_chat_text(self.bot, self.event)
        self.assertEqual(self.bot.get_forward_msg.await_args_list, [
            call(id="outer"), call(message_id="outer"),
        ])
        self.assertEqual(text, f"【合并转发的内容】\n【聊天记录】\n> {body}\n【聊天记录结束】")

    async def test_recursive_forward_does_not_fetch_past_depth_limit(self):
        self.bot.get_forward_msg.return_value = {"messages": [
            {"message": [{"type": "forward", "data": {"id": "outer"}}]},
        ]}
        text = await message_parser.collect_chat_text(self.bot, self.event)
        # 原来的缩进规则中，每条消息和内嵌转发各深入一级。
        self.assertEqual(self.bot.get_forward_msg.await_count, 3)
        self.assertIn("> " * 6 + "[嵌套过深，已省略]", text)

    async def test_node_wrapper_and_invalid_segment_keep_valid_text(self):
        sample = "[CQ:image,file=literal.png]"
        self.bot.get_forward_msg.return_value = {"nodes": [{"type": "node", "data": {"content": [
            {"type": ["bad"], "data": {}}, {"type": "text", "data": {"text": sample}},
        ]}}]}
        with patch.object(vision, "prepare_image") as prepare:
            result = await message_parser.collect_chat(self.bot, self.event, attach_images=True)
        self.assertIn("> " + sample, result.text)
        prepare.assert_not_awaited()

    async def test_failed_forward_does_not_log_the_response(self):
        self.bot.get_forward_msg.side_effect = RuntimeError("private-body")
        with patch("src.plugins.ai_chat.message_forward.logger.warning") as warning:
            await message_parser.collect_chat_text(self.bot, self.event)
        warning.assert_called_once()
        self.assertNotIn("private-body", str(warning.call_args))

    async def test_unavailable_forward_keeps_body_and_placeholder(self):
        self.bot.get_forward_msg.side_effect = RuntimeError("unavailable")
        event = group_event(Message("请解释") + MessageSegment.forward("unknown"))
        text = await message_parser.collect_chat_text(self.bot, event)
        self.assertEqual(text, "【合并转发的内容】\n[合并转发]\n\n【这条消息】\n请解释")

    async def test_invalid_forward_data_does_not_drop_the_question(self):
        event = group_event(Message("里面说了什么") + MessageSegment.forward("broken"))
        event.get_message()[-1].data = ["bad payload"]
        text = await message_parser.collect_chat_text(self.bot, event)
        self.assertEqual(text, "【合并转发的内容】\n[合并转发]\n\n【这条消息】\n里面说了什么")
        self.bot.get_forward_msg.assert_not_awaited()


class MessageImageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot = member_bot()
        self.enterContext(patch.object(config, "VISION_ENABLED", True))
        self.enterContext(patch.object(config, "VISION_MAX_IMAGES_PER_TURN", 3))
        self.prepare = self.enterContext(patch.object(vision, "prepare_image"))
        self.describe = self.enterContext(patch.object(vision, "describe_image"))
        self.update = self.enterContext(patch.object(group_context, "update_image_description"))

    async def test_reply_and_nested_forward_take_slots_before_body(self):
        # 即使正文的图片段在转发卡片前，额度也按引用、转发、正文的顺序分配。
        event = group_event(MessageSegment.image("body") + MessageSegment.forward("outer"))
        reply = MessageSegment.image("reply")
        event.reply = SimpleNamespace(message=Message(reply))
        outer = {"type": "image", "data": {"file": "outer"}}
        inner = {"type": "image", "data": {"file": "inner"}}
        nested = {"type": "forward", "data": {"content": [{"message": [inner]}]}}
        self.bot.get_forward_msg.return_value = {"messages": [{"message": [outer, nested]}]}
        attachments = [(name, "image/png") for name in (b"reply", b"outer", b"inner")]
        self.prepare.side_effect = attachments

        result = await message_parser.collect_chat(self.bot, event, attach_images=True)

        self.assertEqual(self.prepare.await_args_list, [call(self.bot, seg) for seg in (reply, outer, inner)])
        self.assertEqual(result.images, attachments)
        self.assertIn("[图片：附件3]", result.text)
        self.assertIn("第 1 张图片：未附带", result.text)
        self.describe.assert_not_awaited()
        self.update.assert_not_called()

    async def test_parallel_downloads_keep_order_and_failed_attempt_uses_slot(self):
        third_started = asyncio.Event()

        async def prepare(bot, seg):
            name = seg.data["file"]
            if name == "first":
                await asyncio.wait_for(third_started.wait(), timeout=1)
            elif name == "broken":
                return None
            elif name == "third":
                third_started.set()
            return name.encode(), "image/png"

        self.prepare.side_effect = prepare
        event = group_event(Message([MessageSegment.image(s) for s in ("first", "broken", "third", "extra")]))
        result = await message_parser.collect_chat(self.bot, event, attach_images=True)

        self.assertEqual(self.prepare.await_count, 3)
        self.assertEqual(result.images, [(b"first", "image/png"), (b"third", "image/png")])
        self.assertEqual(result.text.splitlines(), [
            "【图片内容】", "第 1 张图片：附件1", "第 2 张图片：无法读取",
            "第 3 张图片：附件2", "第 4 张图片：未附带",
        ])

    async def test_description_mode_only_writes_body_descriptions_to_current_message(self):
        event = group_event(Message([MessageSegment.image(s) for s in ("a", "b", "c")]))
        event.reply = SimpleNamespace(message=Message(MessageSegment.image("reply")))
        self.describe.side_effect = ["引用图", "甲", "乙"]

        result = await message_parser.collect_chat(self.bot, event)

        body = "第 1 张图片：甲\n第 2 张图片：乙\n第 3 张图片：未识别"
        self.assertIn("[图片：引用图]", result.text)
        self.assertIn(body, result.text)
        self.assertEqual(result.images, [])
        self.update.assert_called_once_with(event, body)
        self.prepare.assert_not_awaited()

    async def test_command_only_uses_explicit_reply_image_when_no_direct_image(self):
        direct, quoted = MessageSegment.image("direct"), MessageSegment.image("quoted")
        reply = Message("无关的引用文字") + quoted
        # 本条附图即使下载失败，也不能悄悄换成另一张图。
        self.prepare.side_effect = [None, (b"quoted", "image/png")]
        failed = await message_parser.collect_model_command_input(
            self.bot, Message("看图") + direct, reply_message=reply,
        )
        fallback = await message_parser.collect_model_command_input(
            self.bot, Message("看图"), reply_message=reply,
        )

        self.assertEqual(self.prepare.await_args_list, [call(self.bot, direct), call(self.bot, quoted)])
        self.assertTrue(failed.has_image_input)
        self.assertEqual(failed.images, [])
        self.assertTrue(fallback.has_image_input)
        self.assertEqual(fallback.images, [(b"quoted", "image/png")])
        self.assertEqual(fallback.text, "看图")
        self.describe.assert_not_awaited()

    async def test_edit_sources_combine_direct_and_quoted_images_before_lookback(self):
        direct = MessageSegment.image("direct")
        quoted = {"type": "mface", "data": {"url": "https://example.invalid/sticker.png"}}
        event = group_event(Message(direct))
        event.reply = SimpleNamespace(message=[{"type": "mface", "data": {}}, quoted])
        expected = [(b"direct", "image/png"), (b"quoted", "image/png")]
        with (
            patch.object(vision, "prepare_image_for_imagine", side_effect=expected) as edit,
            patch.object(group_context, "recent_image_targets") as recent,
        ):
            images = await message_parser.collect_source_images(self.bot, event, include_lookback=True)

        self.assertEqual(edit.await_args_list, [call(self.bot, direct), call(self.bot, quoted)])
        self.assertEqual(images, expected)
        recent.assert_not_called()
        self.prepare.assert_not_awaited()
        self.describe.assert_not_awaited()
