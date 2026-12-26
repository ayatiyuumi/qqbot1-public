"""机器人已被移出群时，从推送目标里摘掉这个群。

只认错误文案里的「已被移出该群」，或启动后拿到的非空在群列表。
不删图片、聊天记录、已读游标，也不改群设置里的历史开关。
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

from src.bot_core.json_store import atomic_write_json, load_json

log = logging.getLogger(__name__)

_SRC = Path(__file__).resolve().parents[1]
_PROJECT = _SRC.parent
_DEFAULT_PLUGINS = _SRC / "plugins"
_DEFAULT_DATA = _PROJECT / "data"

_LEFT_MARK = "已被移出该群"
_SUBSCRIPTION_PLUGINS = ("bilibili_monitor", "twitter_monitor")


def is_left_group_error(exc: BaseException) -> bool:
    """retcode 1200 也会表示消息解析失败，必须看到退群文案才算。"""
    parts = [str(exc)]
    info = getattr(exc, "info", None)
    if info is not None:
        parts.append(str(info))
    return _LEFT_MARK in "\n".join(parts)


def _gid(group_id: object) -> str:
    return str(group_id).strip()


def _valid_gid(text: str) -> bool:
    return text.isascii() and text.isdecimal() and not text.startswith("0")


def live_group_ids(rows: object) -> set[str]:
    """只有每一行都能识别群号时，才把返回值视为完整的在群名单。"""
    if not isinstance(rows, (list, tuple)):
        return set()
    live = set()
    for row in rows:
        value = row.get("group_id") if isinstance(row, dict) else getattr(row, "group_id", None)
        gid = _gid(value)
        if not _valid_gid(gid):
            return set()
        live.add(gid)
    return live


def _load_dict(path: Path) -> dict | None:
    if not path.is_file():
        return None
    try:
        data = load_json(path)
    except Exception as exc:
        log.warning("读取 %s 失败，跳过摘群：%s", path.name, exc)
        return None
    return data if isinstance(data, dict) else None


def _records(data: dict, key: str):
    rows = data.get(key)
    if isinstance(rows, list):
        yield from (row for row in rows if isinstance(row, dict))


def _subscription_groups(path: Path) -> set[str]:
    data = _load_dict(path)
    found: set[str] = set()
    if not data:
        return found
    for sub in _records(data, "subscriptions"):
        if not isinstance(sub.get("groups"), list):
            continue
        for group in sub["groups"]:
            text = _gid(group)
            if text:
                found.add(text)
    return found


def _drop_subscription_groups(path: Path, gid: str, label: str) -> list[str]:
    data = _load_dict(path)
    if not data:
        return []
    changed = False
    removed = 0
    for sub in _records(data, "subscriptions"):
        groups = sub.get("groups") or []
        if not isinstance(groups, list):
            continue
        kept = [group for group in groups if _gid(group) != gid]
        if len(kept) != len(groups):
            sub["groups"] = kept
            removed += len(groups) - len(kept)
            changed = True
        tokens = sub.get("target_tokens")
        if isinstance(tokens, dict) and gid in tokens:
            tokens.pop(gid, None)
            if not tokens:
                sub.pop("target_tokens", None)
            changed = True
    if not changed:
        return []
    atomic_write_json(path, data)
    return [f"{label} {removed} 处"] if removed else [label]


def _list_groups(path: Path, key: str = "groups") -> set[str]:
    data = _load_dict(path)
    groups = data.get(key) if data else None
    if not isinstance(groups, (list, dict)):
        return set()
    return {text for group in groups if (text := _gid(group))}


def _drop_oopz(gid: str, plugins_dir: Path, *, sync_memory: bool) -> list[str]:
    path = plugins_dir / "oopz_monitor" / "config.json"
    data = _load_dict(path)
    if not data or not isinstance(data.get("groups"), list):
        return []
    kept = [group for group in data["groups"] if _gid(group) != gid]
    if len(kept) == len(data["groups"]):
        return []
    data["groups"] = kept
    atomic_write_json(path, data)
    if sync_memory:
        mod = sys.modules.get("src.plugins.oopz_monitor.client")
        if mod is not None and isinstance(getattr(mod, "_config", None), dict):
            mod._config["groups"] = list(kept)
    return ["oopz_monitor"]


def _steam_group_ids(path: Path) -> set[str]:
    data = _load_dict(path)
    found: set[str] = set()
    if not data:
        return found
    for binding in data.values():
        if isinstance(binding, dict) and binding.get("group_id") is not None:
            text = _gid(binding.get("group_id"))
            if text:
                found.add(text)
    return found


def _drop_steam(gid: str, plugins_dir: Path) -> list[str]:
    path = plugins_dir / "steam_monitor" / "bindings.json"
    data = _load_dict(path)
    if not data:
        return []
    kept = {}
    removed = 0
    for qq, binding in data.items():
        if isinstance(binding, dict) and _gid(binding.get("group_id")) == gid:
            removed += 1
            continue
        kept[qq] = binding
    if not removed:
        return []
    atomic_write_json(path, kept)
    return [f"steam_monitor {removed} 条绑定"]


def _reminder_groups(path: Path) -> set[str]:
    data = _load_dict(path)
    found: set[str] = set()
    if not data:
        return found
    for reminder in _records(data, "reminders"):
        if reminder.get("group_id") is not None:
            text = _gid(reminder.get("group_id"))
            if text:
                found.add(text)
    return found


def _drop_reminders(gid: str, plugins_dir: Path, *, sync_memory: bool) -> list[str]:
    mod = sys.modules.get("src.plugins.reminders.config") if sync_memory else None
    path = plugins_dir / "reminders" / "reminders.json"
    data = getattr(mod, "_data", None) if mod is not None else _load_dict(path)
    if not isinstance(data, dict) or not isinstance(data.get("reminders"), list):
        return []
    current = data["reminders"]
    kept = [
        item for item in current
        if not (isinstance(item, dict) and _gid(item.get("group_id")) == gid)
    ]
    removed = len(current) - len(kept)
    if not removed:
        return []
    if mod is not None:
        mod._save(kept)
    else:
        atomic_write_json(path, {**data, "reminders": kept})
    return [f"reminders {removed} 条"]


def _drop_morning(gid: str, data_dir: Path, *, sync_memory: bool) -> list[str]:
    mod = sys.modules.get("src.plugins.morning_news.push") if sync_memory else None
    if mod is not None:
        return ["morning_news"] if mod.remove_group(gid) else []
    path = data_dir / "morning_news_push.json"
    data = _load_dict(path)
    if not data or not isinstance(data.get("groups"), dict):
        return []
    groups = data["groups"]
    key = next((item for item in list(groups) if _gid(item) == gid), None)
    if key is None:
        return []
    groups.pop(key, None)
    atomic_write_json(path, data)
    return ["morning_news"]


def _elf_groups() -> set[str]:
    mod = sys.modules.get("ELF_RSS2.rss_class")
    if mod is None:
        return set()
    found: set[str] = set()
    try:
        rows = mod.Rss.read_rss()
    except Exception as exc:
        log.warning("读取 RSS 订阅失败，跳过摘群：%s", exc)
        return found
    for rss in rows:
        for group in getattr(rss, "group_id", None) or []:
            text = _gid(group)
            if text and text != "*":
                found.add(text)
    return found


def _drop_elf(gid: str) -> list[str]:
    mod = sys.modules.get("ELF_RSS2.rss_class")
    if mod is None:
        return []
    removed = 0
    try:
        rows = mod.Rss.read_rss()
    except Exception as exc:
        log.warning("读取 RSS 订阅失败，跳过摘群：%s", exc)
        return []
    for rss in rows:
        groups = [str(group) for group in (getattr(rss, "group_id", None) or [])]
        if gid not in groups:
            continue
        try:
            if rss.delete_group(gid):
                removed += 1
        except Exception as exc:
            log.warning("RSS 订阅摘群失败：%s", exc)
    return [f"elf_rss {removed} 处"] if removed else []


def collect_push_group_ids(
    *,
    plugins_dir: Path | None = None,
    data_dir: Path | None = None,
    include_runtime: bool = True,
) -> set[str]:
    """目前配置里会出现在推送里的群号。"""
    plugins = plugins_dir or _DEFAULT_PLUGINS
    data = data_dir or _DEFAULT_DATA
    found: set[str] = set()
    for plugin in _SUBSCRIPTION_PLUGINS:
        found |= _subscription_groups(plugins / plugin / "config.json")
    found |= _list_groups(plugins / "oopz_monitor" / "config.json")
    found |= _steam_group_ids(plugins / "steam_monitor" / "bindings.json")
    found |= _reminder_groups(plugins / "reminders" / "reminders.json")
    found |= _list_groups(data / "morning_news_push.json")
    if include_runtime and plugins_dir is None and data_dir is None:
        found |= _elf_groups()
    return found


def drop_push_target(
    group_id: object,
    *,
    plugins_dir: Path | None = None,
    data_dir: Path | None = None,
) -> list[str]:
    """把一个群从各推送配置里拿掉。返回实际改动的说明，没有改动则为空。"""
    gid = _gid(group_id)
    if not _valid_gid(gid):
        return []
    plugins = plugins_dir or _DEFAULT_PLUGINS
    data = data_dir or _DEFAULT_DATA
    sync_memory = plugins_dir is None and data_dir is None
    notes: list[str] = []
    for plugin in _SUBSCRIPTION_PLUGINS:
        notes += _drop_subscription_groups(plugins / plugin / "config.json", gid, plugin)
    notes += _drop_oopz(gid, plugins, sync_memory=sync_memory)
    notes += _drop_steam(gid, plugins)
    notes += _drop_reminders(gid, plugins, sync_memory=sync_memory)
    notes += _drop_morning(gid, data, sync_memory=sync_memory)
    if sync_memory:
        notes += _drop_elf(gid)
    if notes:
        log.info("群 %s 已从推送目标摘掉：%s", gid, "、".join(notes))
    return notes


def drop_groups_not_in(
    live_group_ids: set[object],
    *,
    plugins_dir: Path | None = None,
    data_dir: Path | None = None,
) -> list[str]:
    """在群列表非空时，摘掉确认不在里面的推送群。空列表不动作。"""
    live = {_gid(group) for group in live_group_ids}
    if not live or not all(_valid_gid(gid) for gid in live):
        return []
    notes = []
    configured = collect_push_group_ids(
        plugins_dir=plugins_dir,
        data_dir=data_dir,
        include_runtime=plugins_dir is None and data_dir is None,
    )
    for gid in sorted(configured - live):
        changed = drop_push_target(gid, plugins_dir=plugins_dir, data_dir=data_dir)
        if changed:
            notes.append(f"{gid}（{'、'.join(changed)}）")
    return notes
