"""防撤回群设置与上游名单的同步。未能确认授权时不读取、不发送群消息。"""

from copy import deepcopy
from pathlib import Path

import nonebot_plugin_antirecall as upstream
from nonebot import logger
from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message, MessageEvent
from nonebot.dependencies import Dependent
from nonebot.matcher import Matcher
from nonebot.params import CommandArg
from nonebot.permission import Permission

from src.admin_console import has_admin_role
from src.command_access import register_opt_in_switch
from src.bot_core.group_policy import SETTINGS_LOCK
from src.bot_core.json_store import atomic_write_json, load_json
from src.group_settings_access import is_plugin_disabled

_ENABLELIST = Path.cwd() / "data" / "enablelist" / "enablelist.json"
_LIST_FIELDS = ("grouplist", "userlist", "listenlist")
_ADMIN_COMMANDS = (
    "add_group", "del_group", "enable_bypass_admin", "disable_bypass_admin", "add_grouplist",
    "del_grouplist", "check_grouplist", "enable_private_msg", "disable_private_msg", "view_private_msg",
    "enable_listener", "disable_listener", "add_listen_group", "del_listen_group", "view_listen_group",
    "reset_enablelist",
)


def _read_enablelist_file() -> dict:
    try:
        data = load_json(_ENABLELIST)
    except FileNotFoundError:
        data = {}
    if not isinstance(data, dict):
        raise ValueError("防撤回名单格式异常")
    for field in _LIST_FIELDS:
        values = data.get(field, [])
        if not isinstance(values, list):
            raise ValueError("防撤回名单字段不是列表")
        data[field] = [str(value) for value in values]
    data["listener"] = str(data.get("listener") or "")
    return data


def _clear_removed(previous: dict, current: dict) -> None:
    from .handlers import forget_group

    groups = previous.get("grouplist")
    if isinstance(groups, list):
        for gid in set(map(str, groups)).difference(current["grouplist"]):
            forget_group(gid)


def _publish(data: dict) -> None:
    _clear_removed(upstream.enablelist, data)
    upstream.enablelist.update(data)


def _save_upstream_enablelist() -> None:
    """上游中文命令也走原子写入。写入前核对原文件，失败时撤销尚未持久化的内存改动。"""
    with SETTINGS_LOCK:
        try:
            previous = _read_enablelist_file()
            current = {**previous, **upstream.enablelist}
            atomic_write_json(_ENABLELIST, current, indent=None)
        except (OSError, ValueError, TypeError):
            reload_enablelist_into_upstream()
            raise
        _clear_removed(previous, current)


def reload_enablelist_into_upstream() -> None:
    """上游仅在导入时读盘。名单不可用时清空内存授权，保留原文件。"""
    try:
        data = _read_enablelist_file()
    except (OSError, ValueError) as exc:
        logger.warning(f"[antirecall] 名单加载失败：{type(exc).__name__}")
        data = {key: [] for key in _LIST_FIELDS}
        data["listener"] = ""
    _publish(data)


def enabled(group_id: int) -> bool:
    groups = upstream.enablelist.get("grouplist")
    return (
        isinstance(groups, list) and str(group_id) in groups
        and not is_plugin_disabled(group_id, "antirecall")
    )


def sync_enablelist_from_group_settings(group_id: str | int, enabled: bool) -> None:
    """从群设置同步到上游。写入成功后再发布内存状态，不再次调用上游的直接覆盖写入。"""
    gid = str(group_id)
    data = _read_enablelist_file()
    groups = data["grouplist"]
    if enabled and gid not in groups:
        groups.append(gid)
    elif not enabled:
        data["grouplist"] = [item for item in groups if item != gid]
    atomic_write_json(_ENABLELIST, data, indent=None)
    _publish(data)


def _sync_group_commands(group_ids, mode: str) -> None:
    from src.plugins.group_settings import config as gs

    updated = deepcopy(gs._data)
    changed = False
    for group_id in group_ids:
        cfg = gs._ensure_group(group_id, updated)
        names = cfg.get("enabled_opt_in_plugins")
        if not isinstance(names, list):
            names = []
        if mode == "add" and "antirecall" not in names:
            cfg["enabled_opt_in_plugins"] = [*names, "antirecall"]
            changed = True
        elif mode == "del" and "antirecall" in names:
            cfg["enabled_opt_in_plugins"] = [name for name in names if name != "antirecall"]
            changed = True
    if changed:
        gs._save(updated)


async def _group_settings_adm(event: MessageEvent) -> bool:
    return has_admin_role(event.user_id, "group_settings")


def _install_group_switch(name: str, *, enabled: bool) -> None:
    """复用上游入口和角色校验。本群命令与 /group switch 使用同一份保存和重试逻辑。"""
    command = getattr(upstream, name, None)
    if not isinstance(command, type) or not issubclass(command, Matcher):
        return

    async def switch_here(event: MessageEvent, matcher: Matcher, args: Message = CommandArg()) -> None:
        from src.plugins.group_settings import config as group_config

        action = "开" if enabled else "关"
        example = f"/group switch {action} antirecall 群号"
        if not isinstance(event, GroupMessageEvent):
            return await matcher.finish(f"请在目标群使用本群开关。私聊请用 {example}。")
        if args.extract_plain_text().strip() or any(seg.type != "text" for seg in args):
            return await matcher.finish(f"本群开关无需额外参数。指定群请用 {example}。")
        change = group_config.enable_plugin if enabled else group_config.disable_plugin
        try:
            result = change(event.group_id, "antirecall")
        except (OSError, ValueError) as exc:
            logger.warning(f"[antirecall] 本群开关保存失败：{type(exc).__name__}")
            result = "群开关保存失败，原设置未改动，请检查群设置文件。"
        await matcher.finish(result)

    command.handlers[:] = [Dependent.parse(call=switch_here, allow_types=command.HANDLER_PARAM_TYPES)]
    register_opt_in_switch(command)


def patch_upstream_group_commands() -> None:
    """保留社区命令入口及角色校验，撤回消息由本地转换流程统一处理。"""
    reload_enablelist_into_upstream()
    upstream.recall.handlers.clear()
    upstream.save_enablelist = _save_upstream_enablelist
    permission = Permission(_group_settings_adm)
    for name in _ADMIN_COMMANDS:
        matcher = getattr(upstream, name, None)
        if matcher is not None:
            matcher.permission = permission

    _install_group_switch("add_group", enabled=True)
    _install_group_switch("del_group", enabled=False)

    original = upstream.handle_enablelist
    if getattr(original, "_syncs_group_settings", False) is True:
        return

    def handle_enablelist(uids, mode, type_):
        with SETTINGS_LOCK:
            message = original(uids, mode, type_)
            if type_ == "grouplist":
                _sync_group_commands(uids, mode)
            return message

    handle_enablelist._syncs_group_settings = True
    upstream.handle_enablelist = handle_enablelist
