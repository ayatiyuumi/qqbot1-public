"""group_settings 的配置、文件路径与数据读写。

集中放：文件路径、可调常量、群设置数据的加载与保存，
以及消息响应器使用的开关接口。后台推送通过 group_settings_access 读取同一份配置。

本插件主线：本群开关/安静命令 → 保存群设置 → 下一条消息的前置检查 → 后台清理到期安静状态。
本模块负责状态结构和读写；用户命令在 handlers.py。
内存中的记录和磁盘JSON是两层状态，保存函数把变更原子写回，不能把运行数据当源码覆盖。
"""

import time
from copy import deepcopy
from pathlib import Path

from nonebot.log import logger

from src.bot_core.group_policy import (
    OPT_IN_PLUGINS, PROTECTED_PLUGINS, SETTINGS_LOCK, is_disabled, quiet_at, valid_quiet_time,
)
from src.bot_core.json_store import JsonCollection, atomic_write_json
from src.bot_core.plugin_catalog import BUILTIN_PLUGINS, PLUGIN_ALIASES, resolve_plugin_name


# 文件路径 / 可调常量

# 群设置数据文件：{ "groups": { "group_群号": {...}, ... } }
DATA_FILE = Path(__file__).resolve().parent / "group_settings.json"

# 只核对本地插件目录及其入口是否存在，不导入插件，也不读取插件的配置/运行数据。
_PLUGINS_DIR = Path(__file__).resolve().parents[1]

# pyproject.toml 明确加载的内置插件没有本地目录，但仍需要支持本群即时开关。
# 只列出项目声明的 echo，不把任意未知名称当成外部插件放行。
_BUILTIN_PLUGINS = BUILTIN_PLUGINS

# 群设置里的旧插件名按公共映射迁移，保留此前的开关状态。
RENAMED_PLUGINS = PLUGIN_ALIASES

# 安静模式下仍然允许的插件（命令类，不受安静模式影响）
# 这些插件需要显式触发，不是自动推送，所以可以放行
QUIET_WHITELIST_PLUGINS = {
    "group_settings",  # 管理命令
    "plugin_manager",
    "whitelist",
    "ai_chat",         # 用户主动 @ 或发命令
    "image_store",     # 用户主动发命令
    "game_party",      # 用户主动发命令
    "reminders",       # 提醒是用户自己设的
    "group_knowledge", # 用户主动发命令
    # 「闭嘴」虽然不是斜杠命令，但它必须由用户引用机器人消息后主动触发。
    # 如果安静模式把它拦掉，引用消息会继续落到白名单里的 ai_chat，结果反而
    # 变成大模型回答「闭嘴」。所以它和其它主动命令一样应当始终放行。
    "shut_up",
    "fortune",
    "who_at_me",
    "antirecall",
    "follow_withdraw",
    "tarot",
    "flo_luck",
    "nbnhhsh",
    "boardgame",
    "multincm",
    "what2eat",
    "morning_news",  # 主动 /早报、/早报推送；后台定时仍自己检查安静
    "bot_info",      # 主动查延迟/人设
    "weather",       # 主动 /天气
    "oil_price",     # 主动 /油价
    "gold_price",    # 主动 /金价
    "traffic_limit", # 主动 /限行
    "group_quotes",  # 主动 /语录
    "holiday",       # 主动 /假期
    "pick_one",      # 主动 /抽人
    "today_history", # 主动 /历史上的今天
    "hot_search",    # 主动 /热搜
    "hitokoto",      # 主动 /一言
    "answer_book",   # 主动 /答案之书
    "exchange_rate", # 主动 /汇率
    "translate",     # 主动 /翻译
}

# 排查开关
_DEBUG = False


# 数据读写

# 内存中的群设置数据
_collection = JsonCollection("groups", dict)
_data: dict = {"groups": {}}


def _load() -> None:
    """迁移前先读取群配置。损坏时不覆盖，旧插件名只在有效的关闭列表中替换。"""
    global _data
    loaded = _collection.load(DATA_FILE, _data, logger)
    if loaded is _data:
        return
    _data = loaded
    changed = False
    for settings in loaded["groups"].values():
        disabled = settings.get("disabled_plugins") if isinstance(settings, dict) else None
        if not isinstance(disabled, list) or not all(isinstance(name, str) for name in disabled):
            continue
        migrated = list(dict.fromkeys(RENAMED_PLUGINS.get(name, name) for name in disabled))
        if migrated != disabled:
            settings["disabled_plugins"] = migrated
            changed = True
    if changed:
        try:
            _save()
        except OSError as exc:
            logger.warning(f"[group_settings] 旧插件名称迁移尚未写入：{type(exc).__name__}")


def _save(updated: dict | None = None) -> None:
    """候选设置先原子落盘，成功后才让消息拦截与磁盘使用同一份状态。"""
    global _data
    updated = _data if updated is None else updated
    _collection.require_writable(DATA_FILE)
    atomic_write_json(DATA_FILE, updated)
    _data = updated


def _group_key(group_id: str | int) -> str:
    """统一群标识格式：group_群号。"""
    return f"group_{group_id}"


def _ensure_group(group_id: str | int, data: dict | None = None) -> dict:
    """确保某个群的设置存在，返回该群的设置字典。"""
    key = _group_key(group_id)
    data = _data if data is None else data
    if key in data["groups"] and not isinstance(data["groups"][key], dict):
        raise ValueError("原群设置格式异常，保留原记录")
    if key not in data["groups"]:
        data["groups"][key] = {
            "disabled_plugins": [],
            "quiet_until": None,
            "quiet_hours": None,  # {"start": 23, "end": 7}
        }
    return data["groups"][key]


# 已有群时返回内部设置字典本身，没有 deepcopy 或不可变包装；这里的只读是调用约定。
# 调用方需通过 disable_plugin/enable_plugin/set_quiet 修改并保存，直接改返回字典会只改内存而漏掉落盘。
def get_group_settings(group_id: str | int) -> dict:
    """返回某个群的当前设置（只读），不存在时返回默认空设置。"""
    key = _group_key(group_id)
    settings = _data["groups"].get(key)
    if isinstance(settings, dict):
        return settings
    return {
        "disabled_plugins": [],
        "enabled_opt_in_plugins": [],
        "quiet_until": None,
        "quiet_hours": None,
    }


# 跨插件共享接口

def is_plugin_disabled(group_id: str | int, plugin_name: str) -> bool:
    """消息响应器直接检查内存中的设置，后台推送另从磁盘读取快照。"""
    return is_disabled(get_group_settings(group_id), plugin_name)


def is_quiet(group_id: str | int) -> bool:
    """群聊没有指定夜间时段时，只看临时安静截止时间。"""
    settings = get_group_settings(group_id)
    return quiet_at(time.time(), settings.get("quiet_until"), settings.get("quiet_hours") or None)


def is_quiet_blocking_plugin(group_id: str | int, plugin_name: str) -> bool:
    """安静模式仍允许用户主动触发白名单中的插件。"""
    return is_quiet(group_id) and plugin_name not in QUIET_WHITELIST_PLUGINS


# 设置操作

# 参数 plugin_name：聊天传入的插件目录名；旧名称及一个禁用前缀会规范化。
def _resolve_plugin_name(plugin_name: str) -> str | None:
    """共用名称与目录识别；本群开关额外允许项目声明的内置 echo。"""
    return resolve_plugin_name(plugin_name, _PLUGINS_DIR, builtin_plugins=_BUILTIN_PLUGINS)


def _sync_antirecall(group_id: str | int, enabled: bool) -> bool:
    """群设置先保存，防撤回名单可能另行写入失败。调用方负责说明重试方法。"""
    try:
        from src.plugins.antirecall import sync_enablelist_from_group_settings
        sync_enablelist_from_group_settings(group_id, enabled)
        return True
    except Exception as exc:
        logger.warning(f"[group_settings] 防撤回名单同步失败：{type(exc).__name__}")
        return False


def _set_plugin_enabled(group_id: str | int, plugin_name: str, *, enabled: bool) -> str:
    """按插件的默认值选择要改的名单，保存成功后才同步防撤回。"""

    name = _resolve_plugin_name(plugin_name)
    if name is None:
        return (
            f"未找到插件「{plugin_name}」。请使用真实插件目录名或已声明的内置 echo，"
            "例如 twitter_monitor、repeat_machine；可发送 /cmd 查看插件名称。"
        )
    if not enabled and name in PROTECTED_PLUGINS:
        return f"{name} 是管理插件，不能关闭。"

    updated = deepcopy(_data)
    cfg = _ensure_group(group_id, updated)
    opt_in = name in OPT_IN_PLUGINS
    # 普通插件记录“关了谁”，可选插件记录“开了谁”。
    key = "enabled_opt_in_plugins" if opt_in else "disabled_plugins"
    names = cfg.setdefault(key, [])
    if not isinstance(names, list) or not all(isinstance(item, str) for item in names):
        raise ValueError("群插件名单格式异常，保留原记录")
    should_list = enabled if opt_in else not enabled
    changed = (name in names) != should_list
    action = "开启" if enabled else "关闭"
    if changed:
        if should_list:
            names.append(name)
        else:
            cfg[key] = [item for item in names if item != name]
        _save(updated)

    # 用户重发原命令时也能修复另一份名单，无须先反向切换插件。
    if name == "antirecall" and not _sync_antirecall(group_id, enabled):
        return (f"本群已设置为{action}防撤回，但防撤回名单同步失败。"
                "请检查插件和名单文件，修复后重发同一条命令。")
    if not changed:
        return f"{name} 在本群已经是{action}状态。"
    return f"已在本群{action}「{name}」，立即生效。"


def disable_plugin(group_id: str | int, plugin_name: str) -> str:
    """禁用一个插件，返回结果说明。"""
    with SETTINGS_LOCK:
        return _set_plugin_enabled(group_id, plugin_name, enabled=False)


def enable_plugin(group_id: str | int, plugin_name: str) -> str:
    """启用一个插件，返回结果说明。"""
    with SETTINGS_LOCK:
        return _set_plugin_enabled(group_id, plugin_name, enabled=True)


# 修改本群临时/夜间安静配置并保存；按允许插件名单拦截，而不是所有斜杠命令一概放行。
def set_quiet(group_id: str | int, duration_seconds: int | None, quiet_hours: dict | None = None) -> str:
    """设置安静模式，返回结果说明。

    duration_seconds: 安静时长（秒），None 表示取消安静。
    quiet_hours: 夜间安静时段，如 {"start": 23, "end": 7}，None 表示不设置。
    """
    with SETTINGS_LOCK:
        updated = deepcopy(_data)
        cfg = _ensure_group(group_id, updated)

        if duration_seconds is not None:
            cfg["quiet_until"] = time.time() + duration_seconds
            hours = duration_seconds // 3600
            minutes = (duration_seconds % 3600) // 60
            seconds = duration_seconds % 60
            # 秒级和组合时长照实反馈，90秒不能显示为1分钟，更不能把30秒说成0分钟。
            duration_parts = []
            if hours:
                duration_parts.append(f"{hours}小时")
            if minutes:
                duration_parts.append(f"{minutes}分钟")
            if seconds:
                duration_parts.append(f"{seconds}秒")
            dur_str = "".join(duration_parts) or "0秒"
            _save(updated)
            extra = "原有每日下播时段继续生效。" if cfg.get("quiet_hours") else ""
            return f"已下播，持续 {dur_str}。期间非必要的自动消息和推送将暂停。{extra}"
        elif quiet_hours is not None:
            cfg["quiet_hours"] = quiet_hours
            cfg["quiet_until"] = None
            _save(updated)
            return (
                f"已设置夜间下播：{quiet_hours['start']:02d}:00 - {quiet_hours['end']:02d}:00。"
                f"期间非必要的自动消息和推送将暂停。"
            )
        else:
            cfg["quiet_until"] = None
            cfg["quiet_hours"] = None
            _save(updated)
            return "已开播，已恢复正常自动消息和推送。"



def expire_quiet(now: float) -> None:
    """清理过期的临时安静时段，保留每日设置与异常值供维护者核对。"""
    with SETTINGS_LOCK:
        expired = [
            key for key, settings in _data["groups"].items()
            if isinstance(settings, dict) and valid_quiet_time(settings.get("quiet_until"))
            and settings["quiet_until"] <= now
        ]
        if not expired:
            return
        updated = deepcopy(_data)
        for key in expired:
            updated["groups"][key]["quiet_until"] = None
        _save(updated)
        if _DEBUG:
            logger.info(f"[group_settings] 已清理 {len(expired)} 个过期安静时段")


# 模块加载时自动读回数据。
_load()
