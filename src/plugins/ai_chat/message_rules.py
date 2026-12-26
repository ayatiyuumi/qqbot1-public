"""自然聊天和免 @ 续话共用的消息判断。命令前缀和 EventToMe 由入口处理。"""

from dataclasses import dataclass

from nonebot.adapters.onebot.v11 import GroupMessageEvent, MessageEvent

from src.bot_core.boardgame_commands import is_plain_game_request

from . import followup, loop_guard, qq_faces


def is_own_message(event: MessageEvent) -> bool:
    return event.user_id == event.self_id


@dataclass
class _MessageContent:
    chattable: bool = False
    has_quote: bool = False
    quotes_other: bool = False
    mentions_other: bool = False


def _inspect(event: MessageEvent) -> _MessageContent:
    """合并适配器已解析的引用和原始 reply 段，一次遍历区分内容和说话对象。"""
    self_id = str(getattr(event, "self_id", "") or "")
    reply = getattr(event, "reply", None)
    quoted = getattr(getattr(reply, "sender", None), "user_id", None)
    result = _MessageContent(
        has_quote=reply is not None,
        quotes_other=quoted is not None and str(quoted) != self_id,
    )
    for segment in event.get_message():
        kind = getattr(segment, "type", "") or ""
        data = getattr(segment, "data", None) or {}
        if kind == "reply":
            result.has_quote = True
            result.chattable = True
        elif kind == "at":
            target = str(data.get("qq") or "")
            if target and target != self_id:
                result.mentions_other = True
            result.chattable = True
        elif not result.chattable:
            if kind == "text":
                result.chattable = bool((data.get("text") or "").strip())
            else:
                # 普通文件回执和分享卡片不能触发私聊，表情类 JSON 可以。
                result.chattable = kind in {"image", "forward"} or qq_faces.is_emoji_content_segment(kind, data)
    return result


def message_names_someone_else(event: MessageEvent) -> bool:
    content = _inspect(event)
    return content.quotes_other or content.mentions_other


def _game_command(event: MessageEvent) -> bool:
    """明确的棋局操作被拒绝或没有对局时，不把指令再交给模型。"""
    return (isinstance(event, GroupMessageEvent) and is_plain_game_request(event.get_plaintext())
            and all(segment.type == "text" for segment in event.get_message()))


def accepts_addressed(event: MessageEvent) -> bool:
    """引用机器人或来源未知的消息，同时 @ 别人时保持沉默。"""
    if _game_command(event):
        return False
    content = _inspect(event)
    if content.mentions_other and content.has_quote and not content.quotes_other:
        return False
    # 适配器会去掉群里单独的 @机器人，仍需保留原有引导。
    return content.chattable or isinstance(event, GroupMessageEvent)


def accepts_followup(event: GroupMessageEvent) -> bool:
    """续话必须有内容、不带引用、没有点名别人，并且仍在该用户的窗口内。"""
    if getattr(event, "reply", None) is not None or _game_command(event):
        return False
    content = _inspect(event)
    if content.has_quote or content.mentions_other or not content.chattable:
        return False
    return followup.in_window(event.group_id, event.user_id)


def sender_names(event: MessageEvent) -> tuple[str, str]:
    sender = getattr(event, "sender", None)
    return (str(getattr(sender, "nickname", "") or ""), str(getattr(sender, "card", "") or ""))


def loop_guard_allows(event: MessageEvent) -> bool:
    """bot 互聊防循环：对方像 bot 时，每群窗口内最多回几次。"""
    nickname, card = sender_names(event)
    return loop_guard.should_reply(
        group_id=event.group_id if isinstance(event, GroupMessageEvent) else None,
        user_id=event.user_id,
        self_id=event.self_id,
        nickname=nickname,
        card=card,
    )
