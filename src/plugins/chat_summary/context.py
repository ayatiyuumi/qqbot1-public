"""chat_summary 的群聊旁听缓冲区与消息过滤。

每个群维护一个固定长度的最近文字消息队列；过滤掉空消息、命令和触发总结的问句。

队列中的每项是 (昵称, 文字)，只保存在本进程内存。这里不主动发送回复，也不请求
模型；handlers.py 的旁听器负责排除机器人自身，再调用 _record。
阅读顺序：_normalize → _is_trigger_text → _record。
"""

# re：用正则匹配「他们在说些什么」这类问句
import re
# deque：固定长度的消息队列（只保留最近 N 条，防止内存无限增长）
from collections import deque

# GroupMessageEvent：群消息事件（用来判断是不是群聊、取群号、取发送者昵称）
from nonebot.adapters.onebot.v11 import GroupMessageEvent

from src.bot_core.qq_segments import display_name
from src.bot_core.qq_mentions import account_label, event_message, text_with_mentions

from . import config


# 状态：每个群的「最近聊天记录」
# 结构：{ 群号: deque([(昵称, 文字), (昵称, 文字), ...]) }
# deque(maxlen=MAX_MESSAGES) 会自动只保留最近 MAX_MESSAGES 条。
_buffer: dict[int, deque] = {}


# 工具函数

def _normalize(text: str) -> str:
    """去掉空格和常见标点，方便匹配“他们在说 些什么”“大家在聊什么？”这类写法。"""
    return re.sub(r"[\s，。！？、,.!?…~～]", "", text)


def _is_trigger_text(text: str) -> bool:
    """判断文字是否为请求总结群聊内容的整句问句/短命令。"""
    return bool(config._SUMMARY_REQUEST_RE.fullmatch(_normalize(text)))


def _sender_name(event: GroupMessageEvent) -> str:
    return display_name(getattr(event, "sender", None), str(event.user_id))


def _record(event: GroupMessageEvent) -> None:
    """把一条群文字消息记进对应群的缓冲队列。"""
    plain_text = event.get_plaintext().strip()
    text = text_with_mentions(event_message(event), self_id=event.self_id, skip_self=True)
    if not plain_text:
        return
    # 命令（/ 开头）不进总结，避免把 /clrm、/save 之类混进去
    if plain_text.startswith("/"):
        return
    # 触发句本身也不记，保证总结的是「之前的聊天」而不是这句问话
    if _is_trigger_text(plain_text):
        return

    name = account_label(event.user_id, _sender_name(event))
    queue = _buffer.setdefault(event.group_id, deque(maxlen=config.MAX_MESSAGES))
    queue.append((name, text))


def recent_lines(group_id: int) -> list[str] | None:
    """取装得下的最新完整记录。None 表示没有群记录，空列表表示最新一条也放不下。"""
    queue = _buffer.get(group_id)
    if not queue:
        return None
    # 从最新消息往前取，避免群聊活跃时只总结早已结束的话题。
    # 取完再恢复时间顺序；换行也占字符，整个模型输入不得超过 MAX_CHARS。
    lines: list[str] = []
    total = 0
    for name, text in reversed(queue):
        line = f"{name}：{text}"
        cost = len(line) + (1 if lines else 0)
        if total + cost > config.MAX_CHARS:
            break
        lines.append(line)
        total += cost
    lines.reverse()
    return lines
