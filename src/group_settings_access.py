"""群设置共用小工具：只读文件、不加载任何插件。

给「后台推送类插件」（steam_monitor / twitter_monitor / bilibili_monitor /
oopz_monitor / reminders 等）在发送前检查「目标群是否处于安静模式 /
是否禁用了本插件」用。它们都是后台任务，不走 run_preprocessor（那个只拦
消息事件），所以必须自己主动查。

放在 plugins 目录外（和 command_access.py 同级），只依赖标准库，读
group_settings 插件写盘的 group_settings.json，避免直接 import 插件带来的
循环依赖 / 加载顺序问题。
"""

import time
from pathlib import Path

from src.bot_core.group_policy import PROTECTED_PLUGINS, is_disabled, quiet_at
from src.bot_core.json_store import load_json


# 路径

# 本文件在 qqbot1/src/ 下，插件目录是它的兄弟 qqbot1/src/plugins/。
_PLUGINS_DIR = Path(__file__).resolve().parent / "plugins"

# group_settings 插件的数据文件（它每改一次设置都会原子写盘到这里）。
_SETTINGS_FILE = _PLUGINS_DIR / "group_settings" / "group_settings.json"


# 读数据

def _load_groups() -> dict:
    """读 group_settings.json 里的 groups 字典；读不到/损坏返回空字典。"""
    try:
        data = load_json(_SETTINGS_FILE)
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    groups = data.get("groups") or {}
    return groups if isinstance(groups, dict) else {}


def _group_settings(group_id: object) -> dict:
    """返回某个群的设置字典（不存在则返回空字典）。"""
    groups = _load_groups()
    settings = groups.get(f"group_{group_id}", {})
    # 总表是字典不代表每个群的记录也一定是字典；损坏记录沿用无设置的容错。
    return settings if isinstance(settings, dict) else {}


# 对外接口

# 参数 plugin_name：插件的逻辑名称，用于定位权限、开关或观测记录。
def is_plugin_disabled(group_id: object, plugin_name: str) -> bool:
    """检查某个插件在指定群是否被禁用（后台推送前调用）。

    返回 True = 该群禁用了这个插件，应跳过推送。
    """
    if plugin_name in PROTECTED_PLUGINS:
        return False
    return is_disabled(_group_settings(group_id), plugin_name)


# 先看带到期时间的临时安静，再看按小时循环的夜间区间；任一命中即可返回 True。
# 跨午夜区间如 23→7 使用两侧判断；普通区间如 10→12 使用左闭右开判断。
# 这里和群消息检查统一使用 UTC+8，不依赖部署机器的本地时区。
def is_quiet(group_id: object) -> bool:
    """检查指定群是否处于安静模式（后台推送前调用）。

    返回 True = 该群安静中，应跳过非必要的自动推送。
    安静 = 设了截止时间还没到，或当前时间落在夜间安静时段内。
    """
    return _settings_are_quiet(_group_settings(group_id))


def _settings_are_quiet(settings: dict) -> bool:
    return quiet_at(time.time(), settings.get("quiet_until"), settings.get("quiet_hours"))


# 后台任务不经过消息响应器前置检查，发送到每个群前需调用这个只读函数。
# True 表示安静或本插件被禁用；是否标记跳过、更新基线或重试由投递队列决定。
def should_skip_push(group_id: object, plugin_name: str) -> bool:
    """一次打包两个检查：安静 或 被禁用 都返回 True（表示跳过推送）。

    这是给后台推送插件最省事的一个入口：
        if should_skip_push(gid, "steam_monitor"):
            continue
    """
    # 每个目标群只读一次文件，避免重复解析整张群设置表；安静与禁用判断
    # 也使用同一份快照，文件恰好被原子替换时不会混用新旧两份设置。
    settings = _group_settings(group_id)
    return _settings_are_quiet(settings) or is_disabled(settings, plugin_name)


def push_group_label(group_id: object, plugin_name: str) -> str:
    """订阅列表里给已关闭本插件的群加上「本群已关」。安静时段不标。"""
    text = str(group_id)
    if not text.isdigit():
        return text
    if is_plugin_disabled(group_id, plugin_name):
        return f"{text}（本群已关）"
    return text
