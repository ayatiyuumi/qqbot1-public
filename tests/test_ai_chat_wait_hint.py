"""识图 / 引用占位回复默认关闭，避免不符合纸鸢口吻。"""

from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, Message, MessageSegment

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.ai_chat import config, message_parser  # noqa: E402


class ReadWaitHintTests(unittest.IsolatedAsyncioTestCase):
    async def test_collect_chat_does_not_send_wait_hint_by_default(self) -> None:
        event = SimpleNamespace(
            get_message=lambda: Message(MessageSegment.image("file:///a.png") + "这是番吗"),
            message=Message(MessageSegment.image("file:///a.png") + "这是番吗"),
            reply=None,
            group_id=123,
            user_id=1,
            self_id=2,
            message_id=9,
        )
        # GroupMessageEvent 判断用 isinstance；这里用真实类型会更稳，但 SimpleNamespace
        # 走 _needs_read_chat_log 已够：有 image 段就会触发旧逻辑。
        matcher = Mock(send=AsyncMock())
        bot = AsyncMock()
        with (
            patch.object(message_parser, "_extract_reply_text", AsyncMock(return_value="")),
            patch.object(message_parser, "_extract_forward_text", AsyncMock(return_value="")),
            patch.object(
                message_parser,
                "_extract_image_text",
                AsyncMock(return_value="抖音话题页截图"),
            ),
            patch.object(message_parser, "_lookback_recent_image", AsyncMock(return_value="")),
            patch.object(message_parser.group_context, "update_image_description"),
            patch.object(
                message_parser,
                "MentionResolver",
                return_value=Mock(
                    prefetch=Mock(),
                    render=AsyncMock(return_value="这是番吗"),
                    format_mention=AsyncMock(return_value=""),
                ),
            ),
        ):
            self.assertFalse(config.SEND_READ_WAIT_HINT)
            collected = await message_parser.collect_chat(bot, event, matcher=matcher)
        matcher.send.assert_not_awaited()
        self.assertIn("这是番吗", collected.text)

    async def test_wait_hint_can_be_reenabled(self) -> None:
        event = SimpleNamespace(
            get_message=lambda: Message(MessageSegment.image("file:///a.png")),
            message=Message(MessageSegment.image("file:///a.png")),
            reply=None,
            group_id=123,
            user_id=1,
            self_id=2,
            message_id=9,
        )
        matcher = Mock(send=AsyncMock())
        bot = AsyncMock()
        with (
            patch.object(config, "SEND_READ_WAIT_HINT", True),
            patch.object(message_parser, "_wait_reply", return_value="图片收到啦"),
            patch.object(message_parser, "_extract_reply_text", AsyncMock(return_value="")),
            patch.object(message_parser, "_extract_forward_text", AsyncMock(return_value="")),
            patch.object(message_parser, "_extract_image_text", AsyncMock(return_value="图")),
            patch.object(message_parser, "_lookback_recent_image", AsyncMock(return_value="")),
            patch.object(message_parser.group_context, "update_image_description"),
            patch.object(
                message_parser,
                "MentionResolver",
                return_value=Mock(
                    prefetch=Mock(),
                    render=AsyncMock(return_value=""),
                    format_mention=AsyncMock(return_value=""),
                ),
            ),
            patch(
                "src.plugins.ai_chat.message_parser.isinstance",
                side_effect=lambda obj, typ: False
                if typ is message_parser.GroupMessageEvent
                else isinstance(obj, typ),
            ),
        ):
            await message_parser.collect_chat(bot, event, matcher=matcher)
        matcher.send.assert_awaited_once()
