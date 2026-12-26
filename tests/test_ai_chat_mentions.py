"""群聊 @ 身份回归；全部使用合成消息，不连接 QQ、模型或真实数据文件。

请在不含真实配置/聊天记录的隔离源码副本中运行本文件。检查的不只是 QQ 号的
格式化，还包括适配器摘掉 @ 后、命令参数、引用和转发实际交给模型的输入。
"""

import ast
import asyncio
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, GroupMessageEvent, Message, MessageSegment
from nonebot.exception import FinishedException


try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.bot_core import qq_mentions  # noqa: E402
from src.plugins.ai_chat import config, group_context, handlers, message_parser  # noqa: E402
from src.plugins.chat_summary import context as summary_context, handlers as summary_handlers  # noqa: E402


BOT_ID = 999
GROUP_ID = 100


def group_event(message="", *, original=None, user=101, message_id=1, card="提问者"):
    """分开原始消息和适配器处理后的消息，模拟群聊中 at 被摘掉的情形。"""
    message = Message(message)
    original_message = Message(message) if original is None else Message(original)
    event = GroupMessageEvent(
        time=0, self_id=BOT_ID, post_type="message", sub_type="normal",
        user_id=user, message_type="group", group_id=GROUP_ID,
        message_id=message_id, message=message, original_message=original_message,
        raw_message=str(original_message), font=0,
        sender={"user_id": user, "card": card, "nickname": "备用昵称"}, to_me=True,
    )
    # OneBot 的构造校验会自动把 original_message 设成 message 的副本，忽略上面
    # 显式传入的值。真实运行中适配器是在事件构造完成后才摘掉 message 里的 at；
    # 在这里恢复原始字段，才能模拟“原始消息含 at、当前消息已经没有 at”的状态。
    event.original_message = original_message
    return event


def member_bot(*, members=None, error=None):
    members = members or {}

    async def lookup(**kwargs):
        if error is not None:
            raise error
        return members.get(kwargs["user_id"], {"card": "", "nickname": ""})

    return SimpleNamespace(
        get_group_member_info=AsyncMock(side_effect=lookup),
        get_forward_msg=AsyncMock(),
    )


class MentionTextTests(unittest.TestCase):
    def test_target_accepts_real_at_objects_and_raw_dicts(self):
        self.assertEqual(qq_mentions.mention_target(MessageSegment.at(123)), "123")
        self.assertEqual(qq_mentions.mention_target({"type": "at", "data": {"qq": "123"}}), "123")
        self.assertEqual(qq_mentions.mention_target(MessageSegment.at("all")), "all")

    def test_target_rejects_non_at_invalid_and_non_ascii_account_ids(self):
        invalid = (None, "", "0", "-123", "1.2", "１２３", "١٢٣", "allx", True)
        for value in invalid:
            with self.subTest(value=value):
                self.assertIsNone(qq_mentions.mention_target({"type": "at", "data": {"qq": value}}))
        for segment in (MessageSegment.text("@123"), {"type": "image", "data": {"qq": "123"}}):
            self.assertIsNone(qq_mentions.mention_target(segment))

    def test_account_label_keeps_account_even_when_name_is_present(self):
        self.assertEqual(qq_mentions.account_label(123, "小明"), "小明（QQ：123）")
        self.assertEqual(qq_mentions.account_label("123", "  小明  "), "小明（QQ：123）")
        self.assertEqual(qq_mentions.account_label(123), "QQ：123")

    def test_event_message_uses_original_even_when_processed_message_lost_at(self):
        original = MessageSegment.at(123) + Message(" 你好")
        event = group_event("你好", original=original)
        text = qq_mentions.text_with_mentions(qq_mentions.event_message(event))
        self.assertIn("123", text)
        self.assertIn("你好", text)

    def test_event_message_falls_back_when_original_is_missing(self):
        event = SimpleNamespace(get_message=lambda: MessageSegment.at(123) + Message("你好"))
        self.assertIn("123", qq_mentions.text_with_mentions(qq_mentions.event_message(event)))

    def test_plain_text_spaces_are_preserved(self):
        message = Message([MessageSegment.text("左  "), MessageSegment.text("  中\n右")])
        self.assertEqual(qq_mentions.text_with_mentions(message), "左    中\n右")

    def test_at_order_and_spaces_survive_text_rendering(self):
        message = Message([
            MessageSegment.text("左 "), MessageSegment.at(123),
            MessageSegment.text(" 中 "), MessageSegment.at(456), MessageSegment.text(" 右"),
        ])
        text = qq_mentions.text_with_mentions(message, names={"123": "甲", "456": "乙"})
        self.assertLess(text.index("左 "), text.index("123"))
        self.assertLess(text.index("123"), text.index(" 中 "))
        self.assertLess(text.index(" 中 "), text.index("456"))
        self.assertLess(text.index("456"), text.index(" 右"))
        self.assertIn("甲", text)
        self.assertIn("乙", text)

    def test_cq_string_message_carrier_is_parsed(self):
        text = qq_mentions.text_with_mentions("请 [CQ:at,qq=123] 回答")
        self.assertIn("QQ：123", text)
        self.assertNotIn("[CQ:at", text)
        self.assertIn("请 ", text)
        self.assertIn(" 回答", text)

    def test_literal_cq_inside_text_segment_is_not_promoted_to_real_at(self):
        literal = "举例：[CQ:at,qq=123]"
        message = Message(MessageSegment.text(literal))
        self.assertEqual(qq_mentions.text_with_mentions(message), literal)

    def test_all_is_rendered_and_bot_at_can_be_filtered(self):
        message = Message([MessageSegment.at(BOT_ID), MessageSegment.at("all"), MessageSegment.at(123)])
        text = qq_mentions.text_with_mentions(message, self_id=BOT_ID, skip_self=True)
        self.assertNotIn(str(BOT_ID), text)
        self.assertIn("全体", text)
        self.assertIn("123", text)

    def test_non_text_non_at_segments_images_stay_out_but_faces_are_labeled(self):
        message = Message([
            MessageSegment.image("https://example.invalid/image.jpg"),
            MessageSegment.face(182), MessageSegment.text("正文"),
        ])
        # 图片仍不在旁听文字里（识图另走）；系统表情会变成可读标签。
        self.assertEqual(qq_mentions.text_with_mentions(message), "[表情：笑哭]正文")


class MentionResolverTests(unittest.IsolatedAsyncioTestCase):
    async def test_group_card_has_priority_over_nickname_and_api_receives_real_ids(self):
        bot = member_bot(members={123: {"card": "  群名片  ", "nickname": "昵称"}})
        resolver = qq_mentions.MentionResolver(bot, group_id=GROUP_ID, self_id=BOT_ID)
        text = await resolver.format_mention(MessageSegment.at(123))
        self.assertIn("群名片", text)
        self.assertIn("QQ：123", text)
        self.assertNotIn("昵称", text)
        bot.get_group_member_info.assert_awaited_once_with(group_id=GROUP_ID, user_id=123, no_cache=False)

    async def test_empty_card_falls_back_to_nickname(self):
        bot = member_bot(members={123: {"card": "  ", "nickname": "  昵称  "}})
        text = await qq_mentions.MentionResolver(bot, group_id=GROUP_ID).format_mention(MessageSegment.at(123))
        self.assertIn("昵称", text)
        self.assertIn("QQ：123", text)

    async def test_same_name_different_accounts_stay_distinguishable(self):
        bot = member_bot(members={123: {"card": "同名"}, 456: {"card": "同名"}})
        resolver = qq_mentions.MentionResolver(bot, group_id=GROUP_ID)
        text = await resolver.render(Message([MessageSegment.at(123), MessageSegment.text(" 和 "), MessageSegment.at(456)]))
        self.assertEqual(text.count("同名"), 2)
        self.assertIn("QQ：123", text)
        self.assertIn("QQ：456", text)

    async def test_render_starts_different_member_lookups_together(self):
        second_started = asyncio.Event()

        async def lookup(**kwargs):
            user_id = kwargs["user_id"]
            if user_id == 123:
                await asyncio.wait_for(second_started.wait(), 0.3)
            else:
                second_started.set()
            return {"user_id": user_id, "card": str(user_id)}

        bot = member_bot()
        bot.get_group_member_info.side_effect = lookup
        text = await qq_mentions.MentionResolver(bot, group_id=GROUP_ID).render(
            Message([MessageSegment.at(123), MessageSegment.text(" 和 "), MessageSegment.at(456)])
        )
        self.assertIn("QQ：123", text)
        self.assertIn("QQ：456", text)
        self.assertEqual(bot.get_group_member_info.await_count, 2)

    async def test_repeated_target_is_queried_once_per_request(self):
        bot = member_bot(members={123: {"card": "甲"}})
        resolver = qq_mentions.MentionResolver(bot, group_id=GROUP_ID)
        first = await resolver.render(Message([MessageSegment.at(123), MessageSegment.at(123)]))
        second = await resolver.format_mention(MessageSegment.at(123))
        self.assertEqual(first.count("QQ：123"), 2)
        self.assertIn("QQ：123", second)
        bot.get_group_member_info.assert_awaited_once()

    async def test_lookup_failure_keeps_account_and_is_also_cached(self):
        bot = member_bot(error=RuntimeError("synthetic failure"))
        resolver = qq_mentions.MentionResolver(bot, group_id=GROUP_ID)
        first = await resolver.format_mention(MessageSegment.at(123))
        second = await resolver.format_mention(MessageSegment.at(123))
        self.assertIn("QQ：123", first)
        self.assertEqual(first, second)
        bot.get_group_member_info.assert_awaited_once()

    async def test_timeout_falls_back_to_account(self):
        bot = member_bot(error=TimeoutError("synthetic timeout"))
        text = await qq_mentions.MentionResolver(bot, group_id=GROUP_ID).format_mention(MessageSegment.at(123))
        self.assertIn("QQ：123", text)

    async def test_slow_member_api_is_interrupted_by_short_timeout(self):
        async def slow_lookup(**kwargs):
            await asyncio.Event().wait()

        bot = member_bot()
        bot.get_group_member_info.side_effect = slow_lookup
        with patch.object(qq_mentions, "_MEMBER_TIMEOUT_SECONDS", 0.01):
            text = await asyncio.wait_for(
                qq_mentions.MentionResolver(bot, group_id=GROUP_ID).format_mention(MessageSegment.at(123)),
                timeout=0.2,
            )
        self.assertIn("QQ：123", text)

    async def test_concurrent_repeated_target_uses_one_member_lookup(self):
        bot = member_bot(members={123: {"card": "甲"}})
        resolver = qq_mentions.MentionResolver(bot, group_id=GROUP_ID)
        results = await asyncio.gather(*(resolver.format_mention(MessageSegment.at(123)) for _ in range(5)))
        self.assertTrue(all("QQ：123" in text and "甲" in text for text in results))
        bot.get_group_member_info.assert_awaited_once()

    async def test_mismatched_returned_account_does_not_attach_another_members_name(self):
        bot = member_bot(members={123: {"user_id": 456, "card": "其他人的名字"}})
        text = await qq_mentions.MentionResolver(bot, group_id=GROUP_ID).format_mention(MessageSegment.at(123))
        self.assertIn("QQ：123", text)
        self.assertNotIn("其他人的名字", text)

    async def test_invalid_target_never_reaches_member_api(self):
        bot = member_bot()
        resolver = qq_mentions.MentionResolver(bot, group_id=GROUP_ID)
        for value in ("-123", "１２３", "0", None):
            await resolver.format_mention({"type": "at", "data": {"qq": value}})
        bot.get_group_member_info.assert_not_awaited()

    async def test_all_self_and_missing_group_do_not_query_member_api(self):
        bot = member_bot()
        resolver = qq_mentions.MentionResolver(bot, group_id=GROUP_ID, self_id=BOT_ID)
        all_text = await resolver.format_mention(MessageSegment.at("all"))
        self_text = await resolver.format_mention(MessageSegment.at(BOT_ID))
        private_text = await qq_mentions.MentionResolver(bot, self_id=BOT_ID).format_mention(MessageSegment.at(123))
        self.assertIn("全体", all_text)
        self.assertIn(str(BOT_ID), self_text)
        self.assertIn("QQ：123", private_text)
        bot.get_group_member_info.assert_not_awaited()

    async def test_member_lookups_are_bounded_and_every_target_keeps_account(self):
        bot = member_bot()
        message = Message([MessageSegment.at(user) for user in range(200, 216)])
        text = await qq_mentions.MentionResolver(bot, group_id=GROUP_ID).render(message)
        self.assertLessEqual(bot.get_group_member_info.await_count, 12)
        for user in range(200, 216):
            self.assertIn(f"QQ：{user}", text)

    async def test_literal_cq_text_does_not_trigger_lookup(self):
        bot = member_bot()
        literal = "[CQ:at,qq=123]"
        text = await qq_mentions.MentionResolver(bot, group_id=GROUP_ID).render(Message(MessageSegment.text(literal)))
        self.assertEqual(text, literal)
        bot.get_group_member_info.assert_not_awaited()


class CollectedMentionTests(unittest.IsolatedAsyncioTestCase):
    async def test_natural_message_restores_removed_at_from_original(self):
        original = MessageSegment.at(BOT_ID) + Message("看看 ") + MessageSegment.at(123) + Message(" 的账号")
        event = group_event("看看  的账号", original=original)
        bot = member_bot(members={123: {"card": "甲"}})
        text = await message_parser.collect_chat_text(bot, event)
        self.assertIn("甲", text)
        self.assertIn("QQ：123", text)
        self.assertNotIn(str(BOT_ID), text)
        self.assertIn("看看 ", text)
        self.assertIn(" 的账号", text)

    async def test_command_message_args_preserve_at_without_command_prefix(self):
        args = Message("看看 ") + MessageSegment.at(123) + Message(" 的账号")
        event = group_event(Message("/deepseek ") + args)
        bot = member_bot(members={123: {"nickname": "甲"}})
        text = await message_parser.collect_chat_text(bot, event, own_text=args)
        self.assertIn("QQ：123", text)
        self.assertIn("看看 ", text)
        self.assertNotIn("/deepseek", text)

    async def test_command_restores_non_bot_at_removed_before_command_parsing(self):
        original = MessageSegment.at(123) + Message(" /deepseek 这个人的账号是多少")
        event = group_event("/deepseek 这个人的账号是多少", original=original)
        text = await message_parser.collect_chat_text(member_bot(), event, own_text=Message("这个人的账号是多少"))
        self.assertIn("QQ：123", text)
        self.assertIn("这个人的账号是多少", text)
        self.assertNotIn("/deepseek", text)

    async def test_recovery_does_not_duplicate_mentions_already_in_command_args(self):
        args = MessageSegment.at(123) + Message(" 是谁")
        event = group_event(Message("/voice ") + args)
        bot = member_bot()
        text = await message_parser.collect_chat_text(bot, event, own_text=args)
        self.assertEqual(text.count("QQ：123"), 1)
        bot.get_group_member_info.assert_awaited_once()

    async def test_only_bot_at_remains_empty(self):
        event = group_event("", original=MessageSegment.at(BOT_ID))
        bot = member_bot()
        self.assertEqual(await message_parser.collect_chat_text(bot, event), "")
        bot.get_group_member_info.assert_not_awaited()

    async def test_legacy_plain_string_argument_remains_compatible(self):
        text = await message_parser.collect_chat_text(member_bot(), group_event("/deepseek 原文"), own_text="自写正文")
        self.assertEqual(text, "自写正文")

    async def test_reply_author_and_target_accounts_are_kept_with_shared_cache(self):
        event = group_event(MessageSegment.at(123) + Message(" 请解释引用"))
        event.reply = SimpleNamespace(
            sender=SimpleNamespace(user_id=456, card="引用作者", nickname=""),
            message=Message("请 ") + MessageSegment.at(123) + Message(" 回答"),
        )
        bot = member_bot(members={123: {"card": "目标"}})
        text = await message_parser.collect_chat_text(bot, event)
        self.assertIn("引用作者", text)
        self.assertIn("QQ：456", text)
        self.assertEqual(text.count("QQ：123"), 2)
        self.assertIn("请 ", text)
        self.assertIn(" 回答", text)
        bot.get_group_member_info.assert_awaited_once()

    async def test_nested_forward_parses_cq_message_carrier_and_keeps_sender_account(self):
        event = group_event(MessageSegment.forward("outer"))
        bot = member_bot(members={123: {"card": "目标"}})
        bot.get_forward_msg.return_value = {"messages": [{
            "sender": {"user_id": 456, "card": "外层作者"},
            "message": [{"type": "forward", "data": {"content": [{
                "sender": {"user_id": 789, "nickname": "内层作者"},
                "message": "请 [CQ:at,qq=123] 回答",
            }]}}],
        }]}
        text = await message_parser.collect_chat_text(bot, event)
        self.assertIn("QQ：456", text)
        self.assertIn("QQ：789", text)
        self.assertIn("QQ：123", text)
        self.assertIn("聊天记录", text)
        self.assertNotIn("[CQ:at", text)
        # 原转发所在的群未知，不能拿当前群名片冒充原群里的成员身份。
        bot.get_group_member_info.assert_not_awaited()

    async def test_explicit_text_cq_in_forward_is_not_resolved(self):
        event = group_event(MessageSegment.forward("outer"))
        bot = member_bot()
        bot.get_forward_msg.return_value = {"messages": [{
            "sender": {"user_id": 456, "nickname": "作者"},
            "message": [{"type": "text", "data": {"text": "例子 [CQ:at,qq=123]"}}],
        }]}
        text = await message_parser.collect_chat_text(bot, event)
        self.assertIn("[CQ:at,qq=123]", text)
        bot.get_group_member_info.assert_not_awaited()

    async def test_body_reply_and_forward_share_one_failed_lookup(self):
        event = group_event(MessageSegment.at(123) + MessageSegment.forward("outer"))
        event.reply = SimpleNamespace(
            sender=SimpleNamespace(user_id=456, card="引用作者", nickname=""),
            message=Message(MessageSegment.at(123)),
        )
        bot = member_bot(error=RuntimeError("synthetic failure"))
        bot.get_forward_msg.return_value = {"messages": [{
            "sender": {"user_id": 789, "nickname": "转发作者"},
            "message": "[CQ:at,qq=123]",
        }]}
        text = await message_parser.collect_chat_text(bot, event)
        self.assertEqual(text.count("QQ：123"), 3)
        bot.get_group_member_info.assert_awaited_once()


class PassiveMentionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        for patcher in (
            patch.object(group_context, "_group_buffer", {}),
            patch.object(summary_context, "_buffer", {}),
            patch.object(config, "_history", {}),
            patch.object(handlers, "_session_locks", {}),
            patch.object(config, "save_history"),
            patch.object(handlers.health, "record"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    async def test_group_listener_keeps_at_and_sender_accounts_without_lookup_or_vision(self):
        original = Message("请 ") + MessageSegment.at(123) + Message(" 回答") + MessageSegment.image("https://example.invalid/image.jpg")
        processed = Message("请  回答") + MessageSegment.image("https://example.invalid/image.jpg")
        event = group_event(processed, original=original)
        bot = member_bot()
        with patch.object(message_parser.vision, "describe_image", new_callable=AsyncMock) as vision:
            await group_context.handle_group_record(bot, event)
        context = await group_context.build_group_context(group_event("后来问题", message_id=2))
        self.assertIn("QQ：101", context)
        self.assertIn("QQ：123", context)
        self.assertIn("图片", context)
        bot.get_group_member_info.assert_not_awaited()
        vision.assert_not_awaited()

    async def test_summary_listener_and_summary_input_keep_sender_and_at_accounts(self):
        await summary_handlers.handle_record(group_event(MessageSegment.at(123) + Message(" 先回答")))
        await summary_handlers.handle_record(group_event("之后聊了电影", user=202, message_id=2, card="同名"))
        with patch.object(summary_handlers, "_call_llm", new_callable=AsyncMock, return_value="合成总结") as call:
            self.assertEqual(await summary_handlers._get_summary(GROUP_ID), "合成总结")
        text = call.await_args.args[0]
        self.assertIn("QQ：101", text)
        self.assertIn("QQ：202", text)
        self.assertIn("QQ：123", text)

    async def test_mentions_before_slash_command_do_not_bypass_passive_command_filter(self):
        event = group_event(MessageSegment.at(123) + Message(" /deepseek 你好"))
        await group_context.handle_group_record(member_bot(), event)
        await summary_handlers.handle_record(event)
        self.assertNotIn(GROUP_ID, group_context._group_buffer)
        self.assertNotIn(GROUP_ID, summary_context._buffer)

    async def test_model_prompt_receives_the_resolved_account_in_user_message(self):
        event = group_event(MessageSegment.at(123) + Message(" 的账号是多少"))
        bot = member_bot(members={123: {"card": "同名成员"}})
        text = await message_parser.collect_chat_text(bot, event)
        with patch.object(handlers.llm, "call_model", new_callable=AsyncMock, return_value="合成回复") as call:
            await handlers._generate_reply(event, {}, text, with_group_context=False, use_persona=False)
        messages = call.await_args.args[1]
        self.assertEqual(messages[-1]["role"], "user")
        self.assertIn("同名成员", messages[-1]["content"])
        self.assertIn("QQ：123", messages[-1]["content"])
        self.assertIn("QQ：123", config._history[event.get_session_id()][config.HISTORY_KEY][0]["content"])

    async def test_voice_handler_forwards_message_args_and_resolved_identity(self):
        args = MessageSegment.at(123) + Message(" 的账号是多少")
        event = group_event(Message("/voice ") + args)
        bot = member_bot(members={123: {"card": "目标"}})
        matcher = Mock(send=AsyncMock(), finish=AsyncMock(side_effect=FinishedException))
        with patch.object(handlers, "_get_default_model", return_value={"command": "demo"}), \
                patch.object(handlers, "_send_thinking", new_callable=AsyncMock), \
                patch.object(handlers, "_generate_reply", return_value=handlers.ChatResult(reply="合成回复")) as generate, \
                patch.object(handlers, "_react_to_group_message", new_callable=AsyncMock), \
                patch.object(handlers.tts, "text_to_speech", new_callable=AsyncMock, side_effect=RuntimeError("synthetic tts unavailable")):
            with self.assertRaises(FinishedException):
                await handlers.handle_voice(bot, event, matcher, args)
        text = generate.await_args.args[2]
        self.assertIn("目标", text)
        self.assertIn("QQ：123", text)
        self.assertNotIn("/voice", text)


class CommandMentionWiringTests(unittest.TestCase):
    def test_dynamic_model_handler_passes_message_args_before_plain_text_extraction(self):
        # 隔离副本没有真实 models.json 时循环可能不注册 handler；查看真实函数 AST，
        # 仍能验证每个模型命令把结构化的 at 段交给独立输入解析器。
        tree = ast.parse(Path(handlers.__file__).read_text(encoding="utf-8-sig"))
        function = next(node for node in ast.walk(tree) if isinstance(node, ast.AsyncFunctionDef) and node.name == "_handler")
        calls = [node for node in ast.walk(function) if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "collect_model_command_input"]
        self.assertEqual(len(calls), 1)
        value = calls[0].args[1]
        self.assertIsInstance(value, ast.Name)
        self.assertEqual(value.id, "args")



class OutboundMentionTests(unittest.TestCase):
    """AI reply labels must become real OneBot at segments on the send path."""

    def test_halfwidth_labeled_mention_becomes_at_segment(self):
        # Example: model wrote @Tester (QQ: 10003) as plain text.
        message = qq_mentions.message_from_mention_text("@Tester (QQ: 10003) hey~Tester!")
        self.assertEqual(message[0].type, "at")
        self.assertEqual(str(message[0].data["qq"]), "10003")
        self.assertEqual(message[1].type, "text")
        self.assertEqual(message[1].data["text"], " hey~Tester!")

    def test_fullwidth_labeled_mention_becomes_at_segment(self):
        message = qq_mentions.message_from_mention_text("@小明（QQ：12345） 你好")
        self.assertEqual(message[0].type, "at")
        self.assertEqual(str(message[0].data["qq"]), "12345")
        self.assertIn("你好", message[1].data["text"])

    def test_qq_only_and_at_all_labels(self):
        only = qq_mentions.message_from_mention_text("@QQ：456789 看这")
        self.assertEqual(only[0].type, "at")
        self.assertEqual(str(only[0].data["qq"]), "456789")
        everyone = qq_mentions.message_from_mention_text("@全体成员 注意")
        self.assertEqual(everyone[0].type, "at")
        self.assertEqual(str(everyone[0].data["qq"]), "all")

    def test_bare_nickname_resolves_only_with_unique_map(self):
        plain = qq_mentions.message_from_mention_text("@Tester 你好")
        self.assertEqual(plain[0].type, "text")
        resolved = qq_mentions.message_from_mention_text("@Tester 你好", name_to_qq={"Tester": "10003"})
        self.assertEqual(resolved[0].type, "at")
        self.assertEqual(str(resolved[0].data["qq"]), "10003")

    def test_inline_at_without_boundary_is_not_promoted(self):
        # Persona prose like "千花@他之后" must stay plain text.
        text = "说清楚——千花@他之后，他不一定回应"
        message = qq_mentions.message_from_mention_text(text, name_to_qq={"他": "1"})
        self.assertEqual(len(message), 1)
        self.assertEqual(message[0].type, "text")
        self.assertEqual(message[0].data["text"], text)

    def test_bare_at_after_chinese_punctuation(self):
        message = qq_mentions.message_from_mention_text(
            "好，@小明 来一下", name_to_qq={"小明": "12345678"}
        )
        self.assertEqual(message[0].type, "text")
        self.assertIn("好，", message[0].data["text"])
        self.assertEqual(message[1].type, "at")
        self.assertEqual(str(message[1].data["qq"]), "12345678")
        wide = qq_mentions.message_from_mention_text(
            "好，＠小明", name_to_qq={"小明": "12345678"}
        )
        self.assertEqual(wide[1].type, "at")
        self.assertEqual(str(wide[1].data["qq"]), "12345678")

    def test_speaker_prefix_is_only_at_line_start(self):
        unique, ambiguous = qq_mentions.partition_name_accounts(
            "小明（QQ：12345678）：周六晚上开黑",
            "他说小明（QQ：99999999）来了",
        )
        self.assertEqual(unique.get("小明"), "12345678")
        self.assertEqual(ambiguous, {})

    def test_two_speaker_prefixes_with_the_same_name_stay_ambiguous(self):
        unique, ambiguous = qq_mentions.partition_name_accounts(
            "小明（QQ：12345678）：第一句",
            "小明（QQ：87654321）：第二句",
        )
        self.assertNotIn("小明", unique)
        self.assertEqual(ambiguous["小明"], ("12345678", "87654321"))

    def test_literal_cq_stays_text_segment(self):
        literal = "example [CQ:at,qq=123]"
        message = qq_mentions.message_from_mention_text(literal)
        self.assertEqual(message[0].type, "text")
        self.assertEqual(message[0].data["text"], literal)

    def test_speech_text_strips_labeled_mentions_to_names(self):
        self.assertEqual(
            qq_mentions.speech_text_from_mention_text("@Tester (QQ: 10003) hey"),
            "Tester hey",
        )

    def test_at_segment_name_is_kept_without_guessing(self):
        text = qq_mentions.text_with_mentions(
            [{"type": "at", "data": {"qq": "12345", "name": "小明"}}]
        )
        self.assertIn("小明（QQ：12345）", text)

    def test_collect_name_accounts_drops_ambiguous_names(self):
        mapping = qq_mentions.collect_name_accounts(
            "@Tester（QQ：111）",
            "@Tester（QQ：222）",
            base={"Bob": "333"},
        )
        self.assertNotIn("Tester", mapping)
        self.assertEqual(mapping.get("Bob"), "333")

    def test_handlers_reply_as_message_uses_group_name_map(self):
        event = group_event("ping")
        group_context._group_buffer[GROUP_ID] = group_context.deque(
            [{"user_id": 10003, "message_id": 1, "timestamp": 1e12, "name": "Tester", "text": "hi", "image": ""}],
            maxlen=20,
        )
        self.addCleanup(group_context._group_buffer.pop, GROUP_ID, None)
        with patch.object(group_context.group_roster, "diary_name_accounts", return_value=({}, {})):
            message = handlers._reply_as_message(event, "@Tester 嗨～")
        self.assertEqual(message[0].type, "at")
        self.assertEqual(str(message[0].data["qq"]), "10003")

    def test_history_speaker_prefix_resolves_bare_at_without_buffer(self):
        event = group_event("ping")
        group_context._group_buffer.pop(GROUP_ID, None)
        group_context._speakers.pop(GROUP_ID, None)
        session = config.group_shared_session_id(GROUP_ID)
        previous = config._history.get(session)
        config._history[session] = {
            config.HISTORY_KEY: [
                {
                    "role": "user",
                    "user_id": "12345678",
                    "content": "小明（QQ：12345678）：周六晚上开黑",
                }
            ]
        }
        try:
            with patch.object(group_context.group_roster, "diary_name_accounts", return_value=({}, {})):
                message = handlers._reply_as_message(event, "@小明 来")
        finally:
            if previous is None:
                config._history.pop(session, None)
            else:
                config._history[session] = previous
        self.assertEqual(message[0].type, "at")
        self.assertEqual(str(message[0].data["qq"]), "12345678")



if __name__ == "__main__":
    unittest.main()
