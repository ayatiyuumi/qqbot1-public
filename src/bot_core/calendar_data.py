"""假期和限行共用的本地日期表，独立于两个插件的启停和命令注册。"""

from datetime import date

# kind: off 放假，work 调休上班，fest 节日（不一定放假）
# 2026 法定来自 https://www.gov.cn/zhengce/zhengceku/202511/content_7047091.htm
DAYS: tuple[tuple[date, str, str], ...] = (
    (date(2026, 10, 1), "国庆节", "off"),
    (date(2026, 10, 2), "国庆节", "off"),
    (date(2026, 10, 3), "国庆节", "off"),
    (date(2026, 10, 4), "国庆节", "off"),
    (date(2026, 10, 5), "国庆节", "off"),
    (date(2026, 10, 6), "国庆节", "off"),
    (date(2026, 10, 7), "国庆节", "off"),
    (date(2026, 10, 10), "国庆节", "work"),
    (date(2026, 10, 31), "万圣节", "fest"),
    (date(2026, 11, 11), "双十一", "fest"),
    (date(2026, 12, 22), "冬至", "fest"),
    (date(2026, 12, 24), "平安夜", "fest"),
    (date(2026, 12, 25), "圣诞节", "fest"),
    (date(2026, 12, 31), "跨年", "fest"),
    (date(2027, 1, 1), "元旦", "off"),
    (date(2027, 2, 6), "春节", "fest"),
    (date(2027, 2, 14), "情人节", "fest"),
    (date(2027, 4, 5), "清明", "fest"),
    (date(2027, 5, 1), "劳动节", "off"),
    (date(2027, 6, 9), "端午", "fest"),
    (date(2027, 9, 15), "中秋", "fest"),
    (date(2027, 10, 1), "国庆节", "off"),
)

DAYS_OFF = {day: name for day, name, kind in DAYS if kind == "off"}


def has_day_schedule(day: date) -> bool:
    """完整录入的时段和单独列出的放假、补班日。只有节日名不代表有放假安排。"""
    return date(2026, 10, 1) <= day <= date(2026, 12, 31) or any(
        entry == day and kind in {"off", "work"} for entry, _, kind in DAYS
    )
