"""向中文维基「On this day」拉当天大事，收成短卡片。

接口是 Wikimedia REST，不经 ai_chat，不配密钥。
参考 nonebot-plugin-today-in-history 的命令形态，不做定时推送。
"""

from __future__ import annotations

import re
from datetime import date

import httpx

from src.bot_core.beijing_time import BEIJING as BEIJING, beijing_today as beijing_today

API = "https://zh.wikipedia.org/api/rest_v1/feed/onthisday/events/{month:02d}/{day:02d}"
USER_AGENT = "qqbot1-today-history/1.0 (NoneBot2; history card)"
TIMEOUT_SECONDS = 12.0
MAX_EVENTS = 6
MAX_TEXT = 72

_MD = re.compile(r"^\s*(\d{1,2})[-./月](\d{1,2})日?\s*$")


def parse_month_day(raw: str, *, today: date | None = None) -> tuple[int, int] | None:
    """空参数用今天；接受 10-30、10.30、10/30、10月30日。"""
    text = (raw or "").strip()
    if not text:
        day = today or beijing_today()
        return day.month, day.day
    match = _MD.match(text)
    if not match:
        return None
    month, day = int(match.group(1)), int(match.group(2))
    for year in (2000, 2001):
        try:
            date(year, month, day)
            return month, day
        except ValueError:
            continue
    return None


def parse_events(payload: object) -> list[dict]:
    blob = payload.get("events") if isinstance(payload, dict) else None
    rows: list[dict] = []
    for item in blob or []:
        if not isinstance(item, dict):
            continue
        year = item.get("year")
        text = " ".join(str(item.get("text") or "").split())
        if year is None or not text:
            continue
        try:
            year_i = int(year)
        except (TypeError, ValueError):
            continue
        rows.append({"year": year_i, "text": text[:MAX_TEXT]})
    rows.sort(key=lambda row: row["year"], reverse=True)
    return rows[:MAX_EVENTS]


def format_card(month: int, day: int, rows: list[dict]) -> str:
    title = f"【历史上的今天 · {month}月{day}日】"
    if not rows:
        return title + "\n暂时没查到这一天的条目。"
    lines = [title]
    for row in rows:
        lines.append(f"{row['year']}年  {row['text']}")
    return "\n".join(lines)


async def fetch_history(month: int, day: int, *, http: httpx.AsyncClient | None = None) -> str:
    url = API.format(month=month, day=day)
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    own_client = http is None
    client = http or httpx.AsyncClient(timeout=TIMEOUT_SECONDS, follow_redirects=True)
    try:
        resp = await client.get(url, headers=headers)
    except httpx.TimeoutException:
        return "历史上的今天接口超时，稍后再试。"
    except httpx.HTTPError:
        return "历史上的今天暂时连不上，稍后再试。"
    finally:
        if own_client:
            await client.aclose()
    if resp.status_code >= 400:
        return "历史上的今天暂时不可用，稍后再试。"
    try:
        payload = resp.json()
    except Exception:
        return "没看懂历史上的今天返回的数据。"
    rows = parse_events(payload)
    return format_card(month, day, rows)
