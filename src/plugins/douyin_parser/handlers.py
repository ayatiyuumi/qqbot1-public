"""douyin_parser 的响应器注册与回复逻辑。

集中放：格式化输出、下载图片字节和视频临时文件、合并转发，以及 on_message 响应器。

本插件的阅读主线：分享网址/卡片 → 还原作品编号 → 先解析分享页，未取得作品时回退到详情接口 → 统一作品字段 → 回复文字和媒体。
这里负责消息规则、响应器注册和 QQ 回复；抓取函数在同目录 parser.py。
装饰器在导入时完成注册，收到符合规则的消息后才执行业务函数。
"""

import os
# tempfile：在系统临时目录创建视频临时文件
import tempfile
from pathlib import Path

# httpx：发 HTTP 请求（下载封面 / 视频临时文件、捕获 HTTPError）
import httpx

from nonebot import on_message
from nonebot.adapters.onebot.v11 import (
    Bot,
    Message,
    MessageEvent,
    MessageSegment,
)
from nonebot.exception import FinishedException
from nonebot.log import logger
from nonebot.matcher import Matcher

from src.bot_core.interaction_text import cute_reply
from src.bot_core.parsed_share import (
    deduplicate,
    prepare_result,
    deliver_text_then_images,
    mark_delivered,
)
from src.bot_core.share_card import format_count, format_duration, format_publish_time
from src.bot_core.share_preview import text_reply
from src.bot_core.qq_files import unlink_temporary
from src.bot_core.qq_outbound import send_forward_nodes, send_text_images, text_nodes
from . import config, parser


# 第九部分：格式化输出 / 下载封面

def _fmt_count(n) -> str:
    return format_count(n or 0)


def _fmt_time(ts) -> str:
    return format_publish_time(ts, positive_only=True)


def _fmt_duration(seconds) -> str:
    return format_duration(seconds, positive_only=True)


def _format_info(info: dict) -> str:
    """把作品详情字典组织成一段文字。"""
    title = info.get("title") or info.get("desc") or "未知标题"
    author = info.get("author") or "未知"
    kind = "文章" if info.get("is_article") else ("图文" if info.get("is_images") else "视频")

    desc = " ".join((info.get("desc") or "").split())
    if len(desc) > config._MAX_DESC_LEN:
        desc = desc[:config._MAX_DESC_LEN] + "…"

    link = info.get("url") or ""

    lines = [
        f"抖音{kind}：{title}",
        f"作者：{author}",
    ]
    if info.get("create_time"):
        lines.append(f"发布时间：{_fmt_time(info.get('create_time'))}")
    if info.get("duration") and kind == "视频":
        lines.append(f"时长：{_fmt_duration(info.get('duration'))}")
    lines.append(
        f"点赞 {_fmt_count(info.get('digg'))}　评论 {_fmt_count(info.get('comment'))}　"
        f"分享 {_fmt_count(info.get('share'))}　收藏 {_fmt_count(info.get('collect'))}"
    )
    if info.get("play"):
        lines.append(f"播放 {_fmt_count(info.get('play'))}")
    if info.get("music"):
        lines.append(f"BGM：{info['music']}")
    if info.get("signature"):
        lines.append(f"作者简介：{info['signature']}")
    if info.get("is_article"):
        body = info.get("body") or ""
        lines.append("正文摘要：" + body[:config._MAX_DESC_LEN]
                     + ("…" if len(body) > config._MAX_DESC_LEN else ""))
        if info.get("article_partial"):
            lines.append("提示：平台只返回了部分正文。")
    if link:
        lines.append(f"链接：{link}")
    return "\n".join(lines)


async def _download_image(url: str):
    """下载图片，成功返回字节，失败返回 None（不影响发文字）。"""
    if not url or not url.startswith("http"):
        return None
    try:
        async with httpx.AsyncClient(timeout=config._TIMEOUT, follow_redirects=True) as client:
            resp = await client.get(url, headers=config._HEADERS)
        if resp.status_code == 200 and resp.content:
            return resp.content
    except httpx.HTTPError:
        pass
    return None


async def _download_to_temp(url: str, suffix: str = ".mp4"):
    """把大文件（视频）流式下载到本地临时文件，成功返回文件路径，失败返回 None。

    调用方需要在用完（发送完成）之后负责删除该临时文件，避免在磁盘上残留。
    """
    if not url or not url.startswith("http"):
        return None
    path = None
    # 只有完整下载成功的文件才交给发送函数；取消或下载失败时由本函数清理。
    completed = False
    try:
        fd, path = tempfile.mkstemp(suffix=suffix)
        os.close(fd)
        async with httpx.AsyncClient(
            timeout=config._DOWNLOAD_TIMEOUT, follow_redirects=True
        ) as client:
            async with client.stream("GET", url, headers=config._HEADERS) as resp:
                if resp.status_code != 200:
                    return None
                with open(path, "wb") as f:
                    async for chunk in resp.aiter_bytes():
                        f.write(chunk)
        # 防御：个别直链会 200 但返回空内容，这种临时文件也没用
        if os.path.getsize(path) == 0:
            return None
        completed = True
        return path
    except (httpx.HTTPError, OSError):
        return None
    finally:
        # CancelledError 会直接向上继续传播，但仍执行 finally，避免留下半截视频。
        if not completed and path:
            await _unlink_temp(path)


async def _unlink_temp(path: str) -> None:
    """发送超时后只重试回收文件，不重复上传视频。"""
    try:
        if not await unlink_temporary(Path(path)):
            logger.warning("[douyin] 临时视频仍被占用，暂时无法清理")
    except OSError as exc:
        logger.warning(f"[douyin] 清理临时视频失败：{type(exc).__name__}")


def _build_forward_text(info: dict) -> str:
    """拼「合并转发（聊天记录）」里的正文：标题 + 作者 + 链接。"""
    parts = []
    title = (info.get("title") or info.get("desc") or "").strip()
    author = (info.get("author") or "").strip()
    link = (info.get("url") or "").strip()
    if title:
        parts.append(title)
    if info.get("is_article"):
        body = (info.get("body") or "").strip()
        if body:
            parts.append(body)
        if info.get("article_partial"):
            parts.append("提示：平台只返回了部分正文。")
    if author:
        parts.append(f"作者：{author}")
    if link:
        parts.append(link)
    return "\n\n".join(parts)


async def _send_nodes_once(bot: Bot, event: MessageEvent, nodes: list) -> bool:
    if not nodes:
        return False
    try:
        await send_forward_nodes(bot, event, nodes)
        return True
    except Exception as exc:
        logger.warning(f"[douyin] 转发未确认，不再重发：{type(exc).__name__}")
        return False


async def _send_video_forward(bot: Bot, event: MessageEvent, nickname: str, text: str, url: str) -> bool:
    """保留独立视频转发入口。文字与视频单独提交，每项都只试一次。"""
    uid = int(bot.self_id)
    nodes = text_nodes(uid, nickname, text)
    path = await _download_to_temp(url, ".mp4") if url else None
    try:
        sent = await _send_nodes_once(bot, event, nodes)
        if not path:
            return sent
        video = MessageSegment.video(file=os.path.abspath(path))
        node = MessageSegment.node_custom(uid, nickname, Message(video))
        video_sent = await _send_nodes_once(bot, event, [node])
        return sent or video_sent
    finally:
        if path:
            await _unlink_temp(path)


async def _send_forward(bot: Bot, event: MessageEvent, info: dict) -> bool:
    """图文和文章只转发正文及配图。没有图片的文章仍按文章处理。"""
    try:
        nickname = (info.get("author") or "").strip() or "抖音作品"
        text = _build_forward_text(info)
        if info.get("is_images") or info.get("is_article"):
            urls = (info.get("images") or [])[:config._MAX_FORWARD_IMAGES] if info.get("is_images") else []
            return await send_text_images(bot, event, nickname, text, urls, _download_image)
        return await _send_video_forward(bot, event, nickname, text, info.get("video_url") or "")
    except Exception as exc:
        logger.warning(f"[douyin] 发送合并转发失败：{type(exc).__name__}")
        return False


async def _missing_link(event: MessageEvent, matcher: Matcher) -> None:
    """仅有分享口令时说明限制，避免猜测作品链接。"""
    code = next(parser._iter_article_share_codes(event), None)
    if code:
        await matcher.finish(cute_reply(
            f"识别到抖音文章口令：{code['title']}\n"
            "这段分享没有文章链接，目前暂时无法免费还原口令并读取正文。\n"
            "如果分享菜单提供“复制链接”，请把包含抖音网址的分享文本发来。\n"
            f"口令：{code['token']}",
            "info",
        ))
    await matcher.finish(cute_reply("没有找到可解析的抖音链接", "empty"))


async def _send_preview(event: MessageEvent, matcher: Matcher, info: dict) -> None:
    """先发简介，再按需发封面。文字已送达时，配图失败也不会触发重发。"""
    cover_url = info.get("cover") or ""
    if not cover_url and info.get("images"):
        cover_url = info["images"][0]
    cover = await _download_image(cover_url) if cover_url else None

    msg = text_reply(event, _format_info(info))
    try:
        await deliver_text_then_images(matcher, msg, [cover] if cover else [])
    except FinishedException:
        raise
    except Exception as exc:
        logger.warning(f"[douyin] 封面简介发送失败：{type(exc).__name__}")
        return await matcher.finish(cute_reply("已解析作品，但没有成功发出简介。", "error"))
    await matcher.finish()


# 第十部分：注册响应器 + 主处理函数

# on_message：任何消息都会先进过这里，由 rule=_has_douyin 判断是否含抖音内容。
# priority=10：与 bilibili / xiaohongshu 同级，比 AI 自然对话（priority 20）更早执行。
# block=True：一旦本插件处理完，就拦住后续更低的响应器（避免 AI 又回一遍）。
douyin = on_message(rule=parser._has_douyin, priority=10, block=True)


@douyin.handle()
@deduplicate("douyin")
async def handle_douyin(event: MessageEvent, matcher: Matcher, bot: Bot):
    """只处理第一条分享。视频仅发简介，文章或图文优先合并转发。"""
    url = parser.first_url(event)
    if not url:
        return await _missing_link(event, matcher)
    try:
        info = await parser._fetch_info(url)
    except httpx.HTTPError as exc:
        logger.warning(f"[douyin] 请求抖音页面出错：{type(exc).__name__}")
        return await matcher.finish(cute_reply("暂时无法读取抖音页面，请稍后重试。", "error"))
    except ValueError as exc:
        return await matcher.finish(cute_reply(str(exc), "error"))

    prepare_result("douyin", info)
    if info.get("is_images") or info.get("is_article"):
        if await _send_forward(bot, event, info):
            mark_delivered()
            return await matcher.finish()
        logger.warning("[douyin] 合并转发未能发出，改为发送封面简介")
    await _send_preview(event, matcher, info)
