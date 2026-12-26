"""读取引用、合并转发或图片时的等待提示。是否发送由消息入口决定。"""

import random

from nonebot.adapters.onebot.v11 import GroupMessageEvent, MessageEvent

from src.bot_core.persona import fill_self_name
from src.bot_core.qq_segments import segment_type


# 「稍等」提示分四组：
# - 合并转发（聊天记录卡片）：「翻聊天记录」（优先级最高：合并转发里常有图片，但应识别为"转发"）
# - 图片需要识图：「看图」
# - 普通引用消息（reply）：「我看一下引用了什么消息」
# - 无法区分时：「消息」
_WAIT_REPLIES_REPLY = (
    "我看一下引用了什么消息～稍等哦 (๑•ᴗ•๑)",
    "让我看一下你引用的消息，请稍等。 (｡•̀ᴗ-)✧",
    "收到！{name}看看你引用的是啥，稍等一下下～ (つ´ω`)つ",
    "{name}先看看你引用的那条消息哦～ (｡･ω･｡)ﾉ",
    "唔，让我读一下引用内容，稍等呀～ (๑•ᴗ•๑)",
    "你引用的消息我先看一下下～ (つ´ω`)つ",
    "正在读你引用的那句话，稍候哦～ (｡•̀ᴗ-)✧",
    "{name}去看看引用里写了什么～ (✿╹◡╹)",
    "收到啦，先让我把引用的内容看一遍～ (๑>◡<๑)",
    "我先读读你引用的消息，请稍等呀～ (〃´ω`〃)",
    "稍候一下，{name}正在看被引用的消息～ (ง •̀_•́)ง",
    "引用的那条消息，{name}先看看哦～ (´▽`ʃ♡ƪ)",
)

_WAIT_REPLIES_FORWARD = (
    "让我读一下这段聊天记录，请稍等。 (๑•ᴗ•๑)",
    "正在整理聊天记录，请稍等。 (｡•̀ᴗ-)✧",
    "我正在查看这段聊天记录。 (つ´ω`)つ",
    "聊天记录较长，我会仔细读一下。 (๑>◡<๑)",
    "收到收到！我翻一下聊天记录，马上就好～ (｡･ω･｡)ﾉ",
    "聊天记录有点长，请稍等片刻。 (〃´ω`〃)",
    "{name}先翻翻这段聊天记录，稍等哦～ (｡･ω･｡)ﾉ",
    "让我把合并转发的聊天记录读一下～ (๑•ᴗ•๑)",
    "聊天记录收到啦，{name}正在看～ (つ´ω`)つ",
    "先读一读这段聊天记录，请稍候呀～ (｡•̀ᴗ-)✧",
    "{name}正在整理你发来的聊天记录哦～ (ง •̀_•́)ง",
    "稍等一下下，我看看这份聊天记录～ (✿╹◡╹)",
)

_WAIT_REPLIES_IMAGE = (
    "让我仔细看看这张图，请稍等。 (๑•ᴗ•๑)",
    "正在查看图片，请稍等。 (｡•̀ᴗ-)✧",
    "我会先看清图片内容。 (つ´ω`)つ",
    "{name}先看看图片里有什么呀～ (๑•ᴗ•๑)",
    "图片收到啦，让我看一下下～ (｡･ω･｡)ﾉ",
    "正在仔细看图，请稍候哦～ (ง •̀_•́)ง",
    "稍等呀，{name}先读读图片内容～ (つ´ω`)つ",
    "让我先把这张图看一看～ (｡•̀ᴗ-)✧",
    "{name}正在看图片，稍候一下下～ (๑>◡<๑)",
    "先看看图里画了什么哦～ (✿╹◡╹)",
    "图片内容让我仔细瞧瞧呀～ (〃´ω`〃)",
    "收到你的图啦，{name}正在查看～ (´▽`ʃ♡ƪ)",
)

_WAIT_REPLIES_GENERIC = (
    "让我看看这条消息，请稍等。 (๑•ᴗ•๑)",
    "正在读取这条消息，请稍等。 (｡•̀ᴗ-)✧",
    "收到收到！{name}看一下，马上就好～ (つ´ω`)つ",
    "消息收到啦，{name}先看看哦～ (｡･ω･｡)ﾉ",
    "稍等一下下，我正在读这条消息～ (๑•ᴗ•๑)",
    "让我把消息内容看一看呀～ (つ´ω`)つ",
    "{name}先读读你发来的内容～ (｡•̀ᴗ-)✧",
    "正在查看这条消息，稍候哦～ (ง •̀_•́)ง",
    "先给{name}一点点时间读消息呀～ (✿╹◡╹)",
    "唔，这条消息我先看一下～ (〃´ω`〃)",
    "让我先读读消息，再接着处理哦～ (๑>◡<๑)",
    "{name}正在读消息，请稍等一下下～ (´▽`ʃ♡ƪ)",
)


def needs_read_chat_log(event: MessageEvent) -> bool:
    """只有触发聊天后且确实要读引用、转发或图片时才需要提示。"""
    if getattr(event, "reply", None) is not None:
        return True
    return any(segment_type(seg) in ("forward", "reply", "image") for seg in event.get_message())


def _related_segment_types(event: MessageEvent) -> set[str]:
    """引用的原消息可能是适配器对象或字典，提示类型要同时考虑它和正文。"""
    types = {segment_type(seg) for seg in event.get_message()}
    reply = getattr(event, "reply", None)
    if reply is None:
        return types
    try:
        message = reply.message
        if not isinstance(message, str):
            for seg in message:
                types.add(segment_type(seg))
    except Exception:
        # 引用不完整时仍可按当前消息选择提示。
        pass
    return types


def wait_reply(event: MessageEvent) -> str:
    """按「合并转发 > 图片 > 普通引用 > 通用消息」的优先级，随机抽一句「稍等」提示。

    合并转发优先级最高：合并转发里常常包含图片，但应识别为"转发"而非"看图"。
    实在分不清时就统称"消息"。
    """
    types = _related_segment_types(event)
    if "forward" in types:
        pool = _WAIT_REPLIES_FORWARD
    elif "image" in types:
        pool = _WAIT_REPLIES_IMAGE
    elif "reply" in types:
        pool = _WAIT_REPLIES_REPLY
    else:
        pool = _WAIT_REPLIES_GENERIC
    group_id = event.group_id if isinstance(event, GroupMessageEvent) else None
    return fill_self_name(random.choice(pool), group_id=group_id)


def image_wait_reply(event: MessageEvent) -> str:
    """追问上一张图时，当前消息可能只有文字，直接选看图提示。"""
    return fill_self_name(random.choice(_WAIT_REPLIES_IMAGE), group_id=getattr(event, "group_id", None))
