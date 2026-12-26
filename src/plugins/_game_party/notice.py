"""开黑通知的 QQ 消息。游戏名是文字段，@ 只用 at 段。"""

from nonebot.adapters.onebot.v11 import Message, MessageSegment


class At:
    def __init__(self, user_id: object) -> None:
        self.user_id = str(user_id)


def party_message(*parts: str | At, suffix: str = "") -> Message:
    """游戏名等文字不解析 CQ。需要 @ 时传入 At(qq)，不会 @全体。"""
    message = Message()
    for part in parts:
        if isinstance(part, At):
            if part.user_id and part.user_id != "all":
                message += MessageSegment.at(part.user_id)
            continue
        message += MessageSegment.text(str(part))
    if suffix:
        message += MessageSegment.text("\n" + suffix)
    return message
