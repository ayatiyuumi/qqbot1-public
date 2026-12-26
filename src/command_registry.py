"""聊天命令的集中命名配置。

NoneBot 在插件加载时注册命令，故修改 command_names.json 后需要手动重启机器人。
``nb run -r`` 不保证监听 JSON 改动。这里仅管理已经接入本注册表的命令；新插件可按相同方式调用
``command_spec``，避免把命令名散落在业务代码里。
"""

from __future__ import annotations

from pathlib import Path

from src.bot_core.json_store import load_json


_COMMAND_FILE = Path(__file__).resolve().parent / "command_names.json"


def _load_commands() -> dict:
    """读取命令表。损坏配置降级到各插件写明的默认命令，不能阻止机器人启动。"""
    try:
        data = load_json(_COMMAND_FILE)
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _normalize_command(value: object) -> str:
    """主命令和别名共用单段名称规则，空串表示配置无效。"""
    if not isinstance(value, str):
        return ""
    name = value.strip().lstrip("/")
    return "" if any(char.isspace() for char in name) else name


# 输入 key 是稳定的配置键，如 admin.root；default_name 是配置不可用时的名称。
# 命令名和别名去掉首尾空白及前导 /，拒绝包含空白的多段命令；主名从别名中移除。
# 返回 (主名称, 别名集合)，集合是独立对象，调用方修改不会污染默认配置。
# 函数本身每次读取 JSON；响应器通常在导入时调用它注册，所以运行中改 JSON 仍须重启。
def command_spec(key: str, default_name: str, default_aliases: set[str] | None = None,
                 *, commands: dict | None = None) -> tuple[str, set[str]]:
    """返回 ``on_command`` 可直接使用的主命令和别名。

    配置格式：``{"插件.用途": {"name": "命令名", "aliases": ["别名"]}}``。
    命令名不写斜杠；含空白、空字符串或非字符串的配置会安全回退到默认值。
    离线检查可传入公开命令表 commands，复用相同的名称规则而不读取运行配置。
    """
    default_aliases = default_aliases or set()
    entry = (_load_commands() if commands is None else commands).get(key)
    if not isinstance(entry, dict):
        return default_name, set(default_aliases)

    name = _normalize_command(entry.get("name")) or default_name
    raw_aliases = entry.get("aliases", default_aliases)
    if isinstance(raw_aliases, list):
        aliases = {_normalize_command(alias) for alias in raw_aliases}
        aliases.discard("")
    else:
        aliases = set(default_aliases)
    aliases.discard(name)
    return name, aliases
