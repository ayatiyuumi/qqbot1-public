"""按机器人和群管理限时答题。收答案不等网络，计时器和手动揭晓共用一次结算。"""

from __future__ import annotations

import asyncio
import time
from collections import Counter
from contextvars import Context
from dataclasses import dataclass, field
from weakref import WeakValueDictionary

from nonebot import logger
from nonebot.adapters.onebot.v11 import Bot, Message, MessageSegment
from nonebot.adapters.onebot.v11.exception import ActionFailed

from src.bot_core.interaction_text import literal_message
from src.group_settings_access import should_skip_push

from . import cards
from .questions import LETTERS, Question
from .store import Scope, nickname, unique_names

PLUGIN = "quote_quiz"


@dataclass
class Game:
    host: int
    questions: list[Question]
    authors: set[int]
    demo: bool = False
    text_only: bool = False
    source_ids: set[int] = field(default_factory=set)
    index: int = 0
    votes: dict[int, int] = field(default_factory=dict)
    names: dict[int, str] = field(default_factory=dict)
    points: Counter = field(default_factory=Counter)
    attempts: Counter = field(default_factory=Counter)
    deadline: float = 0.0
    message_id: int | str | None = None
    timer: asyncio.Task | None = None

    @property
    def current(self) -> Question:
        return self.questions[self.index]

    def vote(self, uid: int, name: str, letter: str) -> str:
        """同一事件循环里，这段没有 await，检查重复和记下答案之间不会插入另一票。"""
        if time.monotonic() >= self.deadline:
            return "这一题没有在收答案。"
        if self.current.mode == "记忆挑战" and uid not in self.authors:
            return "记忆挑战只看本局题材。你没有提供过题材，可以参加其他模式。"
        if uid in self.votes:
            return "你已经答过这一题了，以第一次为准。"
        if len(letter) != 1 or letter not in LETTERS[:len(self.current.options)]:
            return "这一题请选 " + " / ".join(LETTERS[:len(self.current.options)]) + "。"
        self.names[uid] = nickname(name)
        self.votes[uid] = LETTERS.index(letter)
        return "已记下你的答案。"

    def score(self) -> str:
        if not self.attempts:
            return "本局还没有已结算的答题记录。"
        ranked = sorted(self.attempts, key=lambda uid: (-self.points[uid], self.attempts[uid]))
        names = unique_names(self.names)
        rows = ["【本局排行 · 答对 / 作答】"]
        for uid in ranked[:10]:
            rows.append(f"{names[uid]}　{self.points[uid]} / {self.attempts[uid]}")
        if len(ranked) > 10:
            rows.append(f"共 {len(ranked)} 人，显示前 10 名。")
        return "\n".join(rows)

    def settle(self) -> str:
        self.deadline = 0
        winners = []
        for uid, choice in self.votes.items():
            self.attempts[uid] += 1
            if choice == self.current.correct_for(uid):
                self.points[uid] += 1
                winners.append(uid)
        names = unique_names(self.names)
        if not self.votes:
            result = "这一题无人作答，本局到此结束。"
        elif winners:
            who = "、".join(names[uid] for uid in winners[:5])
            result = f"{len(winners)}/{len(self.votes)} 人答对，{who}{' 等' if len(winners) > 5 else ''} 各得 1 分。"
        else:
            result = f"{len(self.votes)} 人作答，这题没人猜中。"
        label = "试玩 · 虚构" if self.demo else self.current.mode
        return f"【{label} · 第 {self.index + 1} 题揭晓】\n{self.current.reveal()}\n{result}"


active: dict[Scope, Game] = {}
_locks: WeakValueDictionary[Scope, asyncio.Lock] = WeakValueDictionary()


def lock_for(scope: Scope) -> asyncio.Lock:
    # 同群的开局、退出和结算排队，不同群可以同时出题。
    return _locks.setdefault(scope, asyncio.Lock())


def cancel(scope: Scope) -> None:
    game = active.pop(scope, None)
    if game:
        game.deadline = 0
        if game.timer and game.timer is not asyncio.current_task():
            game.timer.cancel()


async def _send(bot: Bot, scope: Scope, message: Message):
    async with asyncio.timeout(12):
        return await bot.send_group_msg(group_id=scope[1], message=message)


def _can_send(scope: Scope, game: Game) -> bool:
    """在每条游戏消息发送前确认这一局仍有效，群开关仍允许发言。"""
    if active.get(scope) is not game:
        return False
    if should_skip_push(scope[1], PLUGIN):
        cancel(scope)
        return False
    return True


async def _post(bot: Bot, scope: Scope, game: Game) -> None:
    """发图后再计时。没有字体或发图被 QQ 拒绝时，同一题降级为文字。"""
    args = game.current, game.index + 1, len(game.questions), game.demo
    card = None
    if not game.text_only:
        try:
            card = await asyncio.to_thread(cards.render_card, *args)
        except Exception as exc:
            logger.warning(f"[quote_quiz] 绘制失败，改发文字 {type(exc).__name__}")
    if card:
        if not _can_send(scope, game):
            return
        try:
            # 定时发送不经过命令上下文，显式包成 OneBot 的消息段数组。
            receipt = await _send(bot, scope, Message(MessageSegment.image(card)))
        except ActionFailed:
            card = None
    if not card:
        if not _can_send(scope, game):
            return
        receipt = await _send(bot, scope, literal_message(cards.question_text(*args)))
    if active.get(scope) is not game:
        return
    game.message_id = receipt.get("message_id") if isinstance(receipt, dict) else None
    game.deadline = time.monotonic() + cards.SECONDS
    # 计时任务只保留这一局，不继承启动命令携带的聊天事件和调试上下文。
    game.timer = asyncio.create_task(_expire(bot, scope, game, game.index), context=Context())


async def start(bot: Bot, scope: Scope, game: Game) -> None:
    """调用者持有本群锁，确保同一时间只有一局。"""
    active[scope] = game
    try:
        await _post(bot, scope, game)
    except BaseException:
        cancel(scope)
        raise


async def advance(bot: Bot, scope: Scope, game: Game, *, end: bool = False) -> None:
    """调用者持有本群锁。旧计时器不能替新一题结算，发送失败也不留下死局。"""
    if active.get(scope) is not game or not game.deadline:
        return
    if game.timer and game.timer is not asyncio.current_task():
        game.timer.cancel()
    try:
        if not _can_send(scope, game):
            return
        result = game.settle()
        last = end or not game.votes or game.index + 1 == len(game.questions)
        if last and game.attempts:
            result += "\n\n" + game.score()
        await _send(bot, scope, literal_message(result))
        if active.get(scope) is not game:
            return
        if last:
            cancel(scope)
            return
        game.index += 1
        game.votes.clear()
        await _post(bot, scope, game)
    except BaseException:
        cancel(scope)
        raise


async def _expire(bot: Bot, scope: Scope, game: Game, index: int) -> None:
    try:
        await asyncio.sleep(max(0, game.deadline - time.monotonic()))
        async with lock_for(scope):
            if active.get(scope) is game and game.index == index:
                await advance(bot, scope, game)
    except Exception as exc:
        # 错误详情可能携带消息原文，日志中只给出异常类型。
        logger.warning(f"[quote_quiz] 本局结算失败 {type(exc).__name__}")


async def shutdown() -> None:
    timers = [game.timer for game in active.values() if game.timer]
    for scope in list(active):
        cancel(scope)
    await asyncio.gather(*timers, return_exceptions=True)
