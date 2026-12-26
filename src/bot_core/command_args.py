"""多个命令共同使用的输入格式。只解析参数，不读取记录或执行操作。"""

from collections.abc import Iterable
import re


def record_number(raw: str) -> int | None:
    """接受“12”“#12”“＃１２”，拒绝零、额外文字和多个编号。"""
    match = re.fullmatch(r"[#＃]?\s*(\d{1,20})", (raw or "").strip())
    if match is None:
        return None
    number = int(match[1])
    return number if number > 0 else None


def is_usage_request(raw: str) -> bool:
    """只有整条参数是求助词才显示用法，不误拦含有“帮忙”等字眼的查询。"""
    return (raw or "").strip().casefold() in {"帮助", "用法", "help", "?", "？", "-h", "--help"}


def rss_cookie_command(text: str, prefixes: Iterable[str]) -> str:
    """仅返回 RSS 登录信息命令名。参数可能含凭据，不能用于提示、缓存或转发。"""
    text = text.lstrip()
    for prefix in (*prefixes, "/", "／"):
        if not text.startswith(prefix):
            continue
        for command in ("add_cookies", "添加cookies"):
            if text[len(prefix):len(prefix) + len(command)].lower() == command:
                return prefix + command
    return ""
