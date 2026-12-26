"""向 wttr.in 查实时天气，解析一行文本，不渲染网页。

wttr.in 是公开天气源（nonebot-plugin-weather-lite 同类）。自定义 format 拿纯文本，
避免浏览器 HTML。城市名会做 URL 编码；含网址或斜杠的输入直接拒绝。
"""

from __future__ import annotations

from urllib.parse import quote

import httpx

from src.bot_core.query_session import clip_location

from . import config

WTTR_HOST = "https://wttr.in"
# 地点|表情|状况|气温|体感|湿度|风|降水
WTTR_FORMAT = "%l|%c|%C|%t|%f|%h|%w|%p"
USER_AGENT = "qqbot1-weather/1.0 (wttr.in)"


def clip_city(raw: str) -> str:
    return clip_location(raw, config.MAX_CITY_CHARS)


def parse_wttr_line(text: str) -> dict | None:
    """把 wttr 自定义 format 拆成字段；无法识别时返回 None。"""
    body = (text or "").strip()
    if not body or "<html" in body.casefold() or body.casefold().startswith("unknown location"):
        return None
    if body.casefold().startswith("error"):
        return None
    parts = [p.strip() for p in body.split("|")]
    if len(parts) < 8:
        return None
    location, emoji, condition, temp, feels, humidity, wind, precip = parts[:8]
    if not location or location.casefold().startswith("unknown") or not (condition or temp):
        return None
    return {
        "location": location,
        "emoji": emoji,
        "condition": condition,
        "temp": temp,
        "feels": feels,
        "humidity": humidity,
        "wind": wind,
        "precip": precip,
    }


def format_card(parsed: dict) -> str:
    """群聊用的短天气卡片。"""
    return (
        f"【天气 · {parsed['location']}】\n"
        f"{parsed['emoji']} {parsed['condition']}  {parsed['temp']}（体感 {parsed['feels']}）\n"
        f"湿度 {parsed['humidity']} · 风 {parsed['wind']} · 降水 {parsed['precip']}"
    )


async def fetch_weather(city: str, *, http: httpx.AsyncClient | None = None) -> str:
    """成功返回以【天气 开头的卡片；失败返回说明文字，不抛给命令层。"""
    city = clip_city(city)
    if not city:
        return "城市名无效。发 /天气 上海 这样查。"
    url = f"{WTTR_HOST}/{quote(city)}"
    params = {"lang": "zh-cn", "format": WTTR_FORMAT}
    headers = {"User-Agent": USER_AGENT, "Accept": "text/plain"}
    own_client = http is None
    client = http or httpx.AsyncClient(timeout=config.TIMEOUT_SECONDS, follow_redirects=True)
    try:
        resp = await client.get(url, params=params, headers=headers)
    except httpx.TimeoutException:
        return "天气接口超时，稍后再试。"
    except httpx.HTTPError:
        return "天气接口暂时连不上，稍后再试。"
    finally:
        if own_client:
            await client.aclose()
    if resp.status_code == 404:
        return f"没找到「{city}」这座城。换个城市名再试？"
    if resp.status_code >= 400:
        return "天气接口暂时不可用，稍后再试。"
    parsed = parse_wttr_line(resp.text)
    if parsed is None:
        return f"没看懂「{city}」的天气结果。换个城市名再试？"
    return format_card(parsed)
