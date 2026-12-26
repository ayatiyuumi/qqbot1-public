"""同一用户连发消息的排队、等待和合并。只在 NoneBot 的事件循环内使用。"""

import asyncio
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Iterator

from nonebot.adapters.onebot.v11 import Bot, MessageEvent
from nonebot.matcher import Matcher

from . import config, group_context, imagine_intent, message_parser


@dataclass(eq=False)
class BurstItem:
    event: MessageEvent
    task: asyncio.Task | None = field(default_factory=asyncio.current_task, repr=False)
    text: str = ""
    own_text: str = ""
    images: list[tuple[bytes, str]] = field(default_factory=list)
    parsed: asyncio.Event = field(default_factory=asyncio.Event)
    done: asyncio.Event = field(default_factory=asyncio.Event)
    consumed: bool = False
    edit_reference: list = field(default_factory=list, repr=False)

    async def collect(self, bot: Bot, matcher: Matcher, *, is_group: bool) -> None:
        """先记录发送者原话，随后才等待附件。合并窗口据此判断是否还在等图。"""
        event = self.event
        own_text = (event.get_plaintext() or "").strip()
        self.own_text = own_text
        has_source = message_parser.event_has_source_image(event)
        if not has_source and imagine_intent.is_image_edit_ask(own_text):
            self.edit_reference = message_parser.recent_edit_segments(event)
            has_source = bool(self.edit_reference)
        prompt, edited = imagine_intent.resolve_image_request(
            own_text, has_source_image=has_source
        )
        if prompt and edited and not imagine_intent.needs_chat_reply(own_text):
            # 明确要按图改/生成且不必先回一句时，先不下意识图，避免走偏到表情包。
            self.text = own_text
        else:
            # 默认聊天把原图直接交给当前模型。
            collected = await message_parser.collect_chat(
                bot, event, matcher=matcher, attach_images=True
            )
            self.text = collected.text or own_text
            self.images = list(collected.images)

    @property
    def ready(self) -> bool:
        return self.parsed.is_set()


class Burst:
    """列表顺序就是到达顺序。入队、退出和取走一批都不跨 await，避免在等待时占锁。"""

    def __init__(self) -> None:
        self.items: list[BurstItem] = []

    @contextmanager
    def join(self, event: MessageEvent) -> Iterator[BurstItem]:
        item = BurstItem(event)
        self.items.append(item)
        try:
            yield item
        finally:
            # 解析失败或等待中被取消，既要唤醒等图片的人，也要让下一条可以接手。
            # 已经取走的消息则由发送者统一通知完成。
            if not item.consumed:
                self.items.remove(item)
                item.parsed.set()
                item.done.set()

    async def take(self, item: BurstItem) -> "ChatBatch | None":
        item.parsed.set()
        while not item.consumed and self.items[0] is not item:
            await self.items[0].done.wait()
        if item.consumed:
            await item.done.wait()
            return None

        await self._coalesce_wait(float(getattr(config, "CHAT_COALESCE_SECONDS", 0.6) or 0))
        ready: list[BurstItem] = []
        for other in self.items:
            # 同一轮里排在我们之后恢复的任务，可能已收到取消请求但还没执行 join 的清理。
            cancelling = other.task is not None and other.task.cancelling()
            if not other.ready or (other is not item and cancelling):
                continue
            other.consumed = True
            ready.append(other)
        self.items = [other for other in self.items if not other.consumed]
        return ChatBatch(ready)

    async def _coalesce_wait(self, delay: float) -> None:
        """普通文字尽快开答；分开发的图片和问题多等配对，已到达的图片等解析完成。"""
        if delay <= 0:
            return
        quiet = min(0.25, delay)
        started = time.monotonic()
        await asyncio.sleep(quiet)
        while True:
            pending = self.items
            busy = any(not other.ready for other in pending)
            has_image = any(
                other.images or message_parser.event_has_source_image(other.event) for other in pending
            )
            has_text = any(other.own_text.strip() for other in pending)
            asks_image = any(group_context.asks_about_image(other.own_text) for other in pending)
            if busy and has_image and has_text:
                # 图片已经到达，不能因下载比文字慢就把问题先发给模型。
                # 下载本身沿用 vision 的超时；解析结束后继续合并。
                await asyncio.gather(*(other.parsed.wait() for other in pending if not other.ready))
                continue
            needs_pair = (has_image and not has_text) or (asks_image and not has_image)
            if not busy and not needs_pair:
                return
            window = delay
            if needs_pair:
                window = max(delay, float(getattr(config, "CHAT_IMAGE_COALESCE_SECONDS", 2.0)))
            remain = window - (time.monotonic() - started)
            if remain <= 0:
                return
            await asyncio.sleep(min(0.05, remain))


@dataclass
class ChatBatch:
    items: list[BurstItem]

    @property
    def reply_to(self) -> MessageEvent:
        return self.items[-1].event

    @property
    def message_ids(self) -> list[str]:
        return [
            str(item.event.message_id) for item in self.items
            if getattr(item.event, "message_id", None) is not None
        ]

    @property
    def own_text(self) -> str:
        """只用发送者自己的文字判断意图，避免引用内容替用户提出要求。"""
        return "\n".join(item.own_text.strip() for item in self.items if item.own_text.strip())

    def _unique_images(self) -> list[tuple[bytes, str]]:
        seen: set[bytes] = set()
        images = []
        for item in self.items:
            for image in item.images:
                if image[0] not in seen:
                    seen.add(image[0])
                    images.append(image)
        return images

    async def chat_input(self, bot: Bot) -> tuple[str, list[tuple[bytes, str]]] | None:
        """按到达顺序拼接。明确要求改图时补取原图，仍取不到则交由入口提示。"""
        combined = "\n".join(item.text.strip() for item in self.items if item.text.strip())
        ask = self.own_text or combined
        images = self._unique_images()
        direct = any(message_parser.event_has_source_image(item.event) for item in self.items)
        reference = next((item.edit_reference for item in reversed(self.items) if item.edit_reference), [])
        has_source = bool(images or direct or reference)
        prompt, edited = imagine_intent.resolve_image_request(ask, has_source_image=has_source)
        if not (prompt and edited):
            return combined, images
        if not images:
            for item in self.items:
                images.extend(await message_parser.collect_source_images(bot, item.event))
            # 正文或引用有图却下载失败时，不能改成另一张旧图。
            if not images and not direct:
                if reference:
                    images.extend(await message_parser.prepare_edit_segments(bot, reference))
                else:
                    images.extend(await message_parser.collect_source_images(
                        bot, self.reply_to, include_lookback=True,
                    ))
        if not images:
            return None
        text = combined if imagine_intent.needs_chat_reply(ask) and combined else ask
        return text, images

    def finish(self) -> None:
        for item in self.items:
            item.done.set()
