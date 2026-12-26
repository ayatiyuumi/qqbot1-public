"""B 站关键词搜索与 trace.moe 番剧帧检索。"""

from __future__ import annotations

import re
from dataclasses import dataclass

import httpx
from nonebot.log import logger

from src.bot_core.browser_cookies import cookie_header
from src.bot_core.share_card import dict_at
from src.plugins.bilibili_parser import config as bili_config

from . import config


@dataclass
class Hit:
    bvid: str
    title: str
    author: str = ""
    url: str = ""
    cover: str = ""
    source: str = ""
    extra: str = ""


_TAG_RE = re.compile(r"<[^>]+>")


def strip_html(text: str) -> str:
    return " ".join(_TAG_RE.sub("", text or "").split())


def _headers() -> dict[str, str]:
    headers = dict(bili_config._HEADERS)
    cookie = (cookie_header("BILIBILI_COOKIE") or "").strip()
    if cookie:
        headers["Cookie"] = cookie
    return headers


def _cover(url: str) -> str:
    url = (url or "").strip()
    if url.startswith("//"):
        return "https:" + url
    return url


def hits_from_search_payload(data: object, *, source: str, limit: int = 3) -> list[Hit]:
    """把搜索接口 JSON 收成去重后的稿件列表。"""
    if not isinstance(data, dict) or data.get("code") != 0:
        return []
    rows = ((data.get("data") or {}) if isinstance(data.get("data"), dict) else {}).get("result") or []
    hits: list[Hit] = []
    seen: set[str] = set()
    if not isinstance(rows, list):
        return []
    for row in rows:
        if not isinstance(row, dict):
            continue
        bvid = str(row.get("bvid") or "").strip()
        if not bili_config._BV_RE.fullmatch(bvid) or bvid in seen:
            continue
        seen.add(bvid)
        title = strip_html(str(row.get("title") or ""))
        author = str(row.get("author") or "").strip()
        hits.append(Hit(
            bvid=bvid,
            title=title or bvid,
            author=author,
            url=f"https://www.bilibili.com/video/{bvid}",
            cover=_cover(str(row.get("pic") or "")),
            source=source,
        ))
        if len(hits) >= limit:
            break
    return hits


async def search_bilibili(keyword: str, *, source: str = "B站搜索") -> list[Hit]:
    keyword = " ".join((keyword or "").split())
    if len(keyword) < 2:
        return []
    try:
        async with httpx.AsyncClient(
            timeout=float(config.SEARCH_TIMEOUT),
            follow_redirects=True,
            trust_env=False,
        ) as client:
            resp = await client.get(
                "https://api.bilibili.com/x/web-interface/search/type",
                params={"search_type": "video", "keyword": keyword},
                headers=_headers(),
            )
        if resp.status_code != 200:
            logger.warning(f"[bilibili-shot] 搜索 HTTP {resp.status_code}")
            return []
        return hits_from_search_payload(resp.json(), source=source, limit=config.SEARCH_LIMIT)
    except Exception as exc:
        logger.warning(f"[bilibili-shot] 搜索失败：{exc!r}")
        return []


def _anime_names(anilist: dict) -> list[str]:
    names = dict_at(anilist, "title")
    candidates = [names.get(key) for key in ("native", "romaji", "english")]
    synonyms = anilist.get("synonyms")
    if isinstance(synonyms, list):
        candidates.extend(synonyms[:3])
    titles = (str(item or "").strip() for item in candidates)
    return list(dict.fromkeys(title for title in titles if title))


def _episode_stamp(best: dict) -> str:
    episode = best.get("episode")
    try:
        start = float(best.get("from") or 0)
        minutes, seconds = divmod(int(start), 60)
        stamp = f"{minutes}:{seconds:02d}"
    except (TypeError, ValueError, OverflowError):
        stamp = ""
    bits = []
    if episode not in (None, "", 0):
        bits.append(f"第{episode}集")
    if stamp:
        bits.append(stamp)
    return " ".join(bits)


def anime_titles(payload: object) -> tuple[list[str], str, float]:
    """从 trace.moe 结果取出候选番名、时间说明和最高相似度。"""
    rows = dict_at(payload).get("result")
    if not isinstance(rows, list) or not rows:
        return [], "", 0.0
    best = dict_at(rows[0])
    try:
        similarity = float(best.get("similarity") or 0)
    except (TypeError, ValueError, OverflowError):
        similarity = 0.0
    return _anime_names(dict_at(best, "anilist")), _episode_stamp(best), similarity


async def search_trace_moe(image_jpeg: bytes) -> tuple[list[str], str, float]:
    if not image_jpeg:
        return [], "", 0.0
    try:
        async with httpx.AsyncClient(timeout=float(config.TRACE_TIMEOUT), follow_redirects=True) as client:
            resp = await client.post(
                config.TRACE_MOE_URL,
                params={"cutBorders": "1", "anilistInfo": "1"},
                content=image_jpeg,
                headers={"Content-Type": "image/jpeg"},
            )
        if resp.status_code != 200:
            logger.warning(f"[bilibili-shot] trace.moe HTTP {resp.status_code}")
            return [], "", 0.0
        return anime_titles(resp.json())
    except Exception as exc:
        logger.warning(f"[bilibili-shot] trace.moe 失败：{exc!r}")
        return [], "", 0.0
