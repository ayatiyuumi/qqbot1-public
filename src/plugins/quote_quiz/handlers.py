"""注册 /猜群友、/答题 和对局中的单字母作答。授权、投稿和退出只操作发命令者本人。"""

from __future__ import annotations

import asyncio
import re
import time
import unicodedata
from datetime import datetime

from nonebot import get_driver, logger, on_command, on_message, on_notice
from nonebot.adapters.onebot.v11 import (
    Bot, GroupDecreaseNoticeEvent, GroupMessageEvent, GroupRecallNoticeEvent,
    Message, MessageEvent, NoticeEvent,
)
from nonebot.matcher import Matcher
from nonebot.params import CommandArg
from nonebot.typing import T_State

from src.bot_core.command_args import is_usage_request
from src.bot_core.interaction_text import literal_message
from src.command_access import help_plugin_visible

from . import game, history, store
from .questions import LETTERS, MODES, REQUIREMENTS, build_questions, demo_questions

quiz = on_command("猜群友", aliases={"猜语录", "谁说的", "这句话谁说的", "这句话到底是谁说的"}, priority=5, block=True)
answer = on_command("答题", aliases={"答"}, priority=5, block=True)
get_driver().on_shutdown(game.shutdown)

HELP = (
    "【这句话到底是谁说的】\n"
    "先试试 /猜群友 试玩，3 道虚构题，不读聊天记录。\n"
    "发 /猜群友 开混合局，或 /猜群友 猜人 5 指定模式和题数。\n"
    "模式有猜人、猜原话、黑历史、预言家、真假难辨、记忆挑战。\n"
    "记忆挑战只限提供了题材的群友，其他模式都可直接答。\n"
    "每题 20 秒，群里直接发 A/B/C/D 或 /答 A，首次作答有效。无人作答时收局。\n"
    "发 /猜群友 排行 看本局分数，发起人和群管理可用「揭晓」「结束」。\n\n"
    "答题不用交出聊天记录。以下操作只影响本人在本群的题材。\n"
    "① /猜群友 投稿 一句话，或引用自己的一句话发 /猜群友 投稿。\n"
    "② /猜群友 同意历史 允许用本人在本群已有及后续文字出题、统计。"
    "旧记录可能包含已撤回消息，介意请只用投稿。\n"
    "③ /猜群友 退出 撤销授权并移除本人投稿。\n"
    "发 /猜群友 题库 看状态，/猜群友 年度总结 查口头禅。"
)
POST_HELP = "引用本人在本群的纯文字发 /猜群友 投稿，或发 /猜群友 投稿 你的一句话。仅收 4～60 字，不要包含链接、号码或隐私。"
NO_BANK = "可让群友各发 /猜群友 投稿 一句话。想先体验就发 /猜群友 试玩，发 /猜群友 帮助 看授权范围。"
ALIASES = {
    "谁说的": "猜人", "猜谁": "猜人", "猜句子": "猜原话", "猜话": "猜原话",
    "年份": "黑历史", "猜年份": "黑历史", "预言": "预言家", "猜后续": "预言家",
    "真假": "真假难辨", "真假难辩": "真假难辨", "记忆": "记忆挑战", "记忆力挑战": "记忆挑战",
}
CONTROLS = {"结束", "停止", "揭晓", "下一题"}


def _name(event: GroupMessageEvent) -> str:
    return store.nickname(event.sender.card or event.sender.nickname or "群友")


def _scope(event) -> store.Scope:
    return event.self_id, event.group_id


def _letter(raw: str) -> str:
    text = unicodedata.normalize("NFKC", raw.strip()).upper()
    return text if len(text) == 1 and text in LETTERS else ""


def parse_start(raw: str) -> tuple[str, int, bool] | None:
    """只接受明确的玩法和题数，避免把误写的授权命令当成开局。"""
    args = raw.split()
    plain = bool(args and args[-1] == "文字")
    if plain:
        args.pop()
    if args and args[0] in {"开始", "开局"}:
        args.pop(0)
    count = 3
    if args and re.fullmatch(r"(?:[1-9]|10)题?", args[-1]):
        count = int(args.pop().removesuffix("题"))
    if len(args) > 1:
        return None
    mode = args[0].removesuffix("模式") if args else "混合"
    mode = ALIASES.get(mode, mode)
    if mode not in (*MODES, "混合", "试玩"):
        return None
    return mode, count, plain


def _submission(event: GroupMessageEvent, body: str) -> store.Line | None:
    # 引用消息的发送者、所在群和日期都取自 OneBot，不能让人凭手填昵称冒充别人。
    reply = event.reply
    if reply is not None:
        if (body or reply.message_type != "group" or str(getattr(reply, "group_id", "")) != str(event.group_id)
                or reply.sender.user_id != event.user_id or any(s.type != "text" for s in reply.message)):
            return None
        body, timestamp, mid = reply.message.extract_plain_text(), reply.time, reply.message_id
    else:
        timestamp, mid = event.time, event.message_id
    text = store.clean_text(body)
    if not text or not 915120000 <= timestamp <= time.time() + 300:
        return None
    return store.Line(event.user_id, text, timestamp, mid)


def _vote(event: GroupMessageEvent, letter: str) -> str:
    current = game.active.get(_scope(event))
    if not current:
        return "本群没有正在进行的题目。发 /猜群友 试玩 先玩一局。"
    if event.reply and str(event.reply.message_id) != str(current.message_id):
        return "这不是当前这道题，请直接发选项。"
    return current.vote(event.user_id, _name(event), letter)


def _answer_rule(event: GroupMessageEvent, state: T_State) -> bool:
    """只有对局中纯文字的 A～D 才接管。裸字母也必须遵守插件白名单。"""
    current = game.active.get(_scope(event))
    if (not current or current.deadline <= time.monotonic() or event.user_id == event.self_id
            or event.anonymous or any(s.type != "text" for s in event.message)):
        return False
    letter = _letter(event.get_plaintext())
    if not letter or event.reply and str(event.reply.message_id) != str(current.message_id):
        return False
    if not help_plugin_visible(game.PLUGIN, event.user_id):
        return False
    state["quiz_turn"] = (current, current.index, letter)
    return True


quick = on_message(rule=_answer_rule, priority=5, block=True)


@quick.handle()
async def handle_quick(event: GroupMessageEvent, state: T_State) -> None:
    current, index, letter = state["quiz_turn"]
    if game.active.get(_scope(event)) is current and index == current.index:
        # 大家同时抢答时不逐条刷屏，等揭晓一并报分。
        _vote(event, letter)


@answer.handle()
async def handle_answer(event: MessageEvent, matcher: Matcher, args: Message = CommandArg()) -> None:
    if not isinstance(event, GroupMessageEvent):
        await matcher.finish("请在群里答题。")
    if event.user_id == event.self_id or event.anonymous:
        return
    result = _vote(event, _letter(args.extract_plain_text()))
    await matcher.finish(literal_message(result))


def _participation(event: GroupMessageEvent, raw: str, scope: store.Scope, current: game.Game | None) -> str | None:
    """投稿和授权只按当前发言者处理。没有命中时才继续处理查询及游戏操作。"""
    uid = event.user_id
    if is_usage_request(raw) or raw in {"玩法", "规则", "授权"}:
        return HELP
    if raw == "同意历史":
        return store.contribute(scope, uid, _name(event))
    if raw in {"退出", "撤销授权"}:
        stopped = ""
        if current and uid in current.authors:
            game.cancel(scope)
            stopped = "本局已停止，不再揭晓。"
        try:
            removed = store.withdraw(scope, uid)
        except (OSError, ValueError) as exc:
            logger.warning(f"[quote_quiz] 退出未保存：{type(exc).__name__}")
            return (stopped + "退出未保存。本次运行已暂停使用你的题材，重启后可能恢复。"
                    "请联系维护者检查存储，恢复后重新发 /猜群友 退出。")
        if not removed:
            return stopped + "你在本群没有授权或投稿。发起人要收局可以发 /猜群友 结束。"
        return "已撤销本群授权并移除你的游戏投稿。原聊天记录不受影响。" + stopped
    if raw == "投稿" or raw.startswith("投稿 "):
        post = _submission(event, raw[2:].strip())
        if post is None:
            return POST_HELP
        return store.contribute(scope, uid, _name(event), post)
    return None


async def _annual(scope: store.Scope, raw: str) -> str:
    now = datetime.now(store.BEIJING).year
    parts = raw.split()
    if len(parts) == 1:
        year = now
    elif len(parts) == 2 and re.fullmatch(r"\d{4}", parts[1]) and 1999 <= int(parts[1]) <= now:
        year = int(parts[1])
    else:
        return f"发 /猜群友 年度总结 {now}，年份可省略。"
    return await asyncio.to_thread(history.annual_summary, scope, year)



async def _start(bot: Bot, scope: store.Scope, uid: int, raw: str, current: game.Game | None) -> str:
    """试玩只用固定的虚构材料。正式开局先检查题库，题材不足时不创建任务。"""
    request = parse_start(raw)
    if not request:
        return "试试 /猜群友 猜人 3，题数可选 1～10。发 /猜群友 帮助 看所有玩法。"
    if current:
        return f"本群正在答第 {current.index + 1}/{len(current.questions)} 题，直接发选项即可。"
    mode, count, plain = request
    if mode == "试玩":
        session = game.Game(uid, demo_questions()[:count], set(), demo=True, text_only=plain)
    else:
        bank = await asyncio.to_thread(history.load_bank, scope, by_year=mode == "黑历史")
        questions = await asyncio.to_thread(build_questions, bank, mode, count)
        if not questions:
            return f"{bank.warning}本群暂时凑不出「{mode}」题。{REQUIREMENTS[mode]}\n{NO_BANK}"
        session = game.Game(uid, questions, set(bank.names), text_only=plain,
                            source_ids={line.mid for line in bank.lines})
    await game.start(bot, scope, session)
    return ""


async def _command(bot: Bot, event: GroupMessageEvent, raw: str) -> str:
    """同一群的状态变更由外层锁串行执行，返回空字符串表示已由游戏发送。"""
    scope, uid = _scope(event), event.user_id
    current = game.active.get(scope)
    response = _participation(event, raw, scope, current)
    if response is not None:
        return response
    if raw in {"题库", "状态"}:
        player = store.read(scope).get(uid, {})
        bank = await asyncio.to_thread(history.load_bank, scope)
        status = "已同意" if player.get("history") else "未同意"
        return (f"本群可用题材 · {len(bank.names)} 人，{len(bank.lines)} 句\n"
                f"你已投稿 {len(player.get('posts', []))} 句，{status}使用历史。\n"
                f"{bank.warning}发 /猜群友 帮助 查看投稿和退出方式。")
    if raw.split(" ", 1)[0] in {"年度", "年度总结", "年终总结"}:
        return await _annual(scope, raw)
    if raw in {"排行", "排行榜", "积分"}:
        return current.score() if current else "本群还没开局。分数只保留到本局结束。"
    if raw in CONTROLS:
        if not current:
            return "本群没有正在进行的答题。"
        if uid != current.host and event.sender.role not in {"owner", "admin"}:
            return "只有发起人、群主或群管理员能提前揭晓或结束。"
        await game.advance(bot, scope, current, end=raw in {"结束", "停止"})
        return ""
    return await _start(bot, scope, uid, raw, current)


@quiz.handle()
async def handle_quiz(bot: Bot, event: MessageEvent, matcher: Matcher, args: Message = CommandArg()) -> None:
    if not isinstance(event, GroupMessageEvent):
        await matcher.finish("猜群友只能在群里玩。到群里发 /猜群友 试玩 就能体验。")
    if event.user_id == event.self_id or event.anonymous:
        return
    if any(s.type != "text" for s in args):
        await matcher.finish("请使用纯文字命令。只能为本人投稿或同意使用本群历史。")
    raw = args.extract_plain_text().strip()
    scope = _scope(event)
    try:
        if _letter(raw):
            result = _vote(event, _letter(raw))
        else:
            # 同时到达的两次揭晓都属于同一道题。等锁期间可能已有别人在发下一题。
            before = game.active.get(scope)
            turn = before.index if before else None
            if raw in CONTROLS and before and not before.deadline:
                return
            async with game.lock_for(scope):
                if raw in CONTROLS and (game.active.get(scope) is not before or before and turn != before.index):
                    return
                result = await _command(bot, event, raw)
    except (OSError, ValueError, TypeError, KeyError, OverflowError) as exc:
        logger.warning(f"[quote_quiz] 题库或发送异常 {type(exc).__name__}")
        result = "这次操作没能完成，请稍后再试。可发 /猜群友 试玩 测试游戏。"
    if result:
        await matcher.finish(literal_message(result))


def _notice_rule(event: NoticeEvent) -> bool:
    return isinstance(event, (GroupDecreaseNoticeEvent, GroupRecallNoticeEvent))


notice = on_notice(rule=_notice_rule, priority=5, block=False)


@notice.handle()
async def handle_notice(event: NoticeEvent) -> None:
    """退群、撤回时取消可能包含该内容的局，不在群里重新引用原话。"""
    scope = _scope(event)
    async with game.lock_for(scope):
        current = game.active.get(scope)
        uid = event.user_id
        if isinstance(event, GroupDecreaseNoticeEvent) and uid == event.self_id:
            game.cancel(scope)
            return
        leaving = isinstance(event, GroupDecreaseNoticeEvent)
        if current and (not uid or uid in current.authors):
            # 先停局再写入。即使文件已丢失或无法写入，也不能再揭晓相关发言。
            if leaving or event.message_id in current.source_ids:
                game.cancel(scope)
        try:
            if leaving:
                store.withdraw(scope, uid)
            else:
                store.recall(scope, uid, event.message_id)
        except (OSError, ValueError) as exc:
            logger.warning(f"[quote_quiz] 退群或撤回未保存：{type(exc).__name__}")
