"""本群定时早报：默认关，管理员按群开启；数据在 data/morning_news_push.json。

后台轮询只看已开启的群。到点后 15 分钟内发送；安静或本群禁用则记成今日已处理，不补发。
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from pathlib import Path

from nonebot.log import logger

from src.bot_core.beijing_time import BEIJING
from src.bot_core.json_store import GroupRecords
from src.bot_core.qq_ids import parse_qq_number

from . import config

DATA_FILE = Path.cwd() / "data" / "morning_news_push.json"

# 8:00 / 8：00 / 8点30 / 8点 / 0830
_CLOCK_HM = re.compile(r"^(\d{1,2})[:：点时](\d{1,2})分?$")
_CLOCK_H = re.compile(r"^(\d{1,2})点$")
_CLOCK_COMPACT = re.compile(r"^(\d{3,4})$")
_GROUP_ID_RE = re.compile(r"[+\-＋－]?\d{5,}")
_CLOCK_LIKE = re.compile(r"^[+\-＋－]?\d+(?:$|[:：点时])")

_records = GroupRecords(DATA_FILE)
# 已完成投递但记账失败时，本进程内仍跳过同一天的重复发送。
_pending_dates: dict[str, str] = {}


def reset_for_tests(path: Path | None = None) -> None:
    global DATA_FILE, _records
    if path is not None:
        DATA_FILE = path
    _records = GroupRecords(DATA_FILE)
    _pending_dates.clear()


def remove_group(group_id: object) -> bool:
    """退群时同步移除该群的早报配置。磁盘保存失败时内存也保持原状。"""
    gid = str(group_id)
    if _records.get(gid) is None:
        return False
    _records.replace(gid, None)
    _pending_dates.pop(gid, None)
    return True


def parse_clock(text: str) -> tuple[int, int] | None:
    """把时间写法收成 (时, 分)；无法识别返回 None。"""
    raw = (text or "").strip()
    if not raw:
        return None
    match = _CLOCK_HM.match(raw)
    if match:
        hour, minute = int(match.group(1)), int(match.group(2))
    else:
        match = _CLOCK_H.match(raw)
        if match:
            hour, minute = int(match.group(1)), 0
        else:
            match = _CLOCK_COMPACT.match(raw)
            if not match:
                return None
            digits = match.group(1)
            if len(digits) == 3:
                hour, minute = int(digits[0]), int(digits[1:])
            else:
                hour, minute = int(digits[:2]), int(digits[2:])
    if 0 <= hour <= 23 and 0 <= minute <= 59:
        return hour, minute
    return None


def take_group_id(tokens: list[str]) -> tuple[str | None, list[str]]:
    """最后一段像群号则拆出；否则群号为空，留给调用方用当前群。"""
    remaining = list(tokens)
    if remaining and _GROUP_ID_RE.fullmatch(remaining[-1]):
        return remaining.pop(), remaining
    return None, remaining


def resolve_group_id(event_group_id: int | None, tokens: list[str]) -> tuple[str | None, list[str], str]:
    """私聊必须带群号；群聊可省略。错误信息非空表示失败。"""
    gid, remaining = take_group_id(tokens)
    if gid is None and event_group_id is None:
        return None, remaining, "私聊请指定群号。"
    number = parse_qq_number(gid if gid is not None else str(event_group_id))
    if number is None:
        return None, remaining, "群号无效，请核对后重试。"
    return str(number), remaining, ""


def parse_schedule(tokens: list[str]) -> dict:
    """只覆盖明确给出的时间和主题。错误的钟点不能被当成主题、按默认时间开推送。"""
    if not tokens:
        return {}
    changes = {}
    clock = parse_clock(tokens[0])
    if clock is not None:
        changes["hour"], changes["minute"] = clock
        tokens = tokens[1:]
    elif _CLOCK_LIKE.match(tokens[0]):
        raise ValueError("时间无效，请使用 00:00 至 23:59，例如 /早报推送 开 08:30 科技。")
    if tokens:
        changes["topic"] = config.clip_topic(" ".join(tokens))
    return changes


def get_group(group_id: object) -> dict:
    """返回该群定时记录的副本，未配置则为关闭。"""
    gid = str(group_id)
    rec = _records.get(gid) or {}
    hour = str(rec.get("hour", config.DEFAULT_PUSH_HOUR))
    minute = str(rec.get("minute", config.DEFAULT_PUSH_MINUTE))
    # 旧文件可写数字或数字字符串。损坏的钟点不允许默默改成 08:00 执行。
    clock = parse_clock(f"{hour}:{minute}")
    hour, minute = clock or (config.DEFAULT_PUSH_HOUR, config.DEFAULT_PUSH_MINUTE)
    return {
        "enabled": rec.get("enabled") is True and clock is not None,
        "hour": hour,
        "minute": minute,
        "topic": str(rec.get("topic") or config.DEFAULT_TOPIC),
        "last_sent_date": _pending_dates.get(gid) or str(rec.get("last_sent_date") or ""),
    }


def set_group(
    group_id: object,
    *,
    enabled: bool,
    hour: int | None = None,
    minute: int | None = None,
    topic: str | None = None,
) -> dict:
    """开启或关闭一群的定时早报；关时保留上次时间/主题，方便再开。"""
    gid = str(group_id)
    rec = get_group(gid)
    rec["enabled"] = bool(enabled)
    if hour is not None:
        rec["hour"] = int(hour)
    if minute is not None:
        rec["minute"] = int(minute)
    if topic is not None:
        rec["topic"] = config.clip_topic(topic)
    _records.replace(gid, {**(_records.get(gid) or {}), **rec})
    _pending_dates.pop(gid, None)
    return rec


def mark_sent(group_id: object, date_str: str) -> None:
    """写入处理日期。发送期间若已被移出群，不能重新创建移除的推送目标。"""
    gid = str(group_id)
    rec = _records.get(gid)
    if rec is None:
        _pending_dates.pop(gid, None)
        return
    rec["last_sent_date"] = date_str
    try:
        _records.replace(gid, rec)
    except (OSError, ValueError) as exc:
        _pending_dates[gid] = date_str
        logger.warning(f"[morning_news] 处理日期暂时只在内存中保存：{type(exc).__name__}")
    else:
        _pending_dates.pop(gid, None)


def format_status(group_id: object) -> str:
    rec = get_group(group_id)
    clock = f"{rec['hour']:02d}:{rec['minute']:02d}"
    if rec["enabled"]:
        state = f"已开启，每天 {clock} 推送「{rec['topic']}」"
    else:
        state = f"已关闭（默认 {clock}「{rec['topic']}」）"
    extra = ""
    if rec["last_sent_date"]:
        extra = f"\n最近处理日期：{rec['last_sent_date']}"
    return f"群 {group_id} 定时早报：{state}{extra}"


def due_jobs(now: datetime | None = None) -> list[dict]:
    """当前时刻落在窗口内、今日尚未处理的已开启群。"""
    current = now or datetime.now(BEIJING)
    if current.tzinfo is None:
        current = current.replace(tzinfo=BEIJING)
    else:
        current = current.astimezone(BEIJING)
    # QQ 已收到而落盘失败时，只补写日期。即使再次失败，内存记录仍可防重。
    for group, sent_date in tuple(_pending_dates.items()):
        mark_sent(group, sent_date)
    jobs: list[dict] = []
    for gid in _records.keys():
        number = parse_qq_number(gid)
        if number is None or str(number) != gid:
            continue
        raw = get_group(gid)
        if not raw["enabled"]:
            continue
        hour, minute = raw["hour"], raw["minute"]
        scheduled = current.replace(hour=hour, minute=minute, second=0, microsecond=0)
        # 23:55 的投递窗口可能延伸到次日。以计划日期记账，避免占用次日晚上的额度。
        if scheduled > current:
            scheduled -= timedelta(days=1)
        day = scheduled.date().isoformat()
        delta = (current - scheduled).total_seconds()
        if delta <= config.SEND_WINDOW_SECONDS and raw["last_sent_date"] != day:
            jobs.append({
                "group_id": str(gid),
                "scheduled_date": day,
                "topic": raw["topic"],
                "hour": hour,
                "minute": minute,
            })
    return jobs


def job_is_current(job: dict, today: str) -> bool:
    """等待生成简报期间，群可能改了主题、时间、停用了推送或已经收过当天早报。"""
    current = get_group(job["group_id"])
    return (
        current["enabled"]
        and current["last_sent_date"] != today
        and all(current[field] == job[field] for field in ("topic", "hour", "minute"))
    )
