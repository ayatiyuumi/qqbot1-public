"""为 QQ 业务提示随机补一句话，技术错误详情转交统一调试记录。

只处理调用方明确选中的提示文字，不注册响应器、不拦截消息，也不改模型回复。
成功、等待和失败由业务分支指定；混合结果用 info，避免把部分失败说成全部成功。
"""

import random
from typing import Literal

from nonebot.adapters.onebot.v11 import Message, MessageSegment
from nonebot.matcher import Matcher

from src.bot_core.persona import fill_self_name, set_request_group


Tone = Literal["info", "success", "waiting", "usage", "warning", "error", "empty", "permission"]

# 每类准备六句。原来的命令、编号、时间、路径和错误原因保留在正文里，
# 这些小句子另起一行，因此不会被拼进可复制的命令参数或文件路径。
_PHRASES: dict[Tone, tuple[str, ...]] = {
    "info": (
        "小提示送到～ (｡･ω･｡)ﾉ",
        "{name}把情况写在这里啦～ (๑•ᴗ•๑)",
        "给你看看这边的消息呀～ (´▽`ʃ♡ƪ)",
        "喏，信息在上面哦～ (つ≧▽≦)つ",
        "请查收这份小提示～ (｡•̀ᴗ-)✧",
        "叮～这边的情况就是这样啦 (o゜▽゜)o☆",
    ),
    "success": (
        "好啦，处理完成～ (๑•̀ㅂ•́)و✧",
        "完成啦，请查收～ (ﾉ◕ヮ◕)ﾉ*:･ﾟ✧",
        "这件事办好啦～ (｡•̀ᴗ-)✧",
        "嘿嘿，已经处理好啦～ (๑>◡<๑)",
        "叮咚～完成的小消息送到 (｡･ω･｡)ﾉ♡",
        "收工啦～给你比个小小的耶 (✿╹◡╹)v",
    ),
    "waiting": (
        "稍等一下下哦～ (｡･ω･｡)ﾉ",
        "{name}正在忙碌中，请稍候呀～ (๑•̀ㅂ•́)و✧",
        "请给我一点点时间～ (つ´ω`)つ",
        "正在努力处理中，稍等哦～ (ง •̀_•́)ง",
        "等一下下，让{name}继续处理～ (๑•ᴗ•๑)",
        "请稍候，{name}还在忙这件事呀～ (｡•̀ᴗ-)✧",
    ),
    "usage": (
        "照着上面的格式发就好啦～ (｡•̀ᴗ-)✧",
        "可以参考这个用法哦～ (๑•ᴗ•๑)",
        "小用法放在这里，给你看看～ (｡･ω･｡)ﾉ",
        "按提示填写参数就可以啦～ (✿╹◡╹)",
        "试试上面的写法呀～ (つ≧▽≦)つ",
        "{name}把用法写好啦，请查收～ (๑>◡<๑)",
    ),
    "warning": (
        "这个小提示先看一下哦～ (｡･ω･｡)ﾉ",
        "唔，请留意上面的说明呀～ (´･ω･`)",
        "{name}提醒你一下下～ (๑•́ ω •̀๑)",
        "先看看这里的情况哦～ (｡•́︿•̀｡)",
        "这边有个小提醒，请查收呀～ (つ´ω`)つ",
        "唔，把这个提示记一下哦～ (〃´ω`〃)",
    ),
    "error": (
        "呜，这次没能顺利完成呢… (｡•́︿•̀｡)",
        "唔，遇到一点状况了… (´･ω･`)",
        "这次卡住啦，请看看上面的说明 (；´д｀)ゞ",
        "呜呜，没能顺利办好这件事… (っ˘̩╭╮˘̩)っ",
        "这边遇到问题了，{name}把情况写在上面啦 (๑•́ ω •̀๑)",
        "唔，这次不太顺利呢… (´；ω；`)",
    ),
    "empty": (
        "这次暂时没有找到呢～ (´･ω･`)",
        "唔，这边暂时空空的呀～ (｡•́︿•̀｡)",
        "{name}这次还没找到哦～ (๑•́ ω •̀๑)",
        "暂时没有对应结果呢～ (つ´ω`)つ",
        "呜，这次没有匹配上呀～ (´；ω；`)",
        "这次的结果空空的呢～ (｡･ω･｡)",
    ),
    "permission": (
        "这项操作需要相应权限哦～ (｡･ω･｡)ﾉ",
        "唔，要满足上面的权限条件才可以呀～ (´･ω･`)",
        "{name}得按权限规则来哦～ (๑•́ ω •̀๑)",
        "请先确认上面的权限说明呀～ (｡•́︿•̀｡)",
        "这个操作有权限要求呢～ (つ´ω`)つ",
        "唔，这边需要对应的权限才行哦～ (〃´ω`〃)",
    ),
}

# 只记住每类刚抽到的一句，最多八条，不保存用户或群信息。
# 下一次同类提示换一句，避免连续两次恰好抽到相同的小回应。
_last_phrase: dict[Tone, str] = {}


def cute_reply(text: str, tone: Tone = "info") -> str:
    """保留业务提示；错误技术详情入日志，再补一句与结果相符的小回应。"""
    if not text.strip():
        return text
    if tone == "error":
        from .debug_trace import public_failure
        text = public_failure(text)
    elif tone in {"success", "waiting", "permission"}:
        from . import debug_trace
        debug_trace.note("business." + tone, text)
        current = debug_trace.current()
        if current is not None and tone == "success":
            current.stages["result"] = True
    phrases = _PHRASES[tone]
    previous = _last_phrase.get(tone)
    phrase = random.choice(tuple(item for item in phrases if item != previous))
    _last_phrase[tone] = phrase
    return f"{text}\n{fill_self_name(phrase)}"


def literal_message(text: str) -> Message:
    """整段当文字发出。用户内容里的 [CQ:...] 不会变成 @全体或图片。"""
    return Message(MessageSegment.text("" if text is None else str(text)))


async def finish_text(matcher: Matcher, text: str) -> None:
    """列表过长时逐段发送，最后一段才结束响应器。保留用户输入的 CQ 文字。"""
    from src.command_catalog import split_help_text

    parts = split_help_text(text)
    for part in parts[:-1]:
        await matcher.send(literal_message(part) if "[CQ:" in part else part)
    last = parts[-1]
    await matcher.finish(literal_message(last) if "[CQ:" in last else last)


def _install_group_capture() -> None:
    """每条消息记下群号，让随机话术跟本群人设走。"""
    try:
        from nonebot.adapters import Event
        from nonebot.message import event_preprocessor
    except Exception:
        return

    @event_preprocessor
    async def _capture_persona_group(event: Event) -> None:
        gid = getattr(event, "group_id", None)
        set_request_group(gid if isinstance(gid, int) else None)


_install_group_capture()
