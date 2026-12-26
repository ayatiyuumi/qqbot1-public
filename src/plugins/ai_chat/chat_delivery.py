"""把一次聊天回复按 QQ 的长度限制发送，统一处理引用和指定对象的提及。"""

import asyncio
from collections.abc import Callable

from nonebot.adapters.onebot.v11 import Message, MessageEvent, MessageSegment
from nonebot.matcher import Matcher

from src.bot_core.qq_mentions import mention_target
from src.command_catalog import split_help_text

from .reply_format import _mention_each_sentence, _starts_with_target_mention


class ChatDelivery:
    """群聊默认引用触发消息。合并连发时手工引用末条，私聊不引用。"""

    def __init__(self, matcher: Matcher, event: MessageEvent, reply_to: MessageEvent | None, *, group: bool):
        self.matcher = matcher
        own_id = getattr(event, "message_id", None)
        other_id = getattr(reply_to, "message_id", None)
        quote_other = group and other_id is not None and str(other_id) != str(own_id)
        self.other_id = other_id if quote_other else None
        self.auto_quote = group and self.other_id is None

    def _quoted(self, payload):
        if self.other_id is not None:
            return MessageSegment.reply(self.other_id) + payload
        return payload

    async def finish(self, payload) -> None:
        await self.matcher.finish(self._quoted(payload), reply_message=self.auto_quote)

    async def send(self, payload, *, quote: bool = True) -> None:
        await self.matcher.send(
            self._quoted(payload) if quote else payload,
            reply_message=quote and self.auto_quote,
        )

    async def send_text(
        self,
        beats: list[str],
        *,
        beat_gap: float,
        render: Callable[[str], Message],
        target: str | None,
        allow_mention: bool,
        can_repeat_mention: bool,
    ) -> None:
        """历史保留完整回复。只有第一段引用，后面各段沿用第一段的提及方式。"""
        repeat_mention = False
        for beat_index, beat in enumerate(beats):
            if beat_index:
                await asyncio.sleep(beat_gap)
            for part_index, part in enumerate(split_help_text(beat)):
                first = beat_index == 0 and part_index == 0
                outgoing = render(part)
                if target and not allow_mention:
                    outgoing = Message(s for s in outgoing if mention_target(s) != target)
                if first and can_repeat_mention:
                    repeat_mention = _starts_with_target_mention(outgoing, target)
                if target and repeat_mention:
                    outgoing = _mention_each_sentence(outgoing, target)
                await self.send(outgoing, quote=first)
