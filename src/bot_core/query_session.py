"""查询命令的会话范围、冷却提示和上次查询。每个插件自行持有状态。"""

import math
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from nonebot.adapters.onebot.v11 import Message, MessageEvent
from nonebot.exception import FinishedException
from nonebot.log import logger
from nonebot.matcher import Matcher

from .json_store import atomic_write_json, load_json


def session_key(event: MessageEvent) -> str:
    """群内共用查询记录，私聊按用户分别记。同号的群和用户不会混用。"""
    group_id = getattr(event, "group_id", None)
    if group_id is not None:
        return f"group:{group_id}"
    return f"user:{event.user_id}"


async def check_cooldown(
    matcher: Matcher, key: str, last_used: dict[str, float], seconds: float, label: str,
) -> float:
    """冷却中则结束本次命令，否则返回开始时间。由各命令决定何时记为已使用。"""
    now = time.time()
    previous = last_used.get(key)
    if previous is None:
        return now
    if previous > now:  # 系统时钟回拨，不能让旧的时间一直占用冷却。
        last_used.pop(key, None)
        return now
    wait = seconds - (now - previous)
    if wait > 0:
        from .interaction_text import cute_reply
        await matcher.finish(cute_reply(f"{label}冷却中，大约 {math.ceil(wait)} 秒后再试。", "waiting"))
    return now


@dataclass(frozen=True, slots=True)
class CardQuery:
    """一次卡片查询，记住属于谁、开始时间和本插件的冷却表。"""

    matcher: Matcher
    key: str
    last_used: dict[str, float]
    started: float

    @classmethod
    async def start(cls, matcher: Matcher, key: str, last_used: dict[str, float], seconds: float, label: str):
        started = await check_cooldown(matcher, key, last_used, seconds, label)
        return cls(matcher, key, last_used, started)

    async def finish(self, text: str, prefix: str, *, remember: Callable[[], None] | None = None) -> None:
        """沿用插件原本的卡片标题判断成功。失败提示不消耗冷却，也不记下查询条件。"""
        from .interaction_text import cute_reply

        if not text.startswith(prefix):
            await self.matcher.finish(cute_reply(text, "error"))
            return
        await self.send_success(cute_reply(text, "info"), remember=remember)

    async def send_success(self, message: str | Message, *, remember: Callable[[], None] | None = None) -> None:
        """NoneBot 正常发完会抛 FinishedException，真正的发送错误则原样交给外层。"""
        try:
            await self.matcher.finish(message)
        except FinishedException:
            self._commit(remember)
            raise
        self._commit(remember)

    def _commit(self, remember: Callable[[], None] | None) -> None:
        # 两次查询可能乱序返回。迟到的旧回复可以显示，但不覆盖用户较新的选择。
        if self.last_used.get(self.key, self.started) > self.started:
            return
        self.last_used[self.key] = self.started
        if remember is not None:
            try:
                remember()
            except OSError as exc:
                # 查询本身已成功，无法保存上次条件不影响这次结果。
                logger.warning(f"[query] 暂时无法保存查询条件：{type(exc).__name__}")


def clip_location(raw: str, max_chars: int) -> str:
    """合并空白并限制长度。网址和路径都包含斜杠，不能当作地名查询。"""
    text = " ".join((raw or "").split())
    if "/" in text or "\\" in text:
        return ""
    return text[:max_chars]


class LastQuery:
    """天气和油价各持一个实例，沿用各自文件和旧版 last 字典格式。"""

    def __init__(self, path: Path, max_chars: int):
        self.path = path
        self.max_chars = max_chars
        self._last: dict[str, object] | None = None
        self._metadata: dict[str, object] = {"v": 1}

    def _load(self) -> dict[str, object] | None:
        if self._last is not None:
            return self._last
        try:
            raw = load_json(self.path)
            if not isinstance(raw, dict) or not isinstance(raw.get("last"), dict):
                raise ValueError("缺少 last 字典")
        except FileNotFoundError:
            self._last = {}
        except (OSError, ValueError, RecursionError) as exc:
            # 读取失败和文件不存在要分开。下次重读，避免用一条新查询覆盖原文件。
            logger.warning(f"[query] 无法读取 {self.path.name}，暂不保存查询记录 ({type(exc).__name__})")
            return None
        else:
            self._last = raw.pop("last")
            self._metadata.update(raw)
        return self._last

    def get(self, key: str) -> str:
        last = self._load()
        value = last.get(key) if last else None
        return value.strip() if isinstance(value, str) else ""

    def set(self, key: str, value: str) -> None:
        value = (value or "").strip()
        if not key or not value:
            return
        last = self._load()
        if last is None:
            return
        updated = last.copy()
        # 先移出再放回字典末尾，按最近成功使用的顺序保留 400 个会话。
        updated.pop(key, None)
        updated[key] = value[:self.max_chars]
        if len(updated) > 400:
            updated = dict(list(updated.items())[-400:])
        atomic_write_json(self.path, {**self._metadata, "last": updated})
        self._last = updated
