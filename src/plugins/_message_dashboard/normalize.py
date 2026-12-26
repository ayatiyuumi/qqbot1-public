"""把收到的群消息转换为适合网页展示、不会携带附件凭据的普通字典。

把 QQ 的文字、图片、引用和卡片等消息段整理成可保存的摘要。
阅读主线：normalize_event → _summarize_message → _segment_summary。
这是接收信息的分类，不判断命令是否真的执行成功；附件的具体内容由 media.py 按需读取。
"""

from __future__ import annotations

import time
from collections.abc import Mapping
from typing import Any

from src.bot_core.command_args import rss_cookie_command


# 一条超长消息不能无限占用数据库或网页内存。这里只限制展示副本，
# 不会修改 NoneBot 收到的消息，因此也不会影响其他插件处理命令。
MAX_TEXT_LENGTH = 16_000
MAX_SEGMENTS = 64
MAX_NAME_LENGTH = 200


def _field(value: Any, name: str, default: Any = None) -> Any:
    """兼容 NoneBot 的对象字段和测试时使用的普通字典。"""
    if isinstance(value, Mapping):
        return value.get(name, default)
    return getattr(value, name, default)


# 先区分缺值，再转成有限长度的字符串；限制的是字符数，避免原始事件字段挤满数据库与页面。
def _short_string(value: Any, limit: int = 64) -> str:
    if value is None:
        return ""
    return str(value)[:limit]


def _numeric_label(value: Any) -> str:
    """回复/@ 只展示 QQ 数字标识，避免把奇怪的附件字段当文本保存。"""
    text = _short_string(value, 33)
    if text and len(text) <= 32 and text.lstrip("-").isascii() and text.lstrip("-").isdigit():
        return text
    return ""


def _segment_summary(segment: Any) -> dict[str, str]:
    """明确列出允许保存的字段，绝不序列化整个消息段的 data。"""
    kind = _short_string(_field(segment, "type", "unknown"))
    data = _field(segment, "data", {})
    if kind == "text":
        return {"type": "text", "text": _short_string(_field(data, "text", ""), MAX_TEXT_LENGTH + 1)}
    if kind == "at":
        target = _field(data, "qq", "")
        label = "@全体成员" if str(target) == "all" else f"@{_numeric_label(target)}"
        return {"type": "at", "text": label if label != "@" else "[@成员]"}
    if kind == "reply":
        message_id = _numeric_label(_field(data, "id", ""))
        label = f"[回复 {message_id}]" if message_id else "[回复消息]"
        return {"type": "reply", "text": label}

    # 图片、语音和卡片只保存类型摘要；URL、token、文件名和本机路径都不落库。
    labels = {
        "image": "[图片]",
        "record": "[语音]",
        "video": "[视频]",
        "file": "[文件]",
        "face": "[表情]",
        "mface": "[表情]",
        "forward": "[合并转发]",
        "node": "[转发消息]",
        "json": "[卡片消息]",
        "xml": "[卡片消息]",
        "share": "[分享链接]",
        "contact": "[联系人卡片]",
        "location": "[位置]",
        "music": "[音乐]",
        "poke": "[戳一戳]",
        "dice": "[骰子]",
        "rps": "[猜拳]",
    }
    if kind in labels:
        return {"type": kind, "text": labels[kind]}
    return {"type": "unknown", "text": "[其他消息]"}


def _summarize_message(message: Any) -> list[dict[str, str]]:
    """遍历消息段，分别整理可读文字与附件摘要；文字长度和段数都有上限。"""
    if isinstance(message, str):
        source = iter(({"type": "text", "data": {"text": message}},))
    else:
        try:
            source = iter(message)
        except TypeError:
            source = iter(())

    segments: list[dict[str, str]] = []
    # 段数和总字符数分别限制：大量短段与单个超长文本都不能无限增大记录。
    remaining = MAX_TEXT_LENGTH
    for segment in source:
        if len(segments) >= MAX_SEGMENTS:
            # 达到段数限制时，把最后一段末尾换成省略号，不突破总长度上限。
            if segments:
                segments[-1]["text"] = segments[-1]["text"][:-1] + "…"
            break
        summary = _segment_summary(segment)
        text = summary["text"]
        if not text:
            continue
        if len(text) > remaining:
            summary["text"] = text[: max(0, remaining - 1)] + "…"
            segments.append(summary)
            break
        segments.append(summary)
        remaining -= len(text)
        if remaining == 0:
            break
    return segments


# 只采集收到的群消息；用 original_message 保留框架去掉 @、命令前缀之前的原始表达。
# 这里只把允许的字段转成摘要，不序列化附件完整 data，也不保存下载 URL、Cookie 或转发对象内容。
# is_command 只说明命令前缀匹配，不能表示插件已经成功执行或权限已经通过。
def normalize_event(event: Any, bot_id: str, command_starts: set[str]) -> dict[str, Any] | None:
    """读取事件的展示字段；没有群号时跳过，避免意外收录私聊。"""
    group_id = _short_string(_field(event, "group_id"))
    if not group_id:
        return None
    sender = _field(event, "sender", {})
    user_id = _short_string(_field(event, "user_id", _field(sender, "user_id", "")))
    if user_id and user_id == str(bot_id):
        return None

    # original_message 保留原来的 @ 和回复；get_message() 可能已经被适配器
    # 去掉了这些段。绝不回退到 raw_message，以免原始 CQ 码泄露附件参数。
    message = _field(event, "original_message")
    if message is None:
        getter = _field(event, "get_message")
        message = getter() if callable(getter) else _field(event, "message", [])
    segments = _summarize_message(message)
    text = "".join(segment["text"] for segment in segments)

    # 从原消息的 text 段提取纯文字，忽略真正的 @ 段，让“@机器人 /help”也能识别。
    # 不直接用 get_plaintext：在预处理器执行前，框架可能已经改写了当前消息。
    # 这里只标记“以命令前缀开头”，不宣称某个插件已经成功执行了命令。
    plaintext = "".join(segment["text"] for segment in segments if segment["type"] == "text").lstrip()
    # 事件预处理器可以并行执行。即使原消息尚未被其他插件隐藏，也不能将参数存到面板。
    if rss_cookie_command(plaintext, command_starts):
        return None
    starts = sorted((start for start in command_starts if start), key=len, reverse=True)
    is_command = any(plaintext.startswith(start) for start in starts)
    command = plaintext.split(maxsplit=1)[0][:128] if is_command else ""

    user_name = (
        str(_field(sender, "card") or "").strip()
        or str(_field(sender, "nickname") or "").strip()
        or user_id
    )
    received_at = int(time.time())
    try:
        event_time = int(_field(event, "time", received_at))
    except (TypeError, ValueError, OverflowError):
        event_time = received_at
    if event_time < 0 or event_time > 253_402_300_799:
        # QQ 上报的时间仅用于展示；越界时回退到本机接收时间。
        event_time = received_at
    tome_getter = _field(event, "is_tome")
    is_tome = bool(tome_getter()) if callable(tome_getter) else bool(_field(event, "to_me", False))

    return {
        "time": event_time,
        "received_at": received_at,
        "bot_id": _short_string(bot_id),
        "group_id": group_id,
        "group_name": _short_string(_field(event, "group_name", ""), MAX_NAME_LENGTH),
        "user_id": user_id,
        "user_name": _short_string(user_name, MAX_NAME_LENGTH),
        "message_id": _short_string(_field(event, "message_id", "")),
        "text": text,
        "is_command": is_command,
        "command": command,
        "is_tome": is_tome,
        "segments": segments,
    }
