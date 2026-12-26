"""AI 聊天的网页工具结果。这里只整理已有响应和来源，不发起网络请求。"""

import re
from urllib.parse import parse_qsl, urlsplit

from . import config

FETCH_URL_RE = re.compile(r"^https?://[^\s\[\]<>]{4,400}$", re.I)


def valid_web_url(value: object) -> bool:
    """必须有可解析的主机和端口，不能携带登录凭证或截断关键参数。"""
    if not isinstance(value, str) or len(value) > 400 or not FETCH_URL_RE.fullmatch(value):
        return False
    try:
        parts = urlsplit(value)
        return bool(parts.hostname and parts.username is None and parts.port != 0 and "\\" not in value)
    except ValueError:
        return False


def _page_key(url: str) -> tuple:
    """同一路径上的 ?id=1 和 ?id=2 可能是不同文章。忽略锚点和参数排列顺序。"""
    parts = urlsplit(url)
    default_port = 443 if parts.scheme == "https" else 80
    port = None if parts.port == default_port else parts.port
    params = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
              if not k.lower().startswith("utm_")]
    return parts.hostname, port, parts.path.rstrip("/"), tuple(sorted(params))


def _same_page(source_url: str, urls: dict) -> bool:
    if not valid_web_url(source_url):
        return False
    requested = _page_key(source_url)
    return any(valid_web_url(url) and _page_key(url) == requested for url in urls)


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _items(value: object):
    if isinstance(value, list):
        yield from (item for item in value if isinstance(item, dict))


def native_result(data: dict, source_url: str | None) -> str | None:
    """要求已完成的工具调用、正文和有效引用同时存在。"""
    if not isinstance(data, dict) or data.get("status") not in (None, "completed"):
        return None
    output = data.get("output")
    if not any(item.get("type") == "web_search_call" and item.get("status") in (None, "completed")
               for item in _items(output)):
        return None
    text, urls = [], {}
    for item in _items(output):
        if item.get("type") != "message" or item.get("status") not in (None, "completed"):
            continue
        for part in _items(item.get("content")):
            body = _text(part.get("text"))
            if part.get("type") != "output_text" or not body:
                continue
            text.append(body)
            for annotation in _items(part.get("annotations")):
                cite = annotation.get("url")
                if valid_web_url(cite):
                    urls[cite] = None
    if not text or not urls:
        return None
    ordered = list(urls)
    if source_url:
        if not _same_page(source_url, urls):
            return None
        # 用户指定的文章即使出现在第 5 条引用以后，也应保留在展示的来源里。
        requested = _page_key(source_url)
        ordered.sort(key=lambda url: _page_key(url) != requested)
    return "\n".join(text) + "\n来源：" + " ".join(ordered[:4])


def web_has_result(value: str) -> bool:
    """判断已格式化的工具返回是否包含可交给模型的资料。"""
    if not isinstance(value, str):
        return False
    first_line, _, body = value.partition("\n")
    return bool(body.strip()) and (
        (first_line.startswith("网页搜索") and first_line.endswith("结果："))
        or (first_line.startswith("网页抓取") and first_line.endswith("："))
    )


def format_search_results(results: list, *, query: str) -> str:
    """把 Search API 的 results 收成给模型看的短文。"""
    lines = [f"网页搜索「{query}」结果："]
    used = 0
    for item in _items(results):
        title = _text(item.get("title"))
        url = _text(item.get("url"))
        summary = _text(item.get("summary")) or _text(item.get("snippet"))
        if not title and not summary:
            continue
        title = title[:240] or "无标题"
        if len(summary) > 400:
            summary = summary[:400].rstrip() + "…"
        site = _text(item.get("site_name"))[:80]
        date = _text(item.get("date"))
        meta = " · ".join(part for part in (site, date[:10] if date else "") if part)
        used += 1
        head = f"{used}. {title}"
        if meta:
            head = f"{head}（{meta}）"
        lines.append(head)
        if summary:
            lines.append(summary)
        if valid_web_url(url):
            lines.append(url)
        if used >= int(getattr(config, "WEB_SEARCH_COUNT", 5) or 5):
            break
    if used == 0:
        return f"网页搜索「{query}」没有可用结果。不确定就直说，不要编造。"
    lines.append("根据以上结果回答；不要再写 [SEARCH:]。不要说不能联网。")
    return "\n".join(lines)


def format_fetch_result(payload: object, *, url: str) -> str:
    """把 Fetch API 的正文收成给模型看的短文。"""
    title = ""
    content = _text(payload)
    if isinstance(payload, dict):
        for part in (payload, payload.get("data")):
            if not isinstance(part, dict):
                continue
            title = title or _text(part.get("title"))[:240]
            content = _text(part.get("content")) or _text(part.get("text")) or _text(part.get("markdown"))
            if content:
                break
    if not content:
        return f"抓取网页「{url}」没有可用正文。不确定就直说，不要编造。"
    if len(content) > 4000:
        content = content[:4000].rstrip() + "…"
    lines = [f"网页抓取「{url}」："]
    if title:
        lines.append(title)
    lines.append(content)
    lines.append("根据以上正文回答；不要再写 [FETCH:] 或 [SEARCH:]。不要说不能联网。")
    return "\n".join(lines)
