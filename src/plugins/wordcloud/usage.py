"""词云命令的输入提示。只识别明确的命令，不在这里读群记录或修改定时任务。"""

from collections.abc import Callable, Iterable
from datetime import datetime, timedelta
import re

from src.bot_core.command_args import is_usage_request

QUERY_HELP = (
    "请在群内使用 /今日词云、/我的今日词云 或 /词云 上月。\n"
    "可选今日、昨日、本周、上周、本月、上月、年度、历史。\n"
    "指定日期用 /历史词云 2026-01-01，范围用 /历史词云 2026-01-01~2026-02-01。"
)
SCHEDULE_HELP = (
    "定时词云需要群管理员、群主或相应权限，请在群内操作。\n"
    "例如 /开启词云每日定时发送 23:00、/词云每日定时发送状态、/关闭词云每日定时发送。"
)
MASK_HELP = "请由群管理员、群主或有相应权限的成员在群内使用 /设置词云形状 或 /删除词云形状。"
_PERIOD = r"(?:每日|每周|每月|每年)"
_SCHEDULE = re.compile(
    rf"词云定时发送|词云{_PERIOD}定时发送状态|(?:开启|关闭)词云{_PERIOD}(?:周期末|完整周期)?定时发送"
)


def unmatched_usage(text: str, prefixes: Iterable[str]) -> str:
    """上游正常命令优先，仅对明确输入的词云命令补充帮助。"""
    text = text.strip()
    if "词云" not in text:
        return ""
    for prefix in prefixes:
        if not prefix or not text.startswith(prefix):
            continue
        parts = text[len(prefix):].split(maxsplit=1)
        if not parts:
            continue
        name = parts[0]
        if name in {"词云", "词云帮助", "我的词云", "本群词云"}:
            return QUERY_HELP
        if _SCHEDULE.fullmatch(name):
            return SCHEDULE_HELP
        if name in {"设置词云形状", "删除词云形状", "设置词云默认形状", "删除词云默认形状"}:
            return MASK_HELP
    return ""


def query_error(period: str | None, value: str | None, parse: Callable[[str], datetime]) -> str:
    """上游把多余文字也收作时间参数。保留互动追问，只检查已填写的日期。"""
    if not value:
        return ""
    if period != "历史" or is_usage_request(value):
        return QUERY_HELP
    start, separator, end = value.partition("~")
    try:
        first = parse(start)
        if separator:
            if parse(end) <= first:
                return "结束时间必须晚于开始时间。只查一天可以用 /历史词云 2026-01-01。"
        else:
            # 上游单日查询会再加一天，检查日期上限以免溢出。
            first + timedelta(days=1)
    except (ValueError, OverflowError):
        return "日期无效，请用 /历史词云 2026-01-01 或 /历史词云 2026-01-01~2026-02-01。"
    return ""
