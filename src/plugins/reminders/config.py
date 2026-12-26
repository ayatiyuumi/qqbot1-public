"""reminders 的配置、文件路径与数据读写。

集中放：文件路径、可调常量、提醒数据的加载与保存。

本插件主线：时间表达 → time_parser 规则解析 → 保存提醒 → 后台找已到期提醒 → 发送后更新周期或触发记录。
本模块负责状态结构和读写；用户命令在 handlers.py。
内存中的记录和磁盘JSON是两层状态，保存函数把变更原子写回，不能把运行数据当源码覆盖。
"""

import time
from datetime import datetime, timedelta
from pathlib import Path

from nonebot.log import logger

from src.bot_core.beijing_time import BEIJING as _TZ
from src.bot_core.json_store import JsonCollection, atomic_write_json


# 文件路径 / 可调常量

# 提醒数据文件：{ "reminders": [ { ... }, ... ] }
DATA_FILE = Path(__file__).resolve().parent / "reminders.json"

# 后台轮询间隔（秒）：每 10 秒检查一次是否有提醒到期。
# 设太小没必要（提醒精度到分钟就够了），设太大提醒会延迟。
POLL_INTERVAL = 10

# 延迟提示的阈值（秒）：提醒到期后超过这个时间，发送时加「[延迟 N 分钟]」。
# 它不限制补发时长；设为 0 只会让任何正延迟都显示提示，不会停止补发。
MISSED_GRACE = 300  # 5 分钟

# 排查开关
_DEBUG = False


# 提醒数据读写

# 内存中的提醒数据
_collection = JsonCollection("reminders", list)
_data: dict = {"reminders": []}


def _load() -> None:
    global _data
    _data = _collection.load(DATA_FILE, _data, logger)
    invalid = sum(not _valid_reminder(item) for item in _data["reminders"])
    if invalid:
        logger.warning(f"[reminders] 有 {invalid} 条记录格式异常，已保留并跳过，请核对提醒文件")


def _save(reminders: list[dict]) -> None:
    """先把新列表原子写盘，成功后再替换内存中的列表。"""
    global _data
    # 调用方在副本上修改，不能先改 _data 再写盘；否则磁盘满等写入失败时，
    # 命令虽报告失败，后台却仍可能发送那条没有保存成功的提醒。
    updated = {**_data, "reminders": reminders}
    _collection.require_writable(DATA_FILE)
    atomic_write_json(DATA_FILE, updated)
    _data = updated


def _valid_timestamp(value: object) -> bool:
    """旧文件中单条日期损坏时，别让整批列表和轮询都中断。"""
    if type(value) not in (int, float):
        return False
    try:
        datetime.fromtimestamp(value, tz=_TZ)
    except (OverflowError, OSError, ValueError):
        return False
    return True


def _valid_cron(cron: object) -> bool:
    if not isinstance(cron, dict) or not cron:
        return False
    for key, low, high in (("hour", 0, 23), ("minute", 0, 59),
                           ("weekday", 0, 6), ("interval_days", 1, 999999999)):
        if key in cron and (type(cron[key]) is not int or not low <= cron[key] <= high):
            return False
    return True


def _valid_reminder(record: object) -> bool:
    """异常记录原样保留，跳过展示、发送和自动清理。"""
    if not isinstance(record, dict) or type(record.get("id")) is not int or record["id"] <= 0:
        return False
    for key in ("user_id", "group_id"):
        value = record.get(key)
        if key == "group_id" and value is None:
            continue
        number = str(value)
        if not (1 <= len(number) <= 20 and number.isdecimal() and int(number) > 0):
            return False
    return (
        _valid_timestamp(record.get("trigger_ts"))
        and isinstance(record.get("fired", False), bool)
        and ("fired_at" not in record or _valid_timestamp(record["fired_at"]))
        and (record.get("cron") is None or _valid_cron(record["cron"]))
    )


def list_reminders(user_id: str, group_id: str | None = None) -> list[dict]:
    """返回某个用户在指定范围内（群/私聊）的所有提醒，按触发时间排序。"""
    results = []
    for r in _data["reminders"]:
        if not _valid_reminder(r) or str(r.get("user_id")) != str(user_id):
            continue
        if group_id is not None and str(r.get("group_id")) != str(group_id):
            continue
        if group_id is None and r.get("group_id") is not None:
            continue
        results.append(r)
    results.sort(key=lambda x: x.get("trigger_ts", 0))
    return results


def add_reminder(reminder: dict) -> dict:
    """添加一条提醒，返回添加后的提醒（含自动生成的 id）。"""
    # 生成不重复的编号
    existing_ids = {
        r["id"] for r in _data["reminders"] if isinstance(r, dict) and type(r.get("id")) is int
    }
    rid = 1
    while rid in existing_ids:
        rid += 1
    result = {**reminder, "id": rid}
    _save([*_data["reminders"], result])
    return result


def remove_reminder(rid: int, user_id: str) -> bool:
    """删除一条提醒（按 id + 用户验证），返回是否成功。"""
    for i, r in enumerate(_data["reminders"]):
        if _valid_reminder(r) and r["id"] == rid and str(r["user_id"]) == str(user_id):
            _save(_data["reminders"][:i] + _data["reminders"][i + 1:])
            return True
    return False


def get_due_reminders(now_ts: float) -> list[dict]:
    """返回所有已到期但未触发的提醒（trigger_ts <= now 且未标记 fired）。"""
    due = []
    for r in _data["reminders"]:
        if not _valid_reminder(r) or r.get("fired"):
            continue
        if r.get("trigger_ts", 0) <= now_ts:
            due.append(r)
    return due


def is_current_reminder(reminder: dict) -> bool:
    """检查到期列表中的对象仍是当前保存的那条提醒。"""
    # 编号可以被删除后复用，只有编号相同不足以证明这是原来的提醒。
    # 未修改的记录保留对象身份，列表增删不会使其它提醒失效。
    return any(r is reminder for r in _data["reminders"])


def mark_fired(rid: int, *, expected: dict | None = None) -> None:
    """标记一条提醒为已触发；expected 防止发送期间编号复用误标新提醒。"""
    for i, r in enumerate(_data["reminders"]):
        if isinstance(r, dict) and r.get("id") == rid and (expected is None or r is expected):
            reminders = list(_data["reminders"])
            reminders[i] = {**r, "fired": True, "fired_at": time.time()}
            _save(reminders)
            return


def remove_fired_older_than(seconds: float) -> int:
    """清理已触发超过指定秒数的提醒，返回清理数量。
    周期提醒（recurring）不会被清理，而是更新下次触发时间。
    """
    now = time.time()
    removed = 0
    changed = False
    reminders = []
    for r in _data["reminders"]:
        if not _valid_reminder(r) or not r.get("fired"):
            reminders.append(r)
            continue
        if r.get("cron"):
            # 只复制要修改的周期提醒；未修改的记录仍用原对象，让发送中的
            # 身份检查不会因为一次无关清理而误以为其它提醒已被替换。
            r = dict(r)
            # 周期推进也要保存，不能只在删除记录后保存。
            # 周期提醒：更新下次触发时间
            next_ts = _next_cron(r["cron"], now)
            if next_ts is not None:
                r["trigger_ts"] = next_ts
                r["fired"] = False
                r.pop("fired_at", None)
                reminders.append(r)
                changed = True
            else:
                reminders.append(r)
        elif "fired_at" in r and now - r["fired_at"] > seconds:
            removed += 1
            changed = True
        else:
            reminders.append(r)
    if changed:
        _save(reminders)
    return removed


def _next_cron(cron: dict, after_ts: float) -> float | None:
    """从当前时刻起选下一次提醒。错过上周的提醒时，今天尚未到点就仍选今天。"""
    if not _valid_cron(cron) or not _valid_timestamp(after_ts):
        return None
    now = datetime.fromtimestamp(after_ts, tz=_TZ)
    target = now.replace(hour=cron.get("hour", 0), minute=cron.get("minute", 0),
                         second=0, microsecond=0)
    try:
        if "weekday" in cron:
            target += timedelta(days=(cron["weekday"] - now.weekday()) % 7)
            if target <= now:
                target += timedelta(days=7)
        elif target <= now:
            target += timedelta(days=cron.get("interval_days", 1))
        return target.timestamp()
    except (OverflowError, OSError, ValueError):
        return None


# 模块加载时自动读回数据
_load()
