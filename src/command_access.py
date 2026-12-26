"""命令白名单共用小工具：只有标准库，不加载任何插件、不写配置。

放在 plugins 目录外，帮助菜单读取权限时不会注册响应器或启动后台任务。
"""

import logging
from collections.abc import Callable, Iterable
from pathlib import Path
from weakref import WeakSet

from src.bot_core.json_store import load_json
from src.bot_core.plugin_catalog import PLUGINS_DIR, PLUGIN_ALIASES, plugin_directory_enabled


# 基本路径

# 本文件在 qqbot1/src/ 下，插件目录是它的兄弟 qqbot1/src/plugins/。
_PLUGINS_DIR = PLUGINS_DIR

# 白名单配置文件路径
_WHITELIST_CONFIG = _PLUGINS_DIR / "whitelist" / "config.json"
_read_error: str | None = None

# 插件目录改名后，仍让历史白名单配置按新名称生效。
# 这里只在内存中转换，不改动用户的白名单文件。
_RENAMED_WHITELIST_PLUGINS = PLUGIN_ALIASES

# 帮助响应器公开标记（精确豁免 /help、/cmd，不豁免整个 ai_chat）

# 只保存明确注册的帮助响应器类。不能根据消息文字豁免整个 ai_chat 插件。
_PUBLIC_HELP_MATCHERS = WeakSet()
_ADMIN_COMMAND_MATCHERS = WeakSet()
_SYSTEM_COMMAND_MATCHERS = WeakSet()
_OPT_IN_SWITCHES = WeakSet()


def starts_command(text: str, prefixes: Iterable[str], *, ignore_empty: bool = False) -> bool:
    """跳过前导空白，完整匹配多字符前缀。自然语言插件可以排除空前缀。"""
    text = text.lstrip()
    return any(text.startswith(prefix) for prefix in prefixes if prefix or not ignore_empty)


def register_opt_in_switch(matcher_class: type) -> None:
    """只登记本群防撤回的开关，不能通过相似的消息文字取得例外。"""
    _OPT_IN_SWITCHES.add(matcher_class)


def is_opt_in_switch(plugin: str, matcher: object) -> bool:
    """默认关闭不能拦住开关本身。角色、普通白名单和安静模式仍须单独检查。"""
    return plugin == "antirecall" and type(matcher) in _OPT_IN_SWITCHES


def register_system_command(matcher_class: type) -> None:
    """系统调试入口不依赖业务插件群开关，仍由处理器校验管理员角色。"""
    _SYSTEM_COMMAND_MATCHERS.add(matcher_class)
    register_admin_command(matcher_class)


def is_system_command(matcher: object) -> bool:
    return type(matcher) in _SYSTEM_COMMAND_MATCHERS


# 登记的是响应器类的身份，不是字符串命令名；WeakSet 不会为了这个标签永久持有已销毁的类。
# 这个标签只跳过普通命令白名单，真正管理授权仍由 admin_console 检查。
def register_admin_command(matcher_class: type) -> None:
    """登记会自行校验角色的管理响应器，不扩大普通命令的白名单权限。"""
    _ADMIN_COMMAND_MATCHERS.add(matcher_class)


def is_admin_command(matcher: object) -> bool:
    """只识别已登记的响应器对象，不能靠 /clrm 等消息文字冒充。"""
    return type(matcher) in _ADMIN_COMMAND_MATCHERS


# 给具体帮助响应器加公开标签；不能给整个 ai_chat 插件加标签，否则模型命令也会被放行。
def register_public_help(matcher_class: type) -> None:
    """ai_chat 创建 /help、/cmd 或 /adm cmd 后，登记该对象的精确身份。"""
    _PUBLIC_HELP_MATCHERS.add(matcher_class)


def is_public_help(matcher: object) -> bool:
    """NoneBot 预处理器收到的是响应器实例；不接受其它类或子类冒充。"""
    return type(matcher) in _PUBLIC_HELP_MATCHERS


# 配置读写


# 文件不存在时返回空字典，沿用默认开放规则。已有文件无法读取时返回 None，暂停普通命令。
# 旧插件名只在当前内存字典中迁移；setdefault 保留已明确配置的新名字，不回写真实配置。
# 这与管理角色的默认拒绝不同，不能复用它来读取管理员权限。
def load_config(path: Path) -> dict | None:
    """缺文件按未配置处理。文件存在但无法读取时返回 None，不能视作允许所有人。"""
    global _read_error
    try:
        data = load_json(path)
        if not isinstance(data, dict):
            raise ValueError("白名单必须按插件名配置")
    except FileNotFoundError:
        data = {}
    except (OSError, ValueError, RecursionError) as exc:
        error = type(exc).__name__
        if error != _read_error:
            logging.getLogger(__name__).warning("普通命令白名单暂不可用，暂停对应命令 (%s)", error)
            _read_error = error
        return None
    _read_error = None

    # 仅处理分插件白名单；其它管理员配置可能也有同名字段，不能碰。
    if path == _WHITELIST_CONFIG:
        for old_name, new_name in _RENAMED_WHITELIST_PLUGINS.items():
            if old_name not in data:
                continue
            # 新旧名称同时出现时，以用户当前明确配置的新名称为准。
            data.setdefault(new_name, data[old_name])
            data.pop(old_name, None)
    return data


def plugin_whitelist(config: dict | None, plugin_name: str) -> list[str] | None:
    """空列表明确表示不限名单。损坏的字段只影响该插件，不能放开其他用户。"""
    if config is None:
        return None
    raw = config.get(plugin_name, [])
    if not isinstance(raw, list):
        return None
    if not raw:
        return []
    members = []
    for uid in raw:
        if isinstance(uid, (str, int)) and not isinstance(uid, bool):
            text = str(uid).strip()
            if text.isascii() and text.isdecimal():
                members.append(text)
    return members or None


def command_allowed(config: dict | None, plugin_name: str, user_id: object) -> bool:
    """缺失/空名单公开，读取失败暂时拒绝，非空名单仅允许名单成员。"""
    whitelist = plugin_whitelist(config, plugin_name)
    return whitelist is not None and (not whitelist or str(user_id) in whitelist)


# 帮助菜单可见性


# 检查源目录是否带禁用前缀，表示下次加载时的目录状态，不能证明当前进程已经加载成功。
# 两个目录都不存在时返回 True，以兼容内置/外部插件；加载健康应另查运行时信息。
def is_plugin_enabled(plugin_name: str) -> bool:
    """按共用目录表筛选菜单；无本地目录的内置/外部插件保持原有可见规则。"""
    return plugin_directory_enabled(plugin_name, _PLUGINS_DIR) is not False


# 普通帮助条目先检查全局目录状态，再检查这个用户的插件白名单。
# 这个返回值只用于菜单筛选；执行时仍要经过实际响应器的权限和群设置检查。
def help_plugin_visible(plugin_name: str, user_id: object) -> bool:
    """结合白名单与启用状态：用户能否在 /help、/cmd 里看到该插件的普通功能。

    返回 False 的情况：
    - 该插件被禁用（文件夹以 _ 开头）
    - 白名单读取失败、该插件的名单损坏，或者用户不在非空名单中
    """
    if not is_plugin_enabled(plugin_name):
        return False
    whitelist_config = load_config(_WHITELIST_CONFIG)
    return command_allowed(whitelist_config, plugin_name, user_id)


def menu_whitelist() -> Callable[[str, object], bool]:
    """每次创建菜单只读一次白名单。调用方先判断目录开关，实际执行命令时仍独立检查。"""
    config = None
    loaded = False

    def visible(plugin: str, user_id: object) -> bool:
        nonlocal config, loaded
        if not loaded:
            config = load_config(_WHITELIST_CONFIG)
            loaded = True
        return command_allowed(config, plugin, user_id)

    return visible
