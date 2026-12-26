"""离线核对命令清单与实际注册。只读源码和公开命令名，不加载业务插件。

离线核对命令注册与共享清单。inspect_registrations 读Python语法树，不导入业务插件；check_catalog 比较名称/别名/管理员角色。
"""

from __future__ import annotations

import argparse
import ast
import json
from pathlib import Path
import sys

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))

from src.command_catalog import PLUGINS, PluginHelp
from src.bot_core.plugin_catalog import iter_plugin_dirs
from src.community_plugins import COMMUNITY_MODULES
from src.command_registry import command_spec


# /人设 同时注册普通查看和按群号分流的管理路由。清单用参数区分这两个入口。
_GROUP_PERSONA = ("ai_chat", "人设 群号")
_SYSTEM_DEBUG = ("ai_chat", "debug")
_HIDDEN_EXPORT = ("ai_chat", "_xport")


def _export_names(tree: ast.Module) -> dict[str, ast.expr]:
    """只解析私聊导出模块内的两个命令常量，不执行模块代码。"""
    return {
        target.id: node.value
        for node in tree.body if isinstance(node, ast.Assign)
        for target in node.targets if isinstance(target, ast.Name) and target.id in {"_CMD", "_ALIASES"}
    }


def _literal(node: ast.expr, constants: dict[str, ast.expr]):
    if isinstance(node, ast.Name):
        node = constants.get(node.id, node)
    return ast.literal_eval(node)


_CONFIGURABLE = {"_CLEAR_PERSONAL_COMMAND": "{clear}", "_ADMIN_MENU_COMMAND": "{admin}"}


def _registration(call: ast.Call, plugin: str, constants: dict) -> tuple[str, set[str] | None, str] | None:
    """只读取字面量和明确允许的常量，运行时模型入口由调用方单独传入。"""
    if not call.args:
        raise ValueError("缺少注册名称")
    first = call.args[0]
    if plugin == "ai_chat" and isinstance(first, ast.Name):
        if first.id == "_cmd":
            return None
        if first.id in _CONFIGURABLE:
            return _CONFIGURABLE[first.id], None, ""
    try:
        key = _literal(first, constants)
    except (ValueError, TypeError):
        raise ValueError("未处理的动态入口") from None
    if not isinstance(key, str) or not key.strip():
        raise ValueError("注册名称必须是非空字符串")
    try:
        if call.func.id == "register_admin_route":
            role = ast.literal_eval(call.args[1])
            if not isinstance(role, str) or not role.strip():
                raise ValueError
            if plugin == "ai_chat" and key == "人设":
                key = _GROUP_PERSONA[1]
            return key, set(), role
        aliases = next((_literal(kw.value, constants) for kw in call.keywords if kw.arg == "aliases"), ())
        if not isinstance(aliases, (tuple, list, set)) or not all(isinstance(n, str) and n.strip() for n in aliases):
            raise ValueError
        return key, set(aliases), ""
    except (ValueError, TypeError, IndexError):
        raise ValueError("无法核对别名/角色") from None


def _inspect_file(root: Path, path: Path, plugin: str, commands: dict, errors: list[str]) -> None:
    tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
    private_export = plugin == "ai_chat" and path.name == "chat_export.py"
    constants = _export_names(tree) if private_export else {}
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Name):
            continue
        if call.func.id not in {"on_command", "register_admin_route"}:
            continue
        location = f"{path.relative_to(root)}:{call.lineno}"
        try:
            registration = _registration(call, plugin, constants)
        except ValueError as exc:
            errors.append(f"{location} {exc}")
            continue
        if registration is None:
            continue
        key, aliases, role = registration
        if (plugin, key) == _HIDDEN_EXPORT and not private_export:
            errors.append(f"{location} 私聊导出命令只能在专用模块注册")
        if (plugin, key) == _SYSTEM_DEBUG and path != root / "src/bot_core/debug_commands.py":
            errors.append(f"{location} 全局调试命令必须在公共模块注册")
        if key in commands:
            errors.append(f"{location} 重复入口 {key}")
        commands[key] = (aliases, role)


def inspect_registrations(root: Path = PROJECT) -> tuple[dict, list[str]]:
    """只解析插件顶层源码和全局调试命令，不导入业务插件或读取模型列表。"""
    found = {}
    errors = []
    debug_commands = root / "src/bot_core/debug_commands.py"
    for local in iter_plugin_dirs(root / "src/plugins"):
        commands = found.setdefault(local.name, {})
        paths = sorted(local.path.glob("*.py"))
        if local.name == "ai_chat" and debug_commands.is_file():
            paths.append(debug_commands)
        for path in paths:
            _inspect_file(root, path, local.name, commands, errors)
    return found, errors


# NoneBot 的主命令、别名和管理路由根名共用同一前缀表，不能只逐插件核对。
# 禁用目录仍要核对文档，但它们没有运行入口，不参与当前重名检查。
# 社区包与 echo 从共用清单取名，不遍历已安装依赖；模型名由调用方显式提供。
def _configured_commands(root: Path, errors: list[str]) -> dict:
    names_file = root / "src/command_names.json"
    try:
        public_names = json.loads(names_file.read_text(encoding="utf-8-sig")) if names_file.exists() else {}
    except (OSError, ValueError):
        public_names = {}
        errors.append("公开命令名 command_names.json 无法解析")
    if not isinstance(public_names, dict):
        public_names = {}
        errors.append("公开命令名 command_names.json 必须是对象")
    return {
        "{clear}": command_spec("ai_chat.clear_personal", "clrm", commands=public_names),
        "{admin}": command_spec("admin.root", "adm", commands=public_names),
    }


def _local_names(found: dict, active: set[str], configurable: dict) -> tuple[dict, dict]:
    owners: dict[str, set[str]] = {}
    routes: dict[str, set[str]] = {}
    for plugin, commands in found.items():
        for key, (aliases, role) in commands.items():
            if plugin not in active and (plugin, key) != _SYSTEM_DEBUG:
                continue
            owner = f"{plugin}/{key}"
            if role:
                # 多条子路由共享管理根名是正常情况；重复完整路由会覆盖业务。
                path = "人设" if (plugin, key) == _GROUP_PERSONA else " ".join(key.lower().split())
                routes.setdefault(path, set()).add(owner)
                root_name = path.split()[0]
                owners.setdefault(root_name, set()).add(f"管理根/{root_name}")
            else:
                name, resolved_aliases = configurable.get(key, (key, aliases or set()))
                for spelling in {name, *resolved_aliases}:
                    owners.setdefault(spelling, set()).add(owner)
    return owners, routes


def _add_external_names(owners: dict, found: dict, active: set[str]) -> None:
    for plugin in PLUGINS:
        if plugin.name != "echo" and (not plugin.external or plugin.name not in active):
            continue
        for command in plugin.commands:
            # 社区包的角色命令仍会注册斜杠指令，仅排除走项目管理路由的入口。
            if command.plain or (command.role and not command.needs_whitelist):
                continue
            if command.key not in found.get(plugin.name, {}):
                for spelling in {command.key, *command.aliases}:
                    owners.setdefault(spelling, set()).add(f"{plugin.name}/{command.key}")


def _name_conflicts(owners: dict, routes: dict) -> list[str]:
    errors = []
    shared_roots = {
        "clrm": {"ai_chat/{clear}", "管理根/clrm"},
        "人设": {"ai_chat/人设", "管理根/人设"},
        "聊天模型": {"ai_chat/聊天模型", "管理根/聊天模型"},
    }
    for name, registrations in sorted(owners.items()):
        if len(registrations) < 2:
            continue
        if registrations == shared_roots.get(name):
            continue
        errors.append(f"命令名冲突 /{name}：{'、'.join(sorted(registrations))}")
    for path, registrations in sorted(routes.items()):
        if len(registrations) > 1:
            errors.append(f"管理路由冲突 /{path}：{'、'.join(sorted(registrations))}")
    return errors


def check_name_collisions(found: dict, root: Path = PROJECT, *, model_commands=()) -> list[str]:
    """核对当前启用入口的重名，允许已知的普通入口和管理入口共享根名。"""
    active = {plugin.name for plugin in iter_plugin_dirs(root / "src/plugins") if plugin.enabled}
    errors = []
    owners, routes = _local_names(found, active, _configured_commands(root, errors))
    _add_external_names(owners, found, active)
    if "ai_chat" in active:
        for index, name in enumerate(model_commands, 1):
            if not isinstance(name, str) or not name or name.startswith("/") or any(c.isspace() for c in name):
                errors.append(f"第 {index} 个模型命令名无效；请提供不含斜杠或空白的名称")
                continue
            owners.setdefault(name, set()).add(f"ai_chat/模型命令#{index}")
    return errors + _name_conflicts(owners, routes)


def _compare_plugin(description: PluginHelp, commands: dict) -> list[str]:
    plugin = description.name
    errors = []
    described = {command.key: command for command in description.commands}
    if len(described) != len(description.commands):
        errors.append(f"{plugin} 清单中存在重复入口")
    for key, _ in description.command_notes:
        if key not in described:
            errors.append(f"{plugin} 使用说明引用了不存在的入口：{key}")
    for key in sorted(commands.keys() - described.keys()):
        if (plugin, key) != _HIDDEN_EXPORT:
            errors.append(f"{plugin} 清单遗漏入口：{key}")
    # 社区入口在已安装包中注册，使用独立加载检查核对；此脚本不扫描依赖目录。
    if description.external:
        if plugin not in COMMUNITY_MODULES:
            errors.append(f"{plugin} 没有社区包映射")
    else:
        for key in sorted(described.keys() - commands.keys()):
            errors.append(f"{plugin} 清单存在未注册入口：{key}")
    for key in commands.keys() & described.keys():
        aliases, role = commands[key]
        command = described[key]
        if (plugin, key) == _HIDDEN_EXPORT:
            errors.append(f"{plugin} 私聊导出入口不应出现在公开清单")
        if aliases is not None and aliases != set(command.aliases):
            errors.append(f"{plugin}/{key} 别名不一致：源码 {sorted(aliases)}，清单 {sorted(command.aliases)}")
        if command.handler_admin:
            # on_command 没有角色参数，权限由处理器内部校验。别名仍按普通注册核对。
            if role or command.role != "ai_memory":
                errors.append(f"{plugin}/{key} 处理器鉴权与管理路由或角色不一致")
        elif role != command.role:
            errors.append(f"{plugin}/{key} 角色不一致：源码 {role}，清单 {command.role}")
    return errors


def _catalog_problems(found: dict, root: Path, model_commands) -> list[str]:
    errors = []
    catalog = {plugin.name: plugin for plugin in PLUGINS if plugin.name != "echo"}
    for missing in sorted(found.keys() - catalog.keys()):
        errors.append(f"缺少插件说明：{missing}")
    for missing in sorted(catalog.keys() - found.keys()):
        errors.append(f"清单中插件没有源码：{missing}")
    for plugin in sorted(found.keys() & catalog.keys()):
        errors.extend(_compare_plugin(catalog[plugin], found[plugin]))
    # 内置 echo 的来源也要明确；这里只检查加载声明，不扫描已安装依赖。
    if '"echo"' not in (root / "pyproject.toml").read_text(encoding="utf-8"):
        errors.append("内置 echo 没有加载声明")
    errors.extend(check_name_collisions(found, root, model_commands=model_commands))
    return errors


def check_catalog(root: Path = PROJECT, *, model_commands=()) -> list[str]:
    found, errors = inspect_registrations(root)
    return errors + _catalog_problems(found, root, model_commands)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-command", action="append", default=[], metavar="NAME",
                        help="额外核对一个公开模型命令名，可重复；不会读取 models.json")
    args = parser.parse_args()
    found, problems = inspect_registrations()
    problems.extend(_catalog_problems(found, PROJECT, args.model_command))
    if problems:
        print("\n".join(problems))
        raise SystemExit(1)
    ordinary = sum(not role for commands in found.values() for _, role in commands.values())
    admin = sum(bool(role) for commands in found.values() for _, role in commands.values())
    aliases = sum(len(names or ()) for commands in found.values() for names, _ in commands.values())
    print(f"命令清单核对通过：{len(found)} 个本地目录，{ordinary} 个本地普通入口，{admin} 个管理员路由，{aliases} 个本地固定别名；社区包入口另运行 check_community_plugins.py --check-search。")
    print("已核对启用入口的跨插件主名、别名、管理根名与公开改名配置；模型名仅核对 --model-command 显式提供项。")
