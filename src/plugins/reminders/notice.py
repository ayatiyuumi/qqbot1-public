"""提醒通知的 QQ 消息。群里只 @ 创建者，正文不当成 CQ 码再解析。"""

from nonebot.adapters.onebot.v11 import Message, MessageSegment

# 通知模板和确认话术还要占一些字。正文停在这里，整条消息才能落在 QQ 能收的长度内。
NOTICE_TEXT_MAX = 1800


def clip_notice_text(text: str, limit: int = NOTICE_TEXT_MAX) -> str:
    """超长提醒正文截断后再发。QQ 拒收时这条提醒会一直重试，人却收不到。"""
    body = "" if text is None else str(text)
    if limit < 1:
        raise ValueError("提醒正文上限必须大于零")
    if len(body) <= limit:
        return body
    return body[: limit - 1].rstrip() + "…"


def build_reminder_notice(text: str, *, user_id: int, group: bool) -> Message:
    """群提醒只 @ 创建者。正文固定为文字段，内容里的 [CQ:...] 不会变成 @全体或图片。"""
    if not group:
        return Message(MessageSegment.text(text))
    return MessageSegment.at(str(user_id)) + MessageSegment.text(" " + text)
