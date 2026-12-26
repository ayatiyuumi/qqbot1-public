"""假期倒计时。区分本地登记的放假、调休上班和普通节日。"""

from __future__ import annotations

from datetime import date, datetime

from src.bot_core.beijing_time import BEIJING as BEIJING, beijing_today as beijing_today
from src.bot_core.calendar_data import DAYS as _DAYS, has_day_schedule

WEEKDAYS = "一二三四五六日"

# 每个节日只展示窗口第一天（倒计时用）
_SHOW_NAMES = (
    "万圣节", "双十一", "冬至", "平安夜", "圣诞节", "跨年",
    "元旦", "春节", "情人节", "清明", "劳动节", "端午", "中秋", "国庆节",
)


def weekday_label(day: date) -> str:
    return "周" + WEEKDAYS[day.weekday()]


def days_to_weekend(day: date) -> int:
    """距周六的天数；已经是周末则为 0。"""
    wd = day.weekday()
    if wd >= 5:
        return 0
    return 5 - wd


def lookup(day: date) -> tuple[str, str] | None:
    for when, name, kind in _DAYS:
        if when == day:
            return name, kind
    return None


def upcoming(day: date, *, limit: int = 8) -> list[tuple[date, str, str]]:
    """从今天起（含）按节日名各取下一次。"""
    if limit <= 0:
        return []
    seen: set[str] = set()
    rows: list[tuple[date, str, str]] = []
    for when, name, kind in _DAYS:
        if when < day or name not in _SHOW_NAMES or name in seen:
            continue
        if kind == "work":
            continue
        seen.add(name)
        rows.append((when, name, kind))
        if len(rows) >= limit:
            break
    return rows


def _when_text(day: date, target: date) -> str:
    delta = (target - day).days
    stamp = target.strftime("%m-%d") if target.year == day.year else target.strftime("%Y-%m-%d")
    if delta == 0:
        return f"就是今天（{stamp}）"
    if delta == 1:
        return f"明天（{stamp}）"
    return f"还有 {delta} 天（{stamp}）"


def weekend_line(day: date) -> str:
    label = weekday_label(day)
    hit = lookup(day)
    if hit and hit[1] == "off":
        return f"今天{label}，放假（{hit[0]}）。"
    if hit and hit[1] == "work":
        return f"今天{label}，调休上班（{hit[0]}）。"
    left = days_to_weekend(day)
    if not has_day_schedule(day):
        suffix = f"，距周六还有 {left} 天" if left else ""
        return f"今天{label}{suffix}。放假和调休安排未收全，请以正式通知为准。"
    if left == 0:
        rest = "周末第一天。" if day.weekday() == 5 else "周末还剩今天。"
        return f"今天{label}，{rest}"
    if left == 1:
        return f"今天{label}，还没放假。明天周末。"
    return f"今天{label}，还没放假。距周末还有 {left} 天。"


def format_card(now: datetime | date | None = None, *, limit: int = 8) -> str:
    day = beijing_today(now)
    lines = ["【假期】", weekend_line(day)]
    rows = upcoming(day, limit=limit)
    if not rows:
        lines.append("后面的假期还没排进日历。")
        return "\n".join(lines)
    for when, name, kind in rows:
        extra = "放假" if kind == "off" and (when - day).days > 0 else ""
        suffix = f" {extra}" if extra else ""
        lines.append(f"{name} {_when_text(day, when)}{suffix}")
    if has_day_schedule(day) and any(not has_day_schedule(when) for when, _, _ in rows):
        lines.append("部分日期只标节日当天，连休和调休请以正式通知为准。")
    return "\n".join(lines)
