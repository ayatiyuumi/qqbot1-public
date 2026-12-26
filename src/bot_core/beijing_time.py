"""公用北京时间。数日期的命令在同一个北京时间午夜换日。"""

from datetime import date, datetime, timedelta, timezone

BEIJING = timezone(timedelta(hours=8))


def beijing_today(now: datetime | date | None = None) -> date:
    """已有日期直接沿用。没有时区的时刻按北京时间解释，有时区的先换算。"""
    if isinstance(now, date) and not isinstance(now, datetime):
        return now
    stamp = now if isinstance(now, datetime) else datetime.now(BEIJING)
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=BEIJING)
    return stamp.astimezone(BEIJING).date()
