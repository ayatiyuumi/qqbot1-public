"""群消息与后台推送共用的判断规则。只处理传入的设置，不读文件或注册插件。"""

from datetime import datetime, timezone
from threading import RLock

from .beijing_time import BEIJING

# 管理面板在线程池写入，QQ 命令在事件循环写入。锁必须包住读、改、存整个过程。
# 防撤回还会从名单命令反向同步群设置，因此用允许同一线程重入的锁。
SETTINGS_LOCK = RLock()
MAX_QUIET_TIME = datetime.max.replace(tzinfo=timezone.utc).timestamp()

PROTECTED_PLUGINS = frozenset({"group_settings", "plugin_manager", "whitelist"})
OPT_IN_PLUGINS = frozenset({"antirecall"})


def is_disabled(settings: dict, plugin_name: str) -> bool:
    """默认关闭的插件只认明确的开启列表，损坏的字符串不能当成授权。"""
    if plugin_name in PROTECTED_PLUGINS:
        return False
    if plugin_name in OPT_IN_PLUGINS:
        enabled = settings.get("enabled_opt_in_plugins")
        return not isinstance(enabled, list) or plugin_name not in enabled
    disabled = settings.get("disabled_plugins")
    return isinstance(disabled, list) and plugin_name in disabled


def valid_quiet_time(value: object) -> bool:
    return type(value) in (int, float) and 0 <= value < MAX_QUIET_TIME


def quiet_at(now: float, until: object, hours: object) -> bool:
    """临时安静和每日时段任一生效即可。北京时间含开始小时，不含结束小时。"""
    if valid_quiet_time(until) and now < until:
        return True
    if not isinstance(hours, dict):
        return False
    try:
        start = int(hours.get("start", 23))
        end = int(hours.get("end", 7))
    except (TypeError, ValueError, OverflowError):
        start, end = 23, 7

    hour = datetime.fromtimestamp(now, tz=BEIJING).hour
    if start > end:  # 跨午夜，例如 23 点到次日 7 点。
        return hour >= start or hour < end
    return start <= hour < end
