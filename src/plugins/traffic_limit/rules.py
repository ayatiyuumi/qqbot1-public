"""北京机动车尾号限行：按京政发〔2026〕5号本地计算。

工作日高峰限行；周末、法定假不限行。通告写明：因放假调休而调整为上班的
星期六、星期日除外，因此调休上班的周末也不限行。
"""

from __future__ import annotations

import re
from datetime import date, timedelta

from src.bot_core.beijing_time import BEIJING as BEIJING, beijing_today as beijing_today
from src.bot_core.calendar_data import DAYS_OFF as _OFF, has_day_schedule

WEEKDAYS = "一二三四五六日"
NOTICE_END = date(2027, 3, 28)
NOTICE_START = date(2026, 3, 30)

# 每组对应周一到周五。字母尾号按 0。
_CYCLES: tuple[tuple[date, date, tuple[tuple[str, str], ...]], ...] = (
    (date(2026, 3, 30), date(2026, 6, 28), (("2", "7"), ("3", "8"), ("4", "9"), ("5", "0"), ("1", "6"))),
    (date(2026, 6, 29), date(2026, 9, 27), (("1", "6"), ("2", "7"), ("3", "8"), ("4", "9"), ("5", "0"))),
    (date(2026, 9, 28), date(2026, 12, 27), (("5", "0"), ("1", "6"), ("2", "7"), ("3", "8"), ("4", "9"))),
    (date(2026, 12, 28), date(2027, 3, 28), (("4", "9"), ("5", "0"), ("1", "6"), ("2", "7"), ("3", "8"))),
)

_INCOMPLETE = "本地放假安排未收全，以上仅按常规工作日轮换，请核对当日通告。"

_USAGE = {"帮助", "help", "?", "用法"}
_TODAY = {"今天", "今日", "today"}
_TOMORROW = {"明天", "明日", "tomorrow"}
_WEEK = {"本周", "这周", "week", "一周"}


def weekday_label(day: date) -> str:
    return "周" + WEEKDAYS[day.weekday()]


def pair_text(pair: tuple[str, str] | None) -> str:
    if not pair:
        return ""
    return f"{pair[0]} 和 {pair[1]}"


def parse_tail(raw: str) -> str | None:
    """接受单独尾号、尾号说明或常见的整车牌，统一全角英文和数字。"""
    text = re.sub(r"^(?:车牌尾号|尾号|车牌号?)\s*[:：]?\s*", "", (raw or "").strip())
    text = "".join(chr(ord(c) - 0xFEE0) if "！" <= c <= "～" else c for c in text)
    if not re.fullmatch(
        r"(?:[京津沪渝冀豫云辽黑湘皖鲁新苏浙赣鄂桂甘晋蒙陕吉闽贵粤青藏川宁琼]?"
        r"[A-Za-z][·.\s-]?[A-Za-z0-9]{4,5})?[A-Za-z0-9]", text
    ):
        return None
    if len(text) > 1 and text.isascii() and not any(ch.isdecimal() for ch in text):
        return None
    return text[-1] if text[-1].isdecimal() else "0"


def parse_request(raw: str) -> dict:
    text = " ".join((raw or "").split())
    if not text or text in _TODAY or text.casefold() in _TODAY:
        return {"mode": "today"}
    if text in _TOMORROW or text.casefold() in _TOMORROW:
        return {"mode": "tomorrow"}
    if text in _WEEK or text.casefold() in _WEEK:
        return {"mode": "week"}
    if text in _USAGE or text.casefold() in _USAGE:
        return {"mode": "usage"}
    tail = parse_tail(text)
    if tail is not None:
        return {"mode": "tail", "tail": tail}
    return {"mode": "usage"}


def usage_text() -> str:
    return "发 /限行 看北京今天限哪两个尾号。也可以 /限行 明天、/限行 本周，或 /限行 3。"


def cycle_for(day: date) -> tuple[tuple[str, str], ...] | None:
    for start, end, groups in _CYCLES:
        if start <= day <= end:
            return groups
    return None


def restriction(day: date) -> dict:
    """status: limited / free / out。free 时 reason 为 weekend/holiday。"""
    groups = cycle_for(day)
    if groups is None:
        status = "out"
        if day < NOTICE_START:
            reason = "before"
        else:
            reason = "expired"
        return {"status": status, "reason": reason, "pair": None, "holiday": ""}
    if day.weekday() >= 5:
        return {"status": "free", "reason": "weekend", "pair": None, "holiday": ""}
    holiday = _OFF.get(day, "")
    if holiday:
        return {"status": "free", "reason": "holiday", "pair": None, "holiday": holiday}
    return {
        "status": "limited",
        "reason": "",
        "pair": groups[day.weekday()],
        "holiday": "",
    }


def week_days(day: date) -> list[date]:
    start = day - timedelta(days=day.weekday())
    return [start + timedelta(days=i) for i in range(7)]


def _date_line(day: date) -> str:
    return f"{day.month}月{day.day}日{weekday_label(day)}"


def _today_body(day: date, info: dict, *, tomorrow: bool = False) -> list[str]:
    title = f"【限行 · 北京 · {_date_line(day)}】"
    if info["status"] == "out":
        if info["reason"] == "expired":
            return [title, f"本轮通告已于 {NOTICE_END} 到期，请查最新通告。"]
        return [title, f"本轮通告从 {NOTICE_START} 开始。"]
    when = "明天" if tomorrow else "今天"
    if info["status"] == "free":
        if info["reason"] == "holiday":
            return [title, f"{when}不限行（{info['holiday']}放假）。"]
        return [title, f"{when}不限行（周末）。调休上班的周六日也不限行。"]
    label = "明日" if tomorrow else "今日"
    known = has_day_schedule(day)
    lines = [
        title,
        f"{label}{'' if known else '如为工作日，'}限行尾号：{pair_text(info['pair'])}",
        "字母尾号按 0。工作日 7:00–20:00，五环内（不含五环主路）。",
    ]
    if not known:
        lines.append(_INCOMPLETE)
    return lines


def format_today(day: date) -> str:
    return "\n".join(_today_body(day, restriction(day)))


def _week_text(lines: list[str], week: list[date]) -> str:
    if any(item.weekday() < 5 and not has_day_schedule(item) for item in week):
        lines.append(_INCOMPLETE)
    return "\n".join(lines)


def format_week(day: date) -> str:
    lines = ["【限行 · 北京 · 本周】"]
    if cycle_for(day) is None:
        return format_today(day)
    week = week_days(day)
    for item in week:
        info = restriction(item)
        mark = " ←今天" if item == day else ""
        if info["status"] == "limited":
            lines.append(f"{weekday_label(item)}  {pair_text(info['pair'])}{mark}")
        elif info["reason"] == "holiday":
            lines.append(f"{weekday_label(item)}  不限行（{info['holiday']}）{mark}")
        else:
            lines.append(f"{weekday_label(item)}  不限行{mark}")
    lines.append("字母尾号按 0。工作日 7:00–20:00，五环内（不含五环主路）。")
    return _week_text(lines, week)


def format_tail(day: date, tail: str) -> str:
    lines = [f"【限行 · 北京 · 尾号 {tail}】"]
    if cycle_for(day) is None:
        lines.extend(_today_body(day, restriction(day))[1:])
        return "\n".join(lines)
    today_info = restriction(day)
    if today_info["status"] == "limited" and tail in today_info["pair"]:
        lines.append("今天限行。" if has_day_schedule(day) else "按常规工作日推算，今天限行。")
    elif today_info["status"] == "free":
        if today_info["reason"] == "holiday":
            lines.append(f"今天不限行（{today_info['holiday']}放假）。")
        else:
            lines.append("今天不限行（周末）。")
    else:
        lines.append("今天不限行。")
    hits = []
    week = week_days(day)
    for item in week:
        info = restriction(item)
        if info["status"] == "limited" and tail in info["pair"]:
            extra = "（今天）" if item == day else ""
            hits.append(f"{weekday_label(item)}{extra}")
    if hits:
        lines.append("本周限行：" + "、".join(hits))
    else:
        lines.append("本周没有限行日。")
    return _week_text(lines, week)


def format_card(parsed: dict, *, today: date | None = None) -> str:
    day = beijing_today(today)
    mode = parsed.get("mode")
    if mode == "usage":
        return usage_text()
    if mode == "tomorrow":
        tomorrow = day + timedelta(days=1)
        return "\n".join(_today_body(tomorrow, restriction(tomorrow), tomorrow=True))
    if mode == "week":
        return format_week(day)
    if mode == "tail":
        return format_tail(day, parsed["tail"])
    return format_today(day)
