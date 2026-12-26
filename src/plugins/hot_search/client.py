"""向微博、百度公开接口拉实时热搜，收成短卡片。

接口不经 ai_chat，不配密钥。命令触发，不做定时推送。
国内站点直连（trust_env=False），避免本机代理把微博/百度拦掉。
"""

from __future__ import annotations

import time

import httpx

from src.bot_core.response_values import positive_number

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36"
)
TIMEOUT_SECONDS = 10.0
CACHE_SECONDS = 180.0
MAX_ITEMS = 10
MAX_TITLE = 36
DEFAULT_SOURCE = "weibo"

SOURCES = {
    "weibo": {
        "label": "微博",
        "url": "https://weibo.com/ajax/side/hotSearch",
        "params": None,
        "referer": "https://weibo.com/",
    },
    "baidu": {
        "label": "百度",
        "url": "https://top.baidu.com/api/board",
        "params": {"platform": "pc", "tab": "realtime"},
        "referer": "https://top.baidu.com/board?tab=realtime",
    },
}

_ALIASES = {
    "微博": "weibo",
    "weibo": "weibo",
    "wb": "weibo",
    "新浪": "weibo",
    "sina": "weibo",
    "百度": "baidu",
    "baidu": "baidu",
    "bd": "baidu",
}
_USAGE = {"帮助", "help", "?", "用法", "来源"}
_LABELS = {"热", "沸", "新", "爆"}
_cache: dict[str, tuple[float, str]] = {}


def reset_for_tests() -> None:
    _cache.clear()


def parse_source(raw: str) -> dict:
    """空参数默认微博；微博/百度或其英文名指定来源；其它走用法。"""
    text = " ".join((raw or "").split())
    if not text:
        return {"mode": "list", "source": DEFAULT_SOURCE}
    lowered = text.casefold()
    if text in _USAGE or lowered in _USAGE:
        return {"mode": "usage"}
    source = _ALIASES.get(text) or _ALIASES.get(lowered)
    if source:
        return {"mode": "list", "source": source}
    return {"mode": "usage"}


def _clip_title(text: str) -> str:
    raw = " ".join((text or "").split())
    if len(raw) <= MAX_TITLE:
        return raw
    return raw[: MAX_TITLE - 1].rstrip() + "…"


def _as_int(value: object) -> int:
    if isinstance(value, int) and not isinstance(value, bool):
        return max(value, 0)
    raw = value.strip().replace(",", "") if isinstance(value, str) else value
    return int(positive_number(raw) or 0)


def _label_of(item: dict) -> str:
    for key in ("label_name", "icon_desc", "newHotName", "small_icon_desc"):
        label = str(item.get(key) or "").strip()
        if label in _LABELS:
            return label
    return ""


def _row(item: dict) -> dict | None:
    if item.get("is_ad") or item.get("isTop") or item.get("is_ai_board"):
        return None
    title = _clip_title(str(item.get("word") or item.get("query") or ""))
    if not title:
        return None
    heat = _as_int(item.get("num") if "num" in item else item.get("hotScore"))
    return {"title": title, "label": _label_of(item), "heat": heat}


def parse_weibo(payload: object) -> list[dict] | None:
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        return None
    blob = data.get("realtime")
    if not isinstance(blob, list):
        return None
    rows: list[dict] = []
    for item in blob:
        if not isinstance(item, dict):
            continue
        row = _row(item)
        if row is None:
            continue
        rows.append(row)
        if len(rows) >= MAX_ITEMS:
            break
    return rows or None


def _walk_baidu(blob: object) -> list[dict]:
    rows: list[dict] = []
    if isinstance(blob, dict):
        if blob.get("word") or blob.get("query"):
            rows.append(blob)
        for key in ("cards", "content", "topContent"):
            rows.extend(_walk_baidu(blob.get(key)))
    elif isinstance(blob, list):
        for item in blob:
            rows.extend(_walk_baidu(item))
    return rows


def parse_baidu(payload: object) -> list[dict] | None:
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        return None
    rows: list[dict] = []
    seen: set[str] = set()
    for item in _walk_baidu(data):
        row = _row(item)
        if row is None or row["title"] in seen:
            continue
        seen.add(row["title"])
        rows.append(row)
        if len(rows) >= MAX_ITEMS:
            break
    return rows or None


def format_heat(value: int) -> str:
    if value >= 100_000_000:
        text = f"{value / 100_000_000:.1f}亿"
        return text.replace(".0亿", "亿")
    if value >= 10_000:
        wan = value / 10_000
        if wan >= 100:
            return f"{int(wan)}万"
        if wan >= 10:
            return f"{wan:.0f}万"
        return f"{wan:.1f}万".replace(".0万", "万")
    if value > 0:
        return str(value)
    return ""


def format_card(source: str, rows: list[dict]) -> str:
    label = SOURCES[source]["label"]
    lines = [f"【热搜 · {label}】"]
    for index, row in enumerate(rows, 1):
        bits = [f"{index}. {row['title']}"]
        if row.get("label"):
            bits.append(str(row["label"]))
        heat = format_heat(int(row.get("heat") or 0))
        if heat:
            bits.append(heat)
        lines.append(" ".join(bits))
    return "\n".join(lines)


def usage_text() -> str:
    return "发 /热搜 看微博实时热搜。也可以 /热搜 百度。"


def parse_payload(source: str, payload: object) -> list[dict] | None:
    if source == "weibo":
        return parse_weibo(payload)
    if source == "baidu":
        return parse_baidu(payload)
    return None


async def fetch_card(
    source: str,
    *,
    http: httpx.AsyncClient | None = None,
    now: float | None = None,
) -> str:
    if source not in SOURCES:
        return usage_text()
    stamp = time.time() if now is None else now
    cached = _cache.get(source)
    if cached and stamp - cached[0] < CACHE_SECONDS:
        return cached[1]

    spec = SOURCES[source]
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/json",
        "Referer": spec["referer"],
    }
    own_client = http is None
    client = http or httpx.AsyncClient(
        timeout=TIMEOUT_SECONDS, follow_redirects=True, trust_env=False,
    )
    try:
        resp = await client.get(spec["url"], headers=headers, params=spec["params"])
    except httpx.TimeoutException:
        return "热搜接口超时，稍后再试。"
    except httpx.HTTPError:
        return "热搜暂时连不上，稍后再试。"
    finally:
        if own_client:
            await client.aclose()
    if resp.status_code >= 400:
        return "热搜暂时不可用，稍后再试。"
    try:
        payload = resp.json()
    except Exception:
        return "没看懂热搜返回的数据。"
    rows = parse_payload(source, payload)
    if not rows:
        return "这次没查到热搜。"
    text = format_card(source, rows)
    _cache[source] = (stamp, text)
    return text
