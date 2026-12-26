"""QQ 插件总开关的命令适配层：权限校验、参数分派和状态回复。

目录发现与改名由 bot_core.plugin_catalog 共用；本模块只登记 /plugin 管理路由。
开关影响下次加载，当前响应器和后台任务继续运行到机器人重启。
"""

# 公共目录表：只依赖标准库，不会因为管理插件而加载其它业务。
from src.bot_core.interaction_text import cute_reply, finish_text

from src.bot_core.plugin_catalog import (
    PLUGINS_DIR, canonical_plugin_name, iter_plugin_dirs, set_plugin_directory_enabled,
)

# 管理入口由 admin_console 注册，本插件只登记 plugin 子路由。
from nonebot import logger

# MessageEvent：拿到「谁在哪个群 / 私聊」发的命令。
# Message：命令后面跟的参数。
from nonebot.adapters.onebot.v11 import Message, MessageEvent

# Matcher：命令匹配器，用来「结束」这次对话（finish）。
from nonebot.matcher import Matcher

# CommandArg：提取命令后面那一串参数（比如「关 ai_chat」里的「关 ai_chat」）。
from nonebot.params import CommandArg
from src.admin_console import has_admin_role, register_admin_route
from src.command_catalog import plugin_label


# 基本路径 / 配置

# 本插件自己的名字：不允许被关闭。
_SELF_NAME = "plugin_manager"

def _is_admin(event: MessageEvent) -> bool:
    """判断发命令的人是不是管理员。

    使用 src/admin_roles.json 中的 plugin_manager 角色，空名单表示无人获权。
    """
    return has_admin_role(event.user_id, "plugin_manager")


# 小工具函数

# 目录身份统一来自公共目录表，聊天入口只整理输出格式。
def _list_plugins() -> list[tuple[str, bool]]:
    """共用目录识别规则，保持聊天列表原有的 (名称, 开关) 格式。"""
    return [(plugin.name, plugin.enabled) for plugin in iter_plugin_dirs(PLUGINS_DIR)]


# 目录身份统一来自公共目录表，聊天入口只整理输出格式。
def _toggle(name: str, enable: bool) -> str:
    """把共享目录开关的结果或异常转换成聊天回复，不尝试卸载插件。"""
    if not name.strip():
        return "请填写插件名。"
    try:
        name = canonical_plugin_name(name)
        if name == _SELF_NAME:
            if enable:
                return "「plugin_manager」已经开启，无需改动。"
            return "不能关闭 plugin_manager，否则无法通过命令重新开启插件。"
        changed = set_plugin_directory_enabled(name, enable, PLUGINS_DIR, protected={_SELF_NAME})
    except (ValueError, LookupError) as exc:
        return str(exc)
    except OSError as exc:
        action = "开启" if enable else "关闭"
        logger.warning(f"[plugin_manager] {action} {name} 失败：{type(exc).__name__}")
        return f"{action}「{name}」失败，请检查目录冲突或文件占用。"
    action = "开启" if enable else "关闭"
    if not changed:
        return f"「{name}」已经{action}，无需改动。"
    return f"已{action}「{name}」，重启机器人后生效。"


def _render_list() -> str:
    """把当前所有插件的开关状态拼成一段文字。"""
    lines = ["【插件开关状态】（改完重启机器人后生效）"]
    for name, enabled in _list_plugins():
        lines.append(f"{plugin_label(name)}：{'开启' if enabled else '关闭'}")
    lines.append("")
    lines.append(f"开关命令使用括号内的英文 ID，例如 /{_MANAGE_COMMAND} 开 weather。")
    lines.append(f"用法：/{_MANAGE_COMMAND} 关 插件名   /{_MANAGE_COMMAND} 开 插件名   /{_MANAGE_COMMAND} 全部关")
    return "\n".join(lines)


# 命令注册

# 管理命令直接使用业务名称；角色检查由共享路由和本插件共同保证。
_MANAGE_COMMAND = "plugin"


_ALL_ACTIONS = {"全部关": False, "全关": False, "alloff": False, "全部开": True, "全开": True, "allon": True}
_ACTIONS = {
    "关": False, "关闭": False, "off": False, "disable": False,
    "开": True, "开启": True, "on": True, "enable": True,
}


def _toggle_all(enable: bool) -> str:
    """只处理需要改变状态的插件，批量关闭时保留开关入口本身。"""
    action = "开启" if enable else "关闭"
    targets = [
        name for name, active in _list_plugins()
        if active != enable and (enable or name != _SELF_NAME)
    ]
    if not targets:
        return f"已经是全部{action}状态了。"
    return f"批量{action}结果：\n" + "\n".join(_toggle(name, enable) for name in targets)


def _switch_reply(text: str) -> tuple[str, str]:
    """收到已授权的命令，返回要显示的结果和提示类型。"""
    parts = text.split()
    if not parts or parts[0].casefold() in ("列表", "状态", "list", "ls"):
        return _render_list(), "info"
    action = parts[0].casefold()
    names = list(dict.fromkeys(parts[1:]))
    if action in _ALL_ACTIONS:
        if names:
            return f"批量开关后不能再写插件名。只改部分插件请用 /{_MANAGE_COMMAND} 开|关 插件名。", "usage"
        return _toggle_all(_ALL_ACTIONS[action]), "info"
    if action in _ACTIONS:
        enable = _ACTIONS[action]
        if not names:
            verb = "开" if enable else "关"
            return f"用法：/{_MANAGE_COMMAND} {verb} 插件名（可多个，空格隔开）。", "usage"
        return "\n".join(_toggle(name, enable) for name in names), "info"
    return (
        "没看懂这个操作。用法：\n"
        f"/{_MANAGE_COMMAND}              查看状态\n"
        f"/{_MANAGE_COMMAND} 关 名字...   关闭\n"
        f"/{_MANAGE_COMMAND} 开 名字...   开启\n"
        f"/{_MANAGE_COMMAND} 全部关       全关\n"
        f"/{_MANAGE_COMMAND} 全部开       全开",
        "usage",
    )


async def handle_switch(
    event: MessageEvent,
    matcher: Matcher,
    args: Message = CommandArg(),
):
    """先查管理员角色，未通过时不读目录，也不执行开关。"""
    if not _is_admin(event):
        return await matcher.finish(cute_reply("只有管理员能管理插件开关。", "permission"))
    reply, kind = _switch_reply(args.extract_plain_text())
    await finish_text(matcher, cute_reply(reply, kind))


async def _admin_manage(event: MessageEvent, matcher: Matcher, raw_text: str) -> None:
    """把 /plugin 后的文本复用给原有插件管理业务逻辑。"""
    await handle_switch(event, matcher, Message(raw_text))


register_admin_route("plugin", "plugin_manager", _admin_manage)
