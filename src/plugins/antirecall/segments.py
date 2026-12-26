"""把原始 OneBot 消息转换成可再次发送的消息段。保留文本和普通 @，丢弃不能直接发送的卡片。"""

from typing import Any

from nonebot.adapters.onebot.v11 import Message, MessageSegment

from src.bot_core.qq_outbound import resend_at


# 能被 NapCat 直接发送的段。
_KEEP_TYPES = {
    "text",
    "face",
    "image",
    "at",
    "record",
    "video",
    "rps",
    "dice",
    "shake",
    "poke",
    "share",
    "contact",
    "location",
    "music",
}
# 这些段直接重发常被拒绝，不能把内容当成普通文本补发。
_DROP_TYPES = {
    "reply",
    "forward",
    "node",
    "json",
    "xml",
    "markdown",
    "keyboard",
    "marketface",
    "mface",
    "file",
    "anonymous",
}


def _segments_from_raw(raw: Any) -> list[MessageSegment]:
    """兼容接口返回的 CQ 字符串、字典列表和已解析消息。"""
    if raw is None:
        return []
    if isinstance(raw, Message):
        return list(raw)
    if isinstance(raw, MessageSegment):
        return [raw]
    if isinstance(raw, str):
        return list(Message(raw))
    if isinstance(raw, list):
        segs: list[MessageSegment] = []
        for item in raw:
            if isinstance(item, MessageSegment):
                segs.append(item)
            elif isinstance(item, dict):
                typ = str(item.get("type") or "text")
                data = item.get("data") or {}
                if not isinstance(data, dict):
                    data = {}
                segs.append(MessageSegment(typ, dict(data)))
            elif isinstance(item, str):
                segs.append(MessageSegment.text(item))
            else:
                segs.append(MessageSegment.text(str(item)))
        return segs
    return list(Message(str(raw)))


def _image_resendable(data: dict) -> MessageSegment | None:
    """只用有效图片引用，跳过内部缓存编号。"""
    url = str(data.get("url") or "").strip()
    file = str(data.get("file") or "").strip()
    candidate = url or file
    if not candidate:
        return None
    ok_prefix = (
        "http://",
        "https://",
        "base64://",
        "file://",
        "file:/",
    )
    if candidate.startswith(ok_prefix):
        return MessageSegment.image(candidate)
    # 本机路径也可能由适配器直接提供。
    if "/" in candidate or "\\" in candidate:
        return MessageSegment.image(candidate)
    # 单独的文件名或 NapCat 内部编号通常无法直接重发。
    return None


def _resend_segment(segment: MessageSegment) -> MessageSegment | None:
    kind = segment.type
    data = dict(segment.data or {})
    if kind in _DROP_TYPES:
        return None
    if kind not in _KEEP_TYPES:
        return MessageSegment.text(str(data["text"])) if data.get("text") else None
    if kind == "text":
        return MessageSegment.text(str(data.get("text", "")))
    if kind == "face":
        try:
            return MessageSegment.face(int(data.get("id")))
        except (TypeError, ValueError, OverflowError):
            return None
    if kind == "at":
        return resend_at(data.get("qq"))
    if kind == "image":
        return _image_resendable(data)
    if kind in {"record", "video"}:
        file = str(data.get("file") or data.get("url") or "").strip()
        if "/" in file or "\\" in file:
            return MessageSegment(kind, {"file": file})
        return None
    return MessageSegment(kind, data)


def normalize_resend_message(raw: Any) -> Message:
    """逐段转换。文本里的 CQ 码保持为文字，不能在兜底时重新解释成 @ 或图片。"""
    segments = _segments_from_raw(raw)
    out = Message()
    for segment in segments:
        cleaned = _resend_segment(segment)
        if cleaned is not None:
            out += cleaned
    if not out:
        plain = Message(segments).extract_plain_text().strip()
        if plain:
            out = Message(MessageSegment.text(plain))
    return out
