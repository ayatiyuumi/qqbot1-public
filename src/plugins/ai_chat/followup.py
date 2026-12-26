"""群聊免 @ 续话：短时间窗口内用模型判断这句话是不是在跟机器人说。"""

from __future__ import annotations

import logging
import re
import time

from src.plugins.ai_chat import config, llm

logger = logging.getLogger(__name__)

_YES_RE = re.compile(r"\bYES\b", re.I)
_NO_RE = re.compile(r"\bNO\b", re.I)

# 键是 g群号:用户号，值是最近一次被 @ 或机器人回过这个人的 monotonic 时间。
_last_addressed: dict[str, float] = {}

_CLASSIFY_SYSTEM = (
    "你在判断群聊里这句话是不是在跟机器人继续说话。"
    "这个人刚刚和机器人聊过，但这次消息没有 @ 机器人。"
    "YES：在接上轮、追问、纠正、补充，或明显是对机器人说的。"
    "NO：在跟别人说话、开启无关新话题、只是附和群友，或无法判断。"
    "只输出 YES 或 NO，不要其他字。"
)


def _key(group_id: object, user_id: object) -> str:
    return f"g{group_id}:{user_id}"


def window_seconds() -> float:
    return float(getattr(config, "FOLLOWUP_WINDOW_SECONDS", 60) or 0)


def enabled() -> bool:
    return bool(getattr(config, "FOLLOWUP_ENABLED", True)) and window_seconds() > 0


def note_addressed(group_id: object, user_id: object, now: float | None = None) -> None:
    """记下这个人刚刚在跟机器人说话（刚 @ 过，或机器人刚回过他）。"""
    if group_id is None or user_id is None:
        return
    _last_addressed[_key(group_id, user_id)] = time.monotonic() if now is None else now


def in_window(group_id: object, user_id: object, now: float | None = None) -> bool:
    if not enabled():
        return False
    ts = _last_addressed.get(_key(group_id, user_id))
    if ts is None:
        return False
    current = time.monotonic() if now is None else now
    return (current - ts) <= window_seconds()


def close(group_id: object, user_id: object) -> None:
    _last_addressed.pop(_key(group_id, user_id), None)


def clear_all() -> None:
    """测试用：清空所有窗口。"""
    _last_addressed.clear()


def parse_verdict(raw: str) -> bool | None:
    """把模型输出解析成 True/False；看不懂返回 None。"""
    text = llm.scrub_think_markers(raw or "").strip()
    if not text:
        return None
    line = text.splitlines()[0].strip().strip("\"'。.!！？? ")
    # 只要一行里同时出现 YES 和 NO，就当作无法判断。
    has_yes = bool(_YES_RE.search(line)) or line in {"是", "是的", "对"}
    has_no = bool(_NO_RE.search(line)) or line in {"否", "不是"}
    if has_yes and has_no:
        return None
    if has_yes:
        return True
    if has_no:
        return False
    return None


async def is_speaking_to_bot(
    *,
    user_text: str,
    recent_chat: str,
    model: dict | None,
    fallbacks: list[dict] | None = None,
) -> bool:
    """请模型判断这句话是不是在跟机器人说。失败或看不懂时不回复。"""
    text = (user_text or "").strip()
    if not text or not model:
        return False
    messages = [
        {"role": "system", "content": _CLASSIFY_SYSTEM},
        {
            "role": "user",
            "content": (
                f"最近群聊：\n{recent_chat.strip() or '（没有更多上下文）'}\n\n"
                f"这个人的新消息：\n{text}\n\n"
                "请只回答 YES 或 NO。"
            ),
        },
    ]
    timeout = float(getattr(config, "FOLLOWUP_CLASSIFY_TIMEOUT", 8) or 8)
    for candidate in (model, *(fallbacks or ())):
        try:
            reply = await llm.call_model(
                candidate, messages, thinking=False,
                timeout=timeout, max_tokens=16, usage_kind="followup",
            )
        except Exception as exc:
            logger.warning(f"[ai-chat] 续话判断请求失败：{type(exc).__name__}")
            continue
        verdict = parse_verdict(llm.as_model_reply(reply).content)
        if verdict is not None:
            return verdict
    return False
