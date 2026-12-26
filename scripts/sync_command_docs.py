"""从公开命令清单同步 README 与完整参考；--check 只核对，不写文件。

从 src/command_catalog.py 同步插件标题、主文档插件链接、标记小节与命令参考。outputs 准备结果，sync 决定写入或仅用 --check 核对；不要手工改生成标记中的内容。
"""

from __future__ import annotations

import argparse
from pathlib import Path
import re
import sys

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))

from src.command_catalog import PLUGINS, PluginHelp, plugin_label
from src.bot_core.plugin_catalog import iter_plugin_dirs

START = "<!-- command-catalog:start -->"
END = "<!-- command-catalog:end -->"


def cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", "<br>")


def _command_rows(plugin: PluginHelp) -> list[str]:
    lines = []
    lines.extend(["| 主命令与参数 | 功能 | 别名（参数相同） | 使用条件 |", "|---|---|---|---|"])
    for command in plugin.commands:
        aliases = "、".join(f"`{command.prefix}{alias}`" for alias in command.aliases) or "—"
        if command.key == "{clear}":
            aliases = "随 `command_names.json` 配置"
        if command.key == "{admin}":
            aliases = "菜单名称随 `command_names.json` 配置"
        permission = command.permission_label(plugin=plugin.name)
        for i, (syntax, description) in enumerate(command.forms):
            syntax = syntax.format(admin="adm", clear="clrm")
            lines.append(f"| {cell('`' + command.prefix + syntax + '`')} | {cell(description)} | {aliases if i == 0 else '同上'} | {permission} |")
    if plugin.name == "ai_chat":
        lines.append("| `/<已配置模型命令> 消息` | 用指定模型独立回答本条消息；可直接附图 | — | `ai_chat` 普通命令白名单 |")
    lines.append("")
    return lines


def plugin_section(plugin: PluginHelp, *, disabled: bool = False) -> str:
    """生成公开用法；可改名入口写默认值，真实名称以运行中 /cmd 为准。"""
    lines = ["## 命令与触发", "", "本节由 `src/command_catalog.py` 生成。运行中 `/cmd " + plugin.name + "` 显示自己可用的普通入口；`/adm cmd " + plugin.name + "` 显示自己有角色权限的管理入口。菜单默认渲染为分页图片，末尾加 `文字` 可复制命令。`[参数]` 可省略，`a|b` 表示择一。", ""]
    if disabled:
        lines.extend(["> 当前目录以 `_` 开头，命令不会加载。通过全局插件管理开启后手动重启。", ""])
    if plugin.commands or plugin.name == "ai_chat":
        lines.extend(_command_rows(plugin))
    else:
        lines.extend(["本插件没有 QQ 斜杠命令。", ""])
    if plugin.events:
        lines.extend(["触发或后台行为：", "", *("- " + event for event in plugin.events), ""])
    notes = plugin.notes_for()
    if notes:
        lines.extend(["使用说明：", "", *("- " + note for note in notes), ""])
    if any(command.role or command.key == "{clear}" for command in plugin.commands):
        lines.extend(["实际管理命令直接发送，不带 `/adm` 前缀，内部仍按角色校验。`/adm cmd` 仅查看管理菜单，不执行管理操作；普通命令白名单与管理员角色独立。群开关和安静模式仍可能暂停响应。", ""])
    return "\n".join(lines).rstrip()


def _replace_block(text: str, block: str) -> str | None:
    """第一次生成时没有标记。残缺或重复的标记不能确定边界，保留手写内容。"""
    if START not in text and END not in text:
        return None
    if text.count(START) != 1 or text.count(END) != 1 or text.index(START) > text.index(END):
        raise ValueError("命令文档标记不完整、重复或位置错误")
    return text[:text.index(START)] + block + text[text.index(END) + len(END):]


# 只替换 start/end 标记之间的生成区块，其它手写配置和排错说明原样保留。
# 标记缺失时按脚本规则补区块，不能把整份 README 重新生成覆盖。
def replace_section(text: str, section: str) -> str:
    """只更新命令小节，保留配置、依赖、排错和详细示例。"""
    block = START + "\n" + section + "\n" + END
    updated = _replace_block(text, block)
    if updated is not None:
        return updated
    # 第一轮迁移：替换已有普通命令表；自然语言/详细用法独立小节保留。
    match = re.search(r"(?m)^## (?:命令(?:[^\n]*)|搜索命令[^\n]*)\n", text)
    if match:
        end = re.search(r"(?m)^## ", text[match.end():])
        stop = match.end() + end.start() if end else len(text)
        return text[:match.start()] + block + "\n\n" + text[stop:]
    first = re.search(r"(?m)^## ", text)
    if first:
        return text[:first.start()].rstrip() + "\n\n" + block + "\n\n" + text[first.start():]
    return text.rstrip() + "\n\n" + block + "\n"


def _plugin_readme(text: str, plugin: PluginHelp, section: str) -> str:
    """只改开头的一级标题与命令区。保留前置禁用提示和正文代码块里的 # 注释。"""
    heading = "# " + plugin_label(plugin.name)
    text, count = re.subn(r"\A(\ufeff?(?:(?:>[^\n]*)?\n)*)# [^\n]+",
                          lambda match: match[1] + heading, text, count=1)
    if not count:
        raise ValueError(f"{plugin.name} 的 README 缺少开头的一级标题")
    return replace_section(text, section)


def _plugin_links(text: str) -> str:
    """同步主文档中的插件名链接。保留手写的功能说明链接和目录状态。"""
    def rename(match: re.Match) -> str:
        label, path, directory = match.groups()
        name = directory.removeprefix("_")
        status = "（当前禁用）" if label.endswith("（当前禁用）") else ""
        previous = label.removesuffix(status)
        if previous not in (name, directory) and not previous.endswith(f"（{name}）"):
            return match[0]
        return f"[{plugin_label(name)}]({path}){status}"

    return re.sub(r"\[([^\]\n]+)\]\((src/plugins/(_?[a-zA-Z][a-zA-Z0-9_]*)/README\.md)\)", rename, text)


def _overview_row(plugin: PluginHelp, directory: Path | None) -> str:
    link = f"src/plugins/{directory.name}/README.md" if directory else "pyproject.toml"
    defaults = {"{clear}": "clrm me", "{admin}": "adm cmd"}
    names = [f"`{cmd.prefix}{cmd.forms[0][0] if cmd.plain else defaults.get(cmd.key, cmd.key)}`" for cmd in plugin.commands]
    if plugin.name == "ai_chat":
        names.insert(0, "配置的模型命令")
    if directory and directory.name.startswith("_"):
        names.append("当前关闭，开启后重启")
    return f"| [{plugin_label(plugin.name)}]({link}) | {'、'.join(names) if names else '无 QQ 命令；自动事件、后台服务或网页入口'} |"


def _overview_text(text: str, overview: list[str]) -> str:
    block = START + "\n" + "\n".join(overview) + "\n" + END
    updated = _replace_block(text, block)
    if updated is not None:
        return updated
    match = re.search(r"(?m)^### 常用命令速查表\n", text)
    if not match:
        raise ValueError("主 README 缺少命令速查表标题")
    end = re.search(r"(?m)^### ", text[match.end():])
    stop = match.end() + end.start() if end else len(text)
    return text[:match.start()] + block + "\n\n" + text[stop:]


def outputs(root: Path = PROJECT) -> dict[Path, str]:
    """每个插件只渲染一次，插件文档、完整参考、速查表共同使用同一批目录信息。"""
    directories = {plugin.name: plugin for plugin in iter_plugin_dirs(root / "src/plugins")}
    result = {}
    reference = ["# 完整命令与触发参考", "", f"覆盖 {len(directories)} 个本地插件及内置 echo；由公开命令清单自动生成。目录启用不保证实际加载成功，外部接口是否可用请结合运行日志。", "", "运行中 `/cmd` 只显示自己有普通命令白名单权限的入口与已启用的自动功能；`/cmd image_store`、`/cmd twitter` 查单项。`/adm cmd` 只显示自己已获角色权限的管理命令；`/adm cmd twitter` 查对应管理入口。`/help` 显示分类卡片；`/cmd` 与 `/adm cmd` 显示分类目录，指定分类查看插件导航，指定插件展开帮助卡片与参数表格。`/cmd 图片` 查分类，`/cmd 全部` 展开完整普通入口。这三个菜单默认发送分页图片，末尾加 `文字` 可得到可复制的文字版；出图或图片发送失败时回退文字。本文完整列出所有入口，方便离线维护。", "", "管理命令直接使用业务名称，不带 `/adm` 前缀，内部按 `ai_memory`、`subscriptions`、`plugin_manager`、`group_settings` 角色分别授权。`/adm cmd` 只查询菜单，不执行管理操作。自然语言及自动事件不受斜杠命令白名单限制，仍受各插件自身条件、群开关和安静模式影响。", "", "| 插件 ID | 显示名 | 当前目录状态 | 普通入口数 | 管理路由数 |", "|---|---|---|---|---|"]
    overview = ["### 常用命令速查表", "", "`/help` 查看功能概览；`/cmd` 只看自己可用的普通命令与已启用的自动功能；`/adm cmd` 只看自己已获角色权限的管理命令、参数与范围，且只查询菜单、不执行管理操作。三个菜单默认使用分类卡片；指定分类查看插件导航，指定插件展开帮助卡片与参数表格，长内容分页。末尾加 `文字` 可复制完整命令。例如 `/cmd 图片`、`/cmd image_store`、`/cmd 全部`、`/adm cmd twitter`。实际管理命令直接发送，不带 `/adm` 前缀，权限由机器人内部检查。", "", "完整参数和全部别名见 [完整命令参考](docs/COMMAND_REFERENCE.md)，权限与改名见 [命令配置](docs/COMMANDS.md)。", "", "| 插件 | 入口 |", "|---|---|"]
    sections = []
    for plugin in PLUGINS:
        local = directories.get(plugin.name)
        directory = local.path if local else None
        disabled = bool(local and not local.enabled)
        section = plugin_section(plugin, disabled=disabled)
        if directory:
            status = "关闭（下次不加载）" if disabled else "启用（以日志为准）"
            readme = directory / "README.md"
            result[readme] = _plugin_readme(readme.read_text(encoding="utf-8"), plugin, section)
            link = f"../src/plugins/{directory.name}/README.md"
        else:
            status = "内置加载声明"
            link = "../pyproject.toml"
        admin = sum(bool(command.role) for command in plugin.commands)
        ordinary = len(plugin.commands) - admin
        reference.append(f"| [{plugin.name}]({link}) | {plugin.title} | {status} | {ordinary} | {admin} |")
        sections.extend([f"# {plugin_label(plugin.name)}", "", section, ""])
        overview.append(_overview_row(plugin, directory))
    reference.extend(["", "AI 模型入口是运行时动态注册，未计入固定普通入口数。个人清除及管理菜单的名称/别名可配置；以下使用默认名称。改管理菜单名不会改变实际业务管理命令。", "", "维护方式：更新 `src/command_catalog.py` 后运行 `python scripts/check_command_catalog.py` 和 `python scripts/sync_command_docs.py`；`--check` 检查文档是否同步，不启动机器人或读取密钥。", ""])
    result[root / "docs/COMMAND_REFERENCE.md"] = "\n".join(reference + sections)
    root_readme = root / "README.md"
    result[root_readme] = _overview_text(_plugin_links(root_readme.read_text(encoding="utf-8")), overview)
    return result


# check=True 只比较并报告过期文件；False 才写更新，命令说明均来自同一份 command_catalog。
def sync(*, check: bool = False) -> list[Path]:
    changed = []
    for path, expected in outputs().items():
        actual = path.read_text(encoding="utf-8") if path.exists() else ""
        if actual != expected:
            changed.append(path)
            if not check:
                path.write_text(expected, encoding="utf-8")
    return changed


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    changed = sync(check=args.check)
    if args.check and changed:
        print("文档未同步：\n" + "\n".join(str(p.relative_to(PROJECT)) for p in changed))
        raise SystemExit(1)
    print(f"命令文档{'核对通过' if args.check else '同步完成'}：{len(changed)} 个文件需要更新。")
