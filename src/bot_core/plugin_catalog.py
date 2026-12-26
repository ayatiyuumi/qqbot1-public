"""本地插件目录的共用目录表：名称、发现、下次加载状态与目录开关。

QQ 管理命令、监控台、群设置和离线文档检查共用这些函数。
本模块只依赖标准库，不导入业务插件、读取插件配置或注册响应器。
目录开启只表示下次启动可以被扫描，当前进程是否加载成功仍要查 NoneBot。
"""

from __future__ import annotations

import re
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path
from threading import RLock


PLUGINS_DIR = Path(__file__).resolve().parents[1] / "plugins"

# 历史名称只在使用时转换，不为兼容旧名重新创建目录。
PLUGIN_ALIASES = {"oopz_voice_push": "oopz_monitor"}

# 内置 echo 没有本地目录。群开关允许它，目录改名开关只操作本地插件。
BUILTIN_PLUGINS = frozenset({"echo"})

# 插件名是一层目录的名字，不是磁盘路径；与监控台请求字段使用同一范围。
_PLUGIN_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}\Z")

# QQ 命令和 Web 请求可能同时改名，共用锁让检查和改名在同一步完成。
# 只串行很短的目录操作，不覆盖网络请求或整个命令处理过程。
_DIRECTORY_LOCK = RLock()


@dataclass(frozen=True)
class PluginDirectory:
    """一个真实的本地插件目录；enabled 不代表当前进程的加载结果。"""

    name: str
    path: Path
    enabled: bool


def canonical_plugin_name(name: str) -> str:
    """去掉首尾空白、一个禁用前缀及历史名称；无效目录名抛出 ValueError。"""
    name = name.strip().removeprefix("_")
    if not _PLUGIN_NAME.fullmatch(name):
        raise ValueError("插件名只能是字母开头的目录名，不能包含路径或多个禁用前缀。")
    return PLUGIN_ALIASES.get(name, name)


def iter_plugin_dirs(plugins_dir: Path = PLUGINS_DIR) -> tuple[PluginDirectory, ...]:
    """只扫描 plugins 的第一层；无入口的辅助目录不计入插件，不递归读数据。"""
    with _DIRECTORY_LOCK:
        result = []
        for folder in sorted(plugins_dir.iterdir(), key=lambda path: path.name.lower()):
            if not folder.is_dir() or not (folder / "__init__.py").is_file():
                continue
            # 目录身份以实际名字为准；旧名称映射只用于输入和历史设置。
            name = folder.name.removeprefix("_")
            if not _PLUGIN_NAME.fullmatch(name):
                continue
            result.append(PluginDirectory(name, folder, not folder.name.startswith("_")))
        return tuple(result)


def _entry_enabled(name: str, plugins_dir: Path) -> bool | None:
    """入口文件存在就能确认目录存在。和改名操作共用锁，避免刚好读到切换中间。"""
    with _DIRECTORY_LOCK:
        if (plugins_dir / name / "__init__.py").is_file():
            return True
        if (plugins_dir / f"_{name}" / "__init__.py").is_file():
            return False
    return None


def resolve_plugin_name(name: str, plugins_dir: Path = PLUGINS_DIR,
                        *, builtin_plugins: Collection[str] = ()) -> str | None:
    """找到输入对应的真实插件；调用方显式决定是否接受内置插件。"""
    try:
        name = canonical_plugin_name(name)
    except ValueError:
        return None
    if name in builtin_plugins:
        return name
    return name if _entry_enabled(name, plugins_dir) is not None else None


def plugin_directory_enabled(name: str, plugins_dir: Path = PLUGINS_DIR) -> bool | None:
    """返回本地目录开关；None 表示无本地插件，交给内置/外部插件调用方处理。"""
    try:
        name = canonical_plugin_name(name)
    except ValueError:
        return None
    return _entry_enabled(name, plugins_dir)


def set_plugin_directory_enabled(name: str, enabled: bool, plugins_dir: Path = PLUGINS_DIR,
                                 *, protected: Collection[str] = ()) -> bool:
    """切换目录开关并返回是否改名；不加载、卸载或终止插件。

    无效/受保护/状态冲突的输入抛 ValueError，未安装抛 LookupError，
    文件占用等磁盘错误保留 OSError，由 QQ 或 Web 入口转换成各自的提示。
    """
    name = canonical_plugin_name(name)
    if name in protected:
        raise ValueError(f"「{name}」是受保护插件，不能修改目录开关。")
    with _DIRECTORY_LOCK:
        on_dir, off_dir = plugins_dir / name, plugins_dir / f"_{name}"
        if on_dir.exists() and off_dir.exists():
            raise ValueError(f"「{name}」的开启和关闭目录同时存在，请先检查目录冲突。")
        source, target = (off_dir, on_dir) if enabled else (on_dir, off_dir)
        if target.is_dir() and (target / "__init__.py").is_file():
            return False
        if not source.is_dir() or not (source / "__init__.py").is_file():
            raise LookupError(f"未找到插件「{name}」。")
        # 不覆盖同名辅助目录、普通文件或失效的目录链接。
        if target.exists() or target.is_symlink():
            raise FileExistsError(f"插件「{name}」的目标目录已被占用。")
        # Windows 目录链接也要核对最终位置；只能移动当前插件根目录下的一层目录。
        if source.resolve().parent != plugins_dir.resolve():
            raise ValueError(f"插件「{name}」的实际路径不在本地插件目录内。")
        source.rename(target)
        return True
