"""提醒时间均按北京时间计算，不调用模型。

先把用户要办的事与时间分开，再完整检查日期、时刻和周期。
无法确定的输入返回 None，避免把错误的时间保存为默认 9 点。
"""

import re
from datetime import datetime, timedelta

from src.bot_core.beijing_time import BEIJING as _TZ

_DAY_SHIFT = {
    "今天": 0, "今日": 0, "明天": 1, "明日": 1, "后天": 2, "后日": 2,
    "大后天": 3, "大后日": 3,
}
_SECONDS = {"秒": 1, "分": 60, "分钟": 60, "时": 3600, "小时": 3600, "天": 86400, "日": 86400}
_RELATIVE = re.compile(r"(\d{1,12})\s*(分钟|小时|天|秒|分|时|日)\s*后")
_DATE = re.compile(
    r"(?P<day>大?后[天日]|[今明][天日]|每天|每日)"
    r"|(?P<prefix>每|下|本|这)?(?P<week>(?:周|星期|礼拜)[一二三四五六日天])"
    r"|(?P<month>\d{1,2})\s*月\s*(?P<date>\d{1,2})\s*[日号]"
)
_PERIOD = r"凌晨|早上|早晨|上午|中午|下午|傍晚|晚上|晚间"
_HOUR = r"\d{1,2}|[零一二两三四五六七八九]|[一二]?十[一二三四五六七八九]?"
_CLOCK = re.compile(
    rf"(?P<period>{_PERIOD})?\s*(?P<hour>{_HOUR})\s*"
    r"(?:[点時时](?:\s*(?P<half>半)|\s*(?P<minute>\d{1,2})\s*分?)?"
    r"|[:：]\s*(?P<colon>\d{1,2}))"
)
# 时间和正文之间可能有多个空格。不能把不合法或缺一半的时刻当成正文保存。
_TIME_TAIL = re.compile(rf"(?:{_PERIOD}|(?:[-+]?\d+|{_HOUR})\s*[时時点分秒:：]|半(?:\s|$))")
_REQUEST_PREFIX = re.compile(r"^(?:请你?|麻烦你?|帮我)?\s*(?:在)?\s*")
_TIME_START = re.compile(
    rf"(?:{_PERIOD}|大?后[天日早晚]|[今明][天日早晚]|每|[下本这]?(?:周|星期|礼拜)"
    rf"|(?:[-+]?\d+|{_HOUR})\s*[时時点分秒天日小月:：])"
)
_MAX_TIME_CHARS = 80


def _now() -> datetime:
    return datetime.now(tz=_TZ)


def _hour_number(text: str) -> int:
    """正则已限制中文时刻的写法，例如两点、十点、二十一点。"""
    if text.isdecimal():
        return int(text)
    digits = "零一二三四五六七八九"
    text = text.replace("两", "二")
    if "十" not in text:
        return digits.index(text)
    tens, _, ones = text.partition("十")
    return digits.index(tens or "一") * 10 + digits.index(ones or "零")


def _extract_clock(text: str) -> tuple[int, int] | None:
    """只接收完整时刻，转换成 24 小时制。"""
    match = _CLOCK.fullmatch(text)
    if match is None:
        return None
    hour = _hour_number(match["hour"])
    minute = 30 if match["half"] else int(match["minute"] or match["colon"] or 0)
    if hour > 23 or minute > 59:
        return None
    period = match["period"]
    if period in ("晚上", "晚间") and hour == 12:
        # “晚上十二点”容易跨日期，要求用户写明是哪一天的 00:00。
        return None
    if period in ("下午", "傍晚", "晚上", "晚间", "中午"):
        if hour == 0:
            return None
        if hour < 12 and not (period == "中午" and hour >= 10):
            hour += 12
    elif period in ("凌晨", "早上", "早晨", "上午"):
        if hour > 12:
            return None
        if hour == 12 and period == "凌晨":
            hour = 0
    return hour, minute


def _time_result(target: datetime, label: str, cron: dict | None = None) -> dict:
    return {"trigger_ts": target.timestamp(), "cron": cron, "parsed_text": label}


def _repeating(target: datetime, label: str, *, weekly: bool) -> dict:
    cron = {"hour": target.hour, "minute": target.minute}
    if weekly:
        cron["weekday"] = target.weekday()
    cycle = "每周" if weekly else "每天"
    return _time_result(target, f"{label}（首次 {target:%m月%d日 %H:%M}，之后{cycle}重复）", cron)


def _parse_weekday(date: re.Match, now: datetime, today: datetime, clock_text: str) -> dict:
    """只看星期前面的“下”，避免将“周四下午”误判为下周四。"""
    name = date["week"]
    prefix = date["prefix"] or ""
    weekday = "一二三四五六日".index(name[-1].replace("天", "日"))
    offset = weekday - now.weekday()
    days_ahead = offset + 7 if prefix == "下" else offset % 7
    target = today + timedelta(days=days_ahead)
    if prefix in ("", "每") and target <= now:
        target += timedelta(days=7)
    label = f"{prefix}{name} {clock_text}"
    if prefix == "每":
        return _repeating(target, label, weekly=True)
    return _time_result(target, f"{label}（{target:%m月%d日 %H:%M}）")


def _relative_duration(text: str) -> re.Match | None:
    """兼容“每周四20点 30分钟后”等旧写法，先确认周期时刻完整，再取最后的相对时长。"""
    relative = _RELATIVE.fullmatch(text)
    if relative:
        return relative
    date = _DATE.match(text)
    if date and date["prefix"] == "每":
        clock, space, duration = text[date.end():].rpartition(" ")
        if space and _extract_clock(clock.strip()):
            return _RELATIVE.fullmatch(duration)
    return None


def parse_time(text: str) -> dict | None:
    """识别相对时长、星期、指定日期、每天和纯时刻。返回原有的三个字段。"""
    text = _REQUEST_PREFIX.sub("", text.strip())
    if not text or len(text) > _MAX_TIME_CHARS:
        return None
    now = _now()
    relative = _relative_duration(text)
    if relative:
        value, unit = int(relative[1]), relative[2]
        try:
            target = now + timedelta(seconds=value * _SECONDS[unit])
        except OverflowError:
            return None
        return _time_result(target, f"{value}{unit}后（{target:%m月%d日 %H:%M}）")

    text = re.sub(r"^([今明后])([早晚])", lambda m: m[1] + "天" + m[2] + "上", text)
    date = _DATE.match(text)
    clock_part = text[date.end():].strip() if date else text
    # 仅在用户确实没写时刻时使用默认值。
    clock = _extract_clock(clock_part) if clock_part else (9, 0)
    if not clock:
        return None
    hour, minute = clock
    today = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    clock_text = f"{hour}点{minute:02d}" if minute else f"{hour}点"

    if not date or date["day"] in ("每天", "每日"):
        target = today if today > now else today + timedelta(days=1)
        if date:
            return _repeating(target, f"{date['day']} {clock_text}", weekly=False)
        return _time_result(target, target.strftime("%m月%d日 %H:%M"))
    if date["week"]:
        return _parse_weekday(date, now, today, clock_text)
    if date["day"]:
        day = date["day"]
        target = today + timedelta(days=_DAY_SHIFT[day])
        if target <= now:
            return None
        return _time_result(target, f"{day} {clock_text}（{target:%m月%d日 %H:%M}）")

    month, day = int(date["month"]), int(date["date"])
    try:
        target = today.replace(month=month, day=day)
        if target <= now:
            target = target.replace(year=target.year + 1)
    except ValueError:
        return None
    return _time_result(target, f"{month}月{day}日 {clock_text}（{target:%Y年%m月%d日 %H:%M}）")


def looks_like_request(text: str) -> bool:
    """用户明确要求提醒但时刻写错时，提示用法；普通的谈话继续交给聊天。"""
    text = _REQUEST_PREFIX.sub("", text.strip())
    when, marker, content = text.partition("提醒我")
    if not marker or content.strip().rstrip("？?") in {"了吗", "了吗呀", "过吗", "了没", "吗"}:
        return False
    return bool(_TIME_START.match(when.strip() or content.strip()))


def parse_reminder_message(text: str) -> dict | None:
    """“时间提醒我内容”或命令中的“时间 内容”。不搜索普通句子中间的时间。"""
    text = _REQUEST_PREFIX.sub("", text.strip())
    if "提醒我" in text and not looks_like_request(text):
        return None
    if text.startswith("提醒我"):
        text = text[3:].lstrip()
    when, separator, content = text.partition("提醒我")
    if separator:
        parsed = parse_time(when)
        content = content.strip()
        if not parsed or not content:
            return None
        return {**parsed, "content": content}

    # 最长时间优先。“明天 9点 开会”不会在“明天”后提前切开。
    if parse_time(text):
        return None
    gaps = list(re.finditer(r"\s+", text[:_MAX_TIME_CHARS + 1]))
    for gap in reversed(gaps):
        parsed = parse_time(text[:gap.start()])
        if parsed:
            content = text[gap.end():].strip()
            if not content or _TIME_TAIL.match(content):
                return None
            return {**parsed, "content": content}
    return None
