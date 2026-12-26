"""分插件命令白名单插件。

功能
----
给「每个插件」的 /斜杠命令分别配一份白名单（默认都不拦，所有人都能用）：
- config.json 里没写某个插件、或把它写成空列表 → 该插件的 /命令 所有人可用；
- 写了 QQ 号列表 → 只有名单里的人能触发该插件的 /命令。

例如 config.json 里写 {"ai_chat": [123456]}，那么 /deepseek、/gemini、/clrm 等
（同属 ai_chat 插件）就只对 123456 开放，其它插件的命令不受影响。
「同一个插件里的多个命令」共用一个白名单。

只拦「斜杠命令」：自然对话、自动解析、复读等消息，以及戳一戳等通知都不受影响。

原理
----
用 NoneBot 的 run_preprocessor（响应器运行前处理）：它能拿到「这个响应器属于哪个插件」。
如果这条消息是斜杠命令、且该插件配置了白名单、且发送者不在名单里，就抛 IgnoredException
取消这次响应，该命令就不会执行。
"""

# 共用权限工具：读取白名单，并检查命令是否允许执行。
from src import admin_console
from src.bot_core.interaction_text import cute_reply, finish_text

from src.command_access import (
    command_allowed, is_public_help, is_admin_command, load_config, plugin_whitelist, starts_command,
)
from src.command_catalog import plugin_label
from src.community_plugins import local_plugin_name

# 与白名单一起加载共享运行控制，不增加一个可以被误关掉的资源管理插件。
from src.runtime_control import install_runtime_control
install_runtime_control()

# Path：拼 config.json 的路径。
from pathlib import Path

# get_driver：拿 NoneBot 运行时配置（command_start，判断是不是斜杠命令）。
# on_command：注册 /白名单 查看命令。
from nonebot import get_driver, logger, on_command

# Event：NoneBot 通用事件基类。
from nonebot.adapters import Event

# MessageEvent：私聊 / 群聊消息事件的公共类型（只拦消息事件）。
from nonebot.adapters.onebot.v11 import MessageEvent, PrivateMessageEvent

# Matcher：响应器类型（用来拿它的所属插件名）。
from nonebot.matcher import Matcher

# run_preprocessor：响应器运行前处理装饰器；IgnoredException：取消这次响应的异常。
from nonebot.message import IgnoredException, run_preprocessor


# 配置

# 配置文件就放在本插件文件夹里（和 __init__.py 同一个目录）。
_CONFIG_PATH = Path(__file__).resolve().parent / "config.json"

# 斜杠命令的起始符（默认是 "/"，来自 NoneBot 配置 command_start）。
_COMMAND_START: set[str] = get_driver().config.command_start


def _load_config() -> dict | None:
    """缺文件时不限制普通命令，已经存在的文件读坏时暂停普通命令。"""
    return load_config(_CONFIG_PATH)


def _is_command(event: MessageEvent) -> bool:
    """判断这条消息是不是「斜杠命令」（以 command_start 开头，默认 /）。"""
    # NoneBot 解析命令时会先忽略文字开头的空白；权限检查必须采用同样规则。
    # 否则「 /命令」仍能被响应器识别，却可能跳过普通命令白名单。
    return starts_command(event.get_plaintext(), _COMMAND_START)


# 响应器运行前处理：按插件白名单拦截斜杠命令

@run_preprocessor
async def _whitelist_gate(matcher: Matcher, event: Event):
    """在每个响应器运行前，检查它所属插件的命令白名单。

    - 不是消息事件（戳一戳等通知）→ 不管；
    - 不是斜杠命令（自然对话、自动解析等）→ 不管；
    - 该插件没配白名单 / 空列表 → 所有人可用，不管；
    - 发送者在白名单里 → 放行。
    其余情况抛 IgnoredException，取消这次响应（命令不执行）。
    """
    if not isinstance(event, MessageEvent):
        return
    if not _is_command(event):
        return

    # 这个响应器属于哪个插件（比如 ai_chat）。拿不到插件名就说明不是插件里的命令，放行。
    try:
        plugin = local_plugin_name(matcher.plugin_name or "")
    except Exception:
        plugin = ""

    # 帮助入口公开；管理响应器自行检查角色，不叠加普通命令白名单。
    # 精确检查响应器身份，/clrm me 等普通入口仍走原来的白名单。
    if is_public_help(matcher) or is_admin_command(matcher):
        return
    if not plugin or command_allowed(_load_config(), plugin, event.user_id):
        return

    logger.debug(f"[whitelist] 插件 {plugin} 的命令未通过普通白名单检查")
    raise IgnoredException(f"whitelist denied for plugin {plugin}")


# /白名单 查看当前各插件的白名单

show_cmd = on_command(
    "白名单",
    aliases={"whitelist", "白名单列表"},
    priority=5,
    block=True,
)


@show_cmd.handle()
async def _show(matcher: Matcher, event: MessageEvent) -> None:
    """群内只列个人状态，插件管理员可在私聊查看完整名单。"""
    cfg = _load_config()
    if cfg is None:
        await matcher.finish(cute_reply("白名单暂时无法读取，请联系维护者检查配置。", "error"))
        return
    if not cfg:
        await matcher.finish(cute_reply("目前没有设置普通命令白名单。管理权限、私聊限制和群开关仍然有效。", "info"))
        return

    show_members = isinstance(event, PrivateMessageEvent) and admin_console.has_admin_role(
        event.user_id, "plugin_manager",
    )
    heading = "普通命令白名单" if show_members else "你的普通命令白名单状态"
    lines = [f"{heading}（仍需符合角色和群设置）："]
    for plugin in sorted(cfg):
        members = plugin_whitelist(cfg, plugin)
        if members is None:
            status = "配置异常，暂不可用"
        elif not members:
            status = "不限名单"
        elif show_members:
            status = "、".join(members)
        else:
            status = "已在名单" if str(event.user_id) in members else "不在名单"
        lines.append(f"  {plugin_label(plugin)}：{status}")
    await finish_text(matcher, cute_reply("\n".join(lines), "info"))
