"""bot 互聊防循环。

群里如果有别的机器人 @ 我们，两边很容易你一句我一句停不下来。这里做三件事：

1. 识别「对方是 bot」：AI_CHAT_BOT_IDS 里列出的 QQ 号，或群名片/昵称含 bot。
   连续快速 @ 不再把这个人记成 bot，避免真人连发之后不再记进个人印象。
2. 同一个群里，对 bot 的连续回复最多 AI_CHAT_BOT_MAX_EXCHANGES 次（默认 2），
   窗口 AI_CHAT_BOT_WINDOW 秒（默认 600）。用完后保持沉默，直到群里有真人发言
   或窗口过期。真人若在短窗口里已经被回过这么多次，只跳过这个人，不占用整群次数；
   对方正常说一句（不是 @）就恢复。
3. 自己发的消息永远不回（handlers._is_own_message 也有一道）。

全部状态只在内存里，重启清零。只做判断和记账，不发消息。
"""

from __future__ import annotations

import re
import time
from collections import deque
from dataclasses import dataclass, field

from src.bot_core.runtime_settings import stripped_setting as _env


def _env_bool(name: str, default: bool) -> bool:
    return _env(name, "1" if default else "0").lower() in {"1", "true", "yes", "on"}


def _env_float(name: str, default: float) -> float:
    try:
        return float(_env(name, str(default)))
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    try:
        return int(float(_env(name, str(default))))
    except ValueError:
        return default


def enabled() -> bool:
    return _env_bool("AI_CHAT_BOT_LOOP_GUARD", True)


def known_bot_ids() -> set[str]:
    raw = _env("AI_CHAT_BOT_IDS", "")
    return {part for part in re.split(r"[\s,，;；\[\]\"']+", raw) if part.isdigit()}


def max_exchanges() -> int:
    return max(0, _env_int("AI_CHAT_BOT_MAX_EXCHANGES", 2))


def window_seconds() -> float:
    return max(1.0, _env_float("AI_CHAT_BOT_WINDOW", 600.0))


def name_heuristic_enabled() -> bool:
    return _env_bool("AI_CHAT_BOT_NAME_HEURISTIC", True)


# 「连续快速 @」启发：同一人 RAPID_COUNT 次 @ 我们，且相邻间隔都不超过 RAPID_GAP 秒。
def rapid_count() -> int:
    return max(0, _env_int("AI_CHAT_BOT_RAPID_COUNT", 3))


def rapid_gap() -> float:
    return max(0.1, _env_float("AI_CHAT_BOT_RAPID_GAP", 15.0))


_BOT_NAME_RE = re.compile(r"bot|机器人", re.IGNORECASE)


@dataclass
class _GroupState:
    bot_replies: int = 0
    window_start: float = 0.0
    muted: bool = False
    # 每个发言人最近几次 @ 我们的时间戳。
    mention_times: dict[str, deque] = field(default_factory=dict)


_groups: dict[str, _GroupState] = {}
# (群号, QQ) -> 这个人在「连续快速 @」期间已经被回过几次。不是 bot 身份。
_rapid_replies: dict[tuple[str, str], int] = {}


def reset() -> None:
    _groups.clear()
    _rapid_replies.clear()


def _state(group_id: object) -> _GroupState:
    key = str(group_id)
    st = _groups.get(key)
    if st is None:
        st = _groups[key] = _GroupState()
    return st


def looks_like_bot(user_id: object, *, nickname: str = "", card: str = "",
                   self_id: object = None, group_id: object = None,
                   now: float | None = None) -> bool:
    """只判断是不是 bot，不记账。连续快速 @ 不算 bot。"""
    uid = str(user_id)
    if self_id is not None and uid == str(self_id):
        return True
    if uid in known_bot_ids():
        return True
    if name_heuristic_enabled() and (_BOT_NAME_RE.search(nickname or "") or _BOT_NAME_RE.search(card or "")):
        return True
    return False


def _mentions_are_rapid(group_id: object, user_id: object) -> bool:
    """最近几次 @ 是不是都挤在短窗口里。群号缺失或次数设成 0 时不算。"""
    need = rapid_count()
    if not need or group_id is None:
        return False
    times = _state(group_id).mention_times.get(str(user_id))
    if not times or len(times) < need:
        return False
    recent = list(times)[-need:]
    return all(b - a <= rapid_gap() for a, b in zip(recent, recent[1:]))


def note_user_reply(group_id: object, user_id: object, now: float | None = None) -> None:
    """已经回过这个人一次。只有 @ 仍挤在短窗口里才累计，窗口散开就清零。"""
    key = (str(group_id), str(user_id))
    if _mentions_are_rapid(group_id, user_id):
        _rapid_replies[key] = _rapid_replies.get(key, 0) + 1
    else:
        _rapid_replies.pop(key, None)


def note_mention(group_id: object, user_id: object, now: float | None = None) -> None:
    now = time.monotonic() if now is None else now
    st = _state(group_id)
    dq = st.mention_times.setdefault(str(user_id), deque(maxlen=8))
    dq.append(now)


def note_human_message(group_id: object, now: float | None = None) -> None:
    """群里有真人说话：解除沉默，计数清零。"""
    st = _state(group_id)
    st.bot_replies = 0
    st.muted = False
    st.window_start = 0.0


def allow_bot_reply(group_id: object, now: float | None = None) -> bool:
    """对 bot 发来的消息，是否还允许回复；允许时顺便记一次。"""
    now = time.monotonic() if now is None else now
    st = _state(group_id)
    if st.window_start and now - st.window_start > window_seconds():
        st.bot_replies = 0
        st.muted = False
        st.window_start = 0.0
    if st.muted:
        return False
    if st.bot_replies >= max_exchanges():
        st.muted = True
        return False
    if not st.window_start:
        st.window_start = now
    st.bot_replies += 1
    return True


def should_reply(*, group_id: object, user_id: object, self_id: object,
                 nickname: str = "", card: str = "", mentioned: bool = True,
                 now: float | None = None) -> bool:
    """自然对话入口调用：返回 False 表示这次保持沉默。

    私聊（group_id 为 None）只拦自己发的消息。
    """
    if str(user_id) == str(self_id):
        return False
    if group_id is None or not enabled():
        return True
    now = time.monotonic() if now is None else now
    if mentioned:
        note_mention(group_id, user_id, now)
    if looks_like_bot(user_id, nickname=nickname, card=card, self_id=self_id,
                      group_id=group_id, now=now):
        return allow_bot_reply(group_id, now)
    # 真人连着 @：次数用完就先不接这个人。不记成 bot，也不占用整群的 bot 次数。
    if mentioned and _mentions_are_rapid(group_id, user_id):
        if _rapid_replies.get((str(group_id), str(user_id)), 0) >= max_exchanges():
            return False
    return True


def observe_group_message(*, group_id: object, user_id: object, self_id: object,
                          nickname: str = "", card: str = "", mentioned: bool = False,
                          now: float | None = None) -> None:
    """旁听群里每条消息：真人发言解除对 bot 的沉默。不是 @ 的普通一句，同时恢复此人的连发限制。"""
    if str(user_id) == str(self_id):
        return
    if looks_like_bot(user_id, nickname=nickname, card=card, self_id=self_id, group_id=group_id, now=now):
        return
    note_human_message(group_id, now)
    if not mentioned:
        _rapid_replies.pop((str(group_id), str(user_id)), None)
