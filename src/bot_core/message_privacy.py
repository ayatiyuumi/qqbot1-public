"""保护 RSS 登录命令。框架先记录收到的事件，之后才执行插件预处理器。"""

from nonebot import get_driver
from nonebot.adapters.onebot.v11 import Adapter, Bot, GroupMessageEvent, Message, MessageEvent, PrivateMessageEvent
from nonebot.message import event_preprocessor
from nonebot.permission import SUPERUSER
from nonebot.typing import T_State

from .command_args import rss_cookie_command

_installed = False
_LOGIN_KEY = "_rss_login_arguments"


class _LoginArguments:
    """只跟随本次事件，打印状态字典时不展开参数。"""

    __slots__ = ("text",)

    def __init__(self, text: str) -> None:
        self.text = text


def take_login_args(state: T_State) -> str:
    """授权的处理器取走一次。即使框架浅复制了状态，也不会留下第二份可用参数。"""
    saved = state.pop(_LOGIN_KEY, None)
    if not isinstance(saved, _LoginArguments):
        return ""
    text, saved.text = saved.text, ""
    return text


async def _protect_login(bot: Bot, event: MessageEvent, state: T_State) -> None:
    """聊天记录插件在事件结束后保存消息，必须在分发前去掉所有登录参数。"""
    text = event.get_plaintext().lstrip()
    command = rss_cookie_command(text, bot.config.command_start)
    if not command:
        return
    event.message = Message(command)
    event.original_message = Message(command)
    event.raw_message = command

    # 上游会再次检查权限。只给原本有权限的私聊保留参数，群聊和其他用户直接丢弃。
    arguments = text[len(command):]
    if isinstance(event, PrivateMessageEvent) and arguments[:1].isspace() and await SUPERUSER(bot, event):
        state[_LOGIN_KEY] = _LoginArguments(arguments.strip())


def is_login_message(event: object) -> bool:
    """按适配器去掉 @ 和回复后的命令判断。保留实际参数供私聊处理器使用。"""
    if not isinstance(event, MessageEvent):
        return False
    return bool(rss_cookie_command(event.get_plaintext(), get_driver().config.command_start))


class _PrivateMessage(PrivateMessageEvent):
    def get_event_description(self) -> str:
        if is_login_message(self):
            return "RSS 私聊配置，已隐藏消息内容"
        return super().get_event_description()


class _GroupMessage(GroupMessageEvent):
    def get_event_description(self) -> str:
        if is_login_message(self):
            return "RSS 群聊配置请求，已隐藏消息内容"
        return super().get_event_description()


def install() -> None:
    """注册日志描述与分发前的参数保护。启动入口和 RSS 插件可重复调用。"""
    global _installed
    if _installed:
        return
    Adapter.add_custom_model(_PrivateMessage, _GroupMessage)
    event_preprocessor(_protect_login)
    _installed = True
