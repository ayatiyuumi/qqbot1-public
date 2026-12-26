"""无需加载插件即可读取 QQ 分享卡片和网页内嵌的 JSON。"""

from collections import deque
from collections.abc import Callable, Iterable, Iterator
from datetime import datetime
import json
import math
import re
from typing import TypeVar
from urllib.parse import urlsplit

from src.bot_core.qq_segments import segment_data, segment_type


_T = TypeVar("_T")

# 卡片识别、文字识别和去重必须剥掉相同的句末标点，否则同一分享会被当成多条。
SHARE_URL_RE = re.compile(r"https?://[^\s\u4e00-\u9fff\u3000-\u303f\uff00-\uffef'\"<>]+", re.I)
TRAILING_PUNCT = ")]}>\"'。！？!?，,；;：:…."


def link_host(url: object) -> str:
    """从完整分享链接取得真正的主机名。无效端口、凭据或非网页地址不参与匹配。"""
    if not isinstance(url, str):
        return ""
    try:
        parts = urlsplit(url.strip())
        if (parts.scheme not in {"http", "https"} or parts.username is not None
                or parts.port not in {None, 80, 443}):
            return ""
        return parts.hostname or ""
    except ValueError:
        return ""


def first_reference(
    cards: Iterable[str],
    texts: Iterable[str],
    from_card: Callable[[str], _T | None],
    from_text: Callable[[str], Iterable[_T]],
) -> _T | None:
    """一个平台只解析一条时，先看卡片，跳过其他平台的链接，再按文字顺序寻找。"""
    for url in cards:
        ref = from_card(url)
        if ref is not None:
            return ref
    for text in texts:
        for ref in from_text(text):
            return ref
    return None


def strings_in(value: object, depth: int = 0, *, max_depth: int | None = None) -> Iterator[str]:
    """按原顺序取嵌套值。使用显式栈，跳过循环引用，保留不同位置出现的相同内容。"""
    if max_depth is not None and depth > max_depth:
        return
    if isinstance(value, str):
        yield value
        return
    stack = [(iter((value,)), None)]
    active = set()
    while stack:
        children, parent = stack[-1]
        try:
            current = next(children)
        except StopIteration:
            stack.pop()
            active.discard(parent)
            continue
        if isinstance(current, str):
            yield current
        elif isinstance(current, (dict, list, tuple)) and id(current) not in active:
            if max_depth is not None and depth + len(stack) > max_depth:
                continue
            active.add(id(current))
            values = current.values() if isinstance(current, dict) else current
            stack.append((iter(values), id(current)))


def dicts_by_level(root: object) -> Iterator[dict]:
    """从外到内读取页面对象。同层按原顺序，同一对象最多访问一次。"""
    pending = deque([root])
    seen = set()
    while pending:
        node = pending.popleft()
        if not isinstance(node, dict) or id(node) in seen:
            continue
        seen.add(id(node))
        yield node
        for value in node.values():
            if isinstance(value, dict):
                pending.append(value)
            elif isinstance(value, list):
                pending.extend(item for item in value if isinstance(item, dict))


def dict_at(value: object, *keys: str) -> dict:
    """读取网页 JSON 的某一层对象。路径中有字段缺失，或实际收到列表等类型时返回空字典。"""
    for key in keys:
        if not isinstance(value, dict):
            return {}
        value = value.get(key)
    return value if isinstance(value, dict) else {}


def preview_strings(value: object, depth: int = 0) -> Iterator[str]:
    """通用预览和视频号插件保留八层的读取上限。"""
    yield from strings_in(value, depth, max_depth=8)


def card_payload(value: object) -> dict:
    """QQ 可能给出已解析的字典，也可能给出 JSON 字符串。"""
    if isinstance(value, str):
        # 普通网址、标题和数组都不会解析出卡片字典。
        if not value.lstrip().startswith("{"):
            return {}
        try:
            value = json.loads(value)
        except (ValueError, TypeError, RecursionError):
            return {}
    return value if isinstance(value, dict) else {}


def card_urls(value: object) -> Iterator[str]:
    """先取小程序的 qqdocurl 和 url，再取新闻卡片的 jumpUrl。原文交给各平台清洗。"""
    meta = card_payload(value).get("meta")
    if not isinstance(meta, dict):
        return
    for section, key in (("detail_1", "qqdocurl"), ("detail_1", "url"), ("news", "jumpUrl")):
        fields = meta.get(section)
        if isinstance(fields, dict):
            url = fields.get(key)
            if isinstance(url, str) and url.strip():
                yield url


def message_card_urls(
    message: Iterable[object],
    extract: Callable[[object], Iterable[str]],
    *,
    expand: Callable[[str], Iterable[str]] | None = None,
    all_segments: bool = False,
) -> Iterator[str]:
    """按消息顺序取卡片。默认只看 JSON，其他消息段是否可用由平台决定。"""
    for segment in message:
        data = segment_data(segment)
        if data is None:
            continue
        kind = segment_type(segment)
        if all_segments or kind == "json":
            # 有的实现直接提供 meta，有的把 JSON 字符串放在 data 的字段中。
            yield from extract(data)
            for value in data.values():
                yield from extract(value)
        elif expand is not None and kind in ("xml", "share"):
            for value in strings_in(data):
                yield from expand(value)


def format_count(n: object, *, fractional: bool = False, invalid: str | None = None) -> str:
    """计数达到一万或一亿时缩写。小红书可以返回小数，小黑盒省略无效字段。"""
    fallback = "未知" if invalid is None else invalid
    try:
        value = float(n) if fractional else int(n)
        if not math.isfinite(value):
            return fallback
    except (TypeError, ValueError, OverflowError):
        # 有的平台直接给出“已隐藏”等文字。
        if invalid is not None or not isinstance(n, str):
            return fallback
        label = n.strip().lower().lstrip("+-")
        return fallback if label in {"", "nan", "inf", "infinity"} else n
    if value >= 100_000_000:
        return f"{value / 100_000_000:.1f}亿"
    if value >= 10_000:
        return f"{value / 10_000:.1f}万"
    return f"{value or 0:.0f}" if fractional else str(value)


def format_duration(seconds: object, *, positive_only: bool = False) -> str:
    """按分秒或时分秒显示视频时长。抖音用零表示未取得时长。"""
    try:
        seconds = int(seconds or 0)
    except (TypeError, ValueError, OverflowError):
        seconds = 0
    if seconds < 0 or (positive_only and seconds == 0):
        return "未知"
    hours, rest = divmod(seconds, 3600)
    minutes, seconds = divmod(rest, 60)
    clock = f"{minutes:02d}:{seconds:02d}"
    return f"{hours}:{clock}" if hours else clock


def format_publish_time(ts: object, *, positive_only: bool = False) -> str:
    """发布秒数按机器本地时区显示。只把正数当有效时间的平台须明确指定。"""
    try:
        seconds = int(ts)
        if positive_only and seconds <= 0:
            return "未知"
        return datetime.fromtimestamp(seconds).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OverflowError, OSError):
        return "未知"


def loads_page_state(text: str):
    """把「可能是 JS 对象字面量」的文本安全地解析成 Python 对象。

    JS 里合法的 undefined / NaN / Infinity 不是合法 JSON，先替换成 null。
    """
    if not isinstance(text, str):
        return None
    # 完整双引号字符串先匹配并原样保留；只将字符串外的 JS 特殊值转成 null。
    # 否则作品正文里出现 “undefined” 或 “NaN” 也会被误改。
    text = re.sub(
        r'"(?:\\.|[^"\\])*"|\b(?:undefined|NaN|Infinity)\b',
        lambda match: match.group(0) if match.group(0).startswith('"') else "null",
        text,
    )
    try:
        return json.loads(text)
    except (ValueError, TypeError, RecursionError):
        return None


def extract_js_object(page_html: str, marker: str) -> dict | None:
    """取网页标记后的第一个对象。只读取数据，不运行页面脚本。"""
    index = page_html.find(marker)
    if index < 0:
        return None
    start = page_html.find("{", index)
    if start < 0:
        return None

    # 只数引号外的花括号。字符串中的转义引号和右括号都不能提前结束对象。
    depth = 0
    quote = None
    escaped = False
    for i in range(start, len(page_html)):
        ch = page_html[i]
        if quote:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == quote:
                quote = None
        elif ch in ('"', "'"):
            quote = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                data = loads_page_state(page_html[start:i + 1])
                return data if isinstance(data, dict) else None
    return None
