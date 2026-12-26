"""「复读机」插件

功能
----
同一个群里连续接相同消息时，第二条的发送者在快捷复读名单里就立即跟发；
其他人要接到第三条才跟发。支持普通文字和 QQ 表情（比如 /点赞 这种）。

典型场景（群聊复读）：
    小明：早
    小红（已配置快捷复读）：早
    机器人：早

    小明：[点赞]
    小红：[点赞]
    小蓝：[点赞]
    机器人：[点赞]

两条防刷屏 / 防误触的规则
------------------------
1. 只复读一次：同一条「连续相同」的消息，机器人只复读一次；
   后面还有人继续复读同一句，机器人不再跟着发。
2. 必须紧挨着：相同消息中间如果隔了其它消息
   （图片、表情、命令、别的文字等），就不复读。

其它说明
--------
- 默认只在「群聊」生效（私聊里 AI 会回复每一句话，和复读混在一起会很乱）。
- 机器人自己的消息（包括它自己复读的那条）不参与判断，避免自己复读自己。
- 状态只存在内存里，重启机器人后清空（这种小彩蛋不需要持久化）。
"""

# on_message：注册「收到消息就触发」的响应器（不需要 @ 机器人）
# GroupMessageEvent：群消息事件（用来判断是不是群聊、取群号）
# Message / MessageSegment：用来拼「文字 + 表情」的消息发回去
from nonebot import get_driver, on_message
from nonebot.message import event_preprocessor
from src.command_access import starts_command
from nonebot.adapters.onebot.v11 import (
    GroupMessageEvent,
    Message,
    MessageEvent,
    MessageSegment,
)
from nonebot.log import logger
from nonebot.matcher import Matcher
from pathlib import Path

from src.bot_core.json_store import load_json


# 代码中的可改配置（修改代码需重启；config.json 名单可即时更新）

# 是否要求每次接话来自不同的人。
#   True  -> 同一个人连续重复不增加接话次数（更贴近群聊复读场景）。
#   False -> 同一个人连发相同内容，也会增加次数。
REQUIRE_DIFFERENT_SENDER = True

# 普通用户等第三条，快捷名单里的当前接话者等第二条。
# 这份名单只改变复读门槛，不授予任何命令权限；名单文件可直接编辑，下一条消息生效。
NORMAL_REPEAT_COUNT = 3
EARLY_REPEAT_COUNT = 2
_CONFIG_FILE = Path(__file__).with_name("config.json")
_DEFAULT_EARLY_REPEAT_USERS: set[str] = set()

# 参与判断的最短「内容长度」。
#   内容长度 = 文字字符数 + 表情个数（一个表情算 1）。
#   0 表示不限；设大一点（比如 2）可以避免「1」「好」或单个表情这种太短的内容被误触发。
MIN_LENGTH = 1

# 是否在「私聊」里也启用。
#   True  -> 群聊 + 私聊都生效；False -> 只在群聊生效（默认）。
ENABLE_PRIVATE = False

# 排查开关：True 时会把每次判断过程打到日志；排查完改回 False，避免日志刷屏。
_DEBUG = False


# 状态：记录每个聊天里「相同内容的接话次数」和「是否已经复读过」
# 结构：{ 聊天标识: {"sig": 消息签名, "user_id": 发送者QQ,
#                     "count": 连续接话次数, "repeated": 是否已复读} }
# - sig：一条消息的「指纹」，用来判断两条消息内容是否相同（文字 + 表情都算）。
# - repeated：这条内容当前这轮「连续相同」里，机器人是不是已经复读过一次了。
# 聊天标识：群聊用 "group_群号"，私聊用 "private_QQ号"。
# 之所以自己拼标识，而不是直接用事件自带的 get_session_id()，
# 是因为群聊的 get_session_id() 会带上「群号 + 每个人」，而我们要的是
# 「整个群共用一个上一条记录」，这样 A 发、B 发相同内容才能被连起来。
_last: dict = {}


# 文件不存在时使用空名单；损坏或字段格式错误时只允许普通三条门槛。
# 空名单明确表示所有人都等第三条，不会回退成默认名单。
def _load_early_repeat_users() -> set[str]:
    """读取快捷复读 QQ 名单；每次判断门槛时读取，改 JSON 不用重启。"""
    try:
        data = load_json(_CONFIG_FILE)
    except FileNotFoundError:
        return set(_DEFAULT_EARLY_REPEAT_USERS)
    except (OSError, ValueError):
        return set()
    if not isinstance(data, dict):
        return set()
    users = data.get("early_repeat_users", [])
    if not isinstance(users, list):
        return set()
    result = set()
    for user in users:
        if isinstance(user, bool) or not isinstance(user, (str, int)):
            continue
        text = str(user).strip()
        if text.isdecimal() and int(text) > 0:
            result.add(str(int(text)))
    return result


def _chat_key(event: MessageEvent):
    """返回「当前聊天」的唯一标识；私聊被禁用时返回 None。"""
    if isinstance(event, GroupMessageEvent):
        return f"group_{event.group_id}"
    if ENABLE_PRIVATE:
        return f"private_{event.user_id}"
    return None


def _is_command(text: str) -> bool:
    """复读机与 NoneBot 的命令前缀保持一致，空前缀不把全部群聊当命令。"""
    try:
        prefixes = get_driver().config.command_start
    except ValueError:  # 离线工具可以单独加载本模块的判断函数。
        prefixes = {"/"}
    return starts_command(text, prefixes, ignore_empty=True)


def _extract_repeatable(event: MessageEvent):
    """从一条消息里提取「可复读」的部分：文字 + QQ 表情。

    返回一个三元组 (签名, 复读消息, 内容长度)：
    - 签名：用来比较两条消息内容是否相同（一串字符串）。
    - 复读消息：复读时要发出去的内容（Message 对象）。
    - 内容长度：文字字符数 + 表情个数，供 MIN_LENGTH 判断用。

    有图片、@ 或引用时整条不参与；只比较配文会把发了不同图片的人当成接话。
    """
    if getattr(event, "reply", None) is not None or getattr(event, "to_me", False):
        return "", Message(), 0
    sig_parts = []
    reply_msg = Message()
    content_len = 0

    for seg in event.get_message():
        if seg.type == "text":
            # 普通文字片段
            text = seg.data.get("text", "").strip()
            if not text:
                continue
            sig_parts.append("t:" + text)
            reply_msg += MessageSegment.text(text)
            content_len += len(text)
        elif seg.type == "face":
            # QQ 表情片段（比如 /点赞 发出的表情），数据里只有一个 id
            face_id = str(seg.data.get("id", ""))
            if not face_id:
                continue
            sig_parts.append("f:" + face_id)
            reply_msg += MessageSegment.face(face_id)
            content_len += 1
        else:
            return "", Message(), 0

    # \x1f 是一个聊天文字里几乎不会出现的控制字符，用它当分隔符，
    # 避免文字本身带 "|" 之类时把两条不同的消息误判成相同。
    signature = "\x1f".join(sig_parts)
    return signature, reply_msg, content_len


# 注册响应器 + 主逻辑

# on_message：收到任何消息都会进这里（无需 @ 机器人）。
# block=False：本插件只「旁听」，处理完不拦截，不影响 AI 聊天等其它插件。
# priority=30：数字越大越晚执行，排在链接解析(10)、AI 聊天(20)之后，
#   这样带链接的、@ 机器人的消息会先被更合适的插件处理掉。
repeat_machine = on_message(priority=30, block=False)


def _advance(key: str, signature: str, user_id: int) -> bool:
    """同步更新这一轮。发送之前先标记，等待 QQ 响应时不会重复触发。"""
    previous = _last.get(key)
    if previous is None or previous["sig"] != signature:
        _last[key] = {"sig": signature, "user_id": user_id, "count": 1, "repeated": False}
        return False

    same_sender = previous["user_id"] == user_id
    previous["user_id"] = user_id
    if previous["repeated"] or (REQUIRE_DIFFERENT_SENDER and same_sender):
        return False
    previous["count"] += 1
    threshold = EARLY_REPEAT_COUNT if str(user_id) in _load_early_repeat_users() else NORMAL_REPEAT_COUNT
    if previous["count"] < threshold:
        return False
    previous["repeated"] = True
    return True


# 每个群保留上一条可复读内容与是否已经复读；只处理文字/QQ 表情，并排除机器人自身消息。
# 相同内容必须连续出现，复读一次后继续相同也不再跟发；不同内容会更新当前状态。
@event_preprocessor
async def break_interrupted_round(event: MessageEvent) -> None:
    """命令、链接和对话可能被前面的插件处理完。先打断旧轮次，不在这里计数或发送。"""
    if event.user_id == event.self_id:
        return
    key = _chat_key(event)
    previous = _last.get(key)
    if previous is None:
        return
    signature, _, _ = _extract_repeatable(event)
    if previous["sig"] != signature or _is_command(event.get_plaintext()):
        _last.pop(key, None)


@repeat_machine.handle()
async def handle_repeat(event: MessageEvent, matcher: Matcher):
    """机器人自己的消息既不计数，也不中断。命令、纯图和过短消息会中断连续复读。"""
    if event.user_id == event.self_id:
        return
    key = _chat_key(event)
    if key is None:
        return

    signature, reply_msg, length = _extract_repeatable(event)
    if not signature or _is_command(event.get_plaintext().strip()) or length < MIN_LENGTH:
        _last.pop(key, None)
        return
    if _advance(key, signature, event.user_id):
        if _DEBUG:
            logger.info(f"[repeat] 复读触发，接话次数 {_last[key]['count']}")
        await matcher.send(reply_msg)
