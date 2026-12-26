"""把群旁听记录拼成聊天提示或续话快照。只处理传入的消息，不读缓存和数据库。"""

import re
from collections.abc import Reversible
from datetime import datetime

from src.bot_core.qq_mentions import account_label, normalize_account

from .context_speakers import _with_known_names

_LOOSE_NOISE = re.compile(r"（QQ：\d+）|@?QQ：\d+|\s|@")
# 只认我们写进去的说话人前缀。正文里的冒号不能当成另一个人。
_HISTORY_SPEAKER = re.compile(
    r"^(?:"
    r"[^\n：:]{1,40}?\s*[（(]\s*QQ\s*[：:]\s*\d{5,14}\s*[）)]"
    r"|"
    r"QQ\s*[：:]\s*\d{5,14}"
    r")\s*[：:](?P<body>.*)$",
    re.DOTALL,
)


def loose_chat_text(text: str) -> str:
    """去掉账号标签和空白，用来判断旁听是不是已经在共用历史里。"""
    return _LOOSE_NOISE.sub("", text or "")


def history_message_body(content: str) -> str:
    """共用历史开头的「名字（QQ：账号）：」不是这句话本身。没有这个前缀就原样返回。"""
    match = _HISTORY_SPEAKER.match(content or "")
    if not match:
        return content or ""
    return match.group("body") or ""


def _history_already_has(user_id: object, text: str, skip_user_texts: dict[str, list[str]] | None) -> bool:
    """同一人已经在共用历史里说过的同一长句，不再从旁听灌一遍。

    只认整句相同。新句子碰巧被更长的旧消息包含时仍然留下。短句不比，避免误伤。
    """
    if not skip_user_texts:
        return False
    account = normalize_account(user_id) or str(user_id or "")
    loose = loose_chat_text(text)
    if len(loose) < 8:
        return False
    blobs = skip_user_texts.get(account) or []
    return any(loose == blob for blob in blobs)


def _speaker(entry: dict) -> str:
    if entry.get("from_bot"):
        return "你发出"
    return account_label(entry.get("user_id"), entry.get("name", ""))


def _with_image(text: str, image: str) -> str:
    if not image:
        return text
    note = "[图片，未识别]" if image == "图片" else f"[图片识别：{image}]"
    return f"{text}　{note}" if text else note


def _previous(entries: Reversible[dict], current_id: str, skip_ids: set[str] | None = None):
    """最新的排在前面。当前提问和已经合并进历史的消息不重复注入。"""
    for entry in reversed(entries):
        mid = str(entry.get("message_id") or "")
        if mid and (mid == current_id or (skip_ids and mid in skip_ids)):
            continue
        yield entry


def render_recent(
    entries: Reversible[dict], names: dict[str, str], *, current_id: str, max_chars: int,
    skip_message_ids: set[str] | None, skip_user_texts: dict[str, list[str]] | None,
) -> str:
    """优先给最近的整行留出字数，最后按聊天发生的顺序展示。"""
    lines = []
    for entry in _previous(entries, current_id, skip_message_ids):
        text = _with_known_names((entry.get("text") or "").strip(), names)
        if _history_already_has(entry.get("user_id"), text, skip_user_texts):
            continue
        content = _with_image(text, (entry.get("image") or "").strip())
        if not content:
            continue
        stamp = datetime.fromtimestamp(entry["timestamp"]).strftime("%H:%M")
        line = f"[{stamp}] {_speaker(entry)}：{content}"
        if len(line) > max_chars:
            break
        lines.append(line)
        max_chars -= len(line)
    if not lines:
        return ""
    return "【当前群近期公开聊天】\n" + "\n".join(reversed(lines))


def chat_snapshot(entries: Reversible[dict], *, current_id: str, limit: int) -> str:
    """续话判断只取最近几句原文，不补图片和近日摘要。"""
    limit = max(1, int(limit or 10))
    lines = []
    for entry in _previous(entries, current_id):
        text = (entry.get("text") or "").strip()
        if text:
            lines.append(f"{_speaker(entry)}：{text}")
            if len(lines) >= limit:
                break
    return "\n".join(reversed(lines))
