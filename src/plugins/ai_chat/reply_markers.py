"""只拆分回复末尾的操作标记，正文中间出现相同字样时保持原文。"""

import re


def split_suffix(
    raw: str, pattern: re.Pattern[str], *, skip: set[str] | None = None, limit: int | None = None,
) -> tuple[str, str | None]:
    """按各标记自己的规则匹配与截断，不执行搜索、读页或表情发送。"""
    text = raw or ""
    match = pattern.search(text)
    if match is None:
        return text, None
    body = text[:match.start()].rstrip()
    value = " ".join((match[1] or "").split())
    if not value or (skip and value.casefold() in skip):
        return body, None
    return body, value[:limit]
