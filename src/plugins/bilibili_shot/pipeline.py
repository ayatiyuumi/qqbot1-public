"""把截图线索收成 B 站候选稿件。

顺序：画面里的 BV/av → 标题/UP/弹幕搜索 → 番剧画面再走 trace.moe。
只由命令触发；这里不旁听普通群图，也不访问全站帧库。
"""

from __future__ import annotations

from dataclasses import dataclass, field

import httpx
from nonebot.log import logger
from src.plugins.bilibili_parser import config as bili_config
from src.plugins.bilibili_parser import parser as bili_parser

from . import config, image
from .clues import Clues, extract_clues, search_queries
from .search import Hit, search_bilibili, search_trace_moe


@dataclass
class ShotResult:
    hits: list[Hit] = field(default_factory=list)
    clues: Clues = field(default_factory=Clues)
    note: str = ""
    exact: bool = False
    anime: str = ""


def hit_from_view(result: dict, *, source: str, fallback_bvid: str = "") -> Hit:
    """把视频详情接口的统一结构收成搜索命中。"""
    link = str(result.get("link") or "")
    found = bili_config._BV_RE.search(link)
    bvid = found.group(0) if found else fallback_bvid
    if not link and bvid:
        link = f"https://www.bilibili.com/video/{bvid}"
    return Hit(
        bvid=bvid,
        title=str(result.get("title") or bvid or "未知标题"),
        author=str(result.get("author") or ""),
        url=link,
        cover=str(result.get("cover") or ""),
        source=source,
    )


async def _fetch_exact(clues: Clues) -> Hit | None:
    try:
        if clues.bv:
            result = await bili_parser._fetch_video("bvid", clues.bv)
            return hit_from_view(result, source=f"画面里的 {clues.bv}", fallback_bvid=clues.bv)
        if clues.av:
            result = await bili_parser._fetch_video("aid", clues.av)
            return hit_from_view(result, source=f"画面里的 av{clues.av}")
    except (ValueError, httpx.HTTPError, KeyError) as exc:
        logger.info(f"[bilibili-shot] 编号直查失败：{exc!r}")
    return None


async def _append_search(
    hits: list[Hit],
    seen: set[str],
    queries: list[str],
    *,
    source: str,
    extra: str = "",
) -> None:
    for query in queries:
        if len(hits) >= config.SEARCH_LIMIT:
            return
        for hit in await search_bilibili(query, source=source):
            if hit.bvid in seen:
                continue
            seen.add(hit.bvid)
            if extra:
                hit.extra = extra
            hits.append(hit)
            if len(hits) >= config.SEARCH_LIMIT:
                return


def format_result(result: ShotResult) -> str:
    """把候选列表收成给用户看的文字。"""
    lines: list[str] = []
    if result.hits:
        lines.append("从截图里读到了视频编号：" if result.exact else "从截图里找到这些候选：")
        for index, hit in enumerate(result.hits, 1):
            lines.append(f"{index}. {hit.title}")
            if hit.author:
                lines.append(f"   UP主：{hit.author}")
            if hit.source:
                lines.append(f"   来源：{hit.source}")
            if hit.extra:
                lines.append(f"   {hit.extra}")
            if hit.url:
                lines.append(f"   {hit.url}")
    if result.note:
        if lines:
            lines.append("")
        lines.append(result.note)
    return "\n".join(lines)


def _empty_note(clues: Clues, anime: str, extra: str) -> str:
    if anime:
        stamp = f" {extra}" if extra else ""
        return f"画面接近番剧《{anime}》{stamp}，但 B 站没有搜到对应投稿。{config.EMPTY_HINT}"
    if clues.bv or clues.av or clues.title or clues.up or clues.danmaku:
        return config.EMPTY_HINT
    return config.NO_CLUE_HINT


async def find_videos(image_bytes: bytes) -> ShotResult:
    """从一张截图走到 0～3 条 B 站候选。"""
    clues = await extract_clues(image_bytes)
    result = ShotResult(clues=clues)

    exact = await _fetch_exact(clues)
    if exact is not None:
        result.hits = [exact]
        result.exact = True
        return result

    hits: list[Hit] = []
    seen: set[str] = set()
    await _append_search(hits, seen, search_queries(clues), source="B站搜索")

    anime_extra = ""
    jpeg, _mime = image.preprocess_jpeg(image_bytes)
    if clues.is_anime_frame or not hits:
        titles, extra, similarity = await search_trace_moe(jpeg)
        if titles and similarity >= config.TRACE_MOE_MIN_SIMILARITY:
            result.anime = titles[0]
            anime_extra = extra
            await _append_search(hits, seen, titles, source="番剧画面", extra=extra)

    result.hits = hits
    if not hits:
        result.note = _empty_note(clues, result.anime, anime_extra)
    return result
