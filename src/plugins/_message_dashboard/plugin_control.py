"""监控台的本地插件目录适配层：列表、保护范围和全局目录开关。

目录识别和改名由 bot_core.plugin_catalog 处理，本模块只补监控台的数据格式和提示。
Web 路由继续负责访问验证、HTTP 状态码与本群即时设置，不在此处注册接口。
"""

from pathlib import Path

from src.bot_core.plugin_catalog import (
    PLUGINS_DIR,
    canonical_plugin_name,
    iter_plugin_dirs,
    set_plugin_directory_enabled,
)
from src.command_catalog import plugin_label


# 保持监控台原有保护范围；QQ 总开关只保护自身，两种入口的策略不能混用。
PROTECTED_PLUGINS = frozenset({"message_dashboard", "plugin_manager", "group_settings", "whitelist"})


def list_plugins(plugins_dir: Path | None = None) -> list[dict]:
    """给浏览器准备目录状态；不包含插件配置或当前进程加载结果。"""
    plugins_dir = PLUGINS_DIR if plugins_dir is None else plugins_dir
    return [
        {"name": plugin.name, "label": plugin_label(plugin.name), "enabled": plugin.enabled,
         "protected": plugin.name in PROTECTED_PLUGINS}
        for plugin in iter_plugin_dirs(plugins_dir)
    ]


def set_global_plugin(plugin_name: str, enabled: bool, plugins_dir: Path | None = None) -> dict:
    """转换共用开关的结果，保留监控台已有 JSON 字段与状态提示。"""
    plugins_dir = PLUGINS_DIR if plugins_dir is None else plugins_dir
    name = canonical_plugin_name(plugin_name)
    if name in PROTECTED_PLUGINS:
        raise ValueError(f"「{name}」是管理/监控插件，不能从控制台关闭。")
    changed = set_plugin_directory_enabled(name, enabled, plugins_dir, protected=PROTECTED_PLUGINS)
    state = "开启" if enabled else "关闭"
    if not changed:
        return {"changed": False, "message": f"「{name}」原本就是{state}状态。"}
    return {"changed": True, "message": f"已{state}「{name}」，重启 Bot 后生效。"}
