"""引用 QQ 视频、公开视频分享，或使用当前会话的最近视频。

主线：handle_gif 读命令参数 → video_source 选取视频 → 公共 video_gif.convert_url 下载与转码。
来源优先来自引用或当前消息；无引用时才使用当前群/私聊的最近视频，避免串到别的会话。
bili_video 只补取播放信息，具体临时文件与 FFmpeg 清理在 src/bot_core/video_gif.py。
"""
import re

import httpx
from nonebot import on_command
from nonebot.adapters.onebot.v11 import Message, MessageEvent, MessageSegment
from nonebot.matcher import Matcher
from nonebot.params import CommandArg

from src.bot_core import health, parsed_share, platform_media, video_gif
from src.bot_core.interaction_text import cute_reply
from src.bot_core.share_card import SHARE_URL_RE, TRAILING_PUNCT, link_host
from src.bot_core.share_preview import message_values

QQ_VIDEO_DOMAINS = ("qq.com", "qpic.cn", "gtimg.com", "gtimg.cn", "myqcloud.com")

gif = on_command("转gif", aliases={"videogif", "转GIF", "视频转GIF", "视频转gif"}, priority=5, block=True)


def _qq_video(message: Message) -> str | None:
    """有直接视频时，地址无效也不回退其他消息。"""
    for segment in message:
        if segment.type != "video":
            continue
        url = str(segment.data.get("url") or segment.data.get("file") or "")
        if not url.startswith(("http://", "https://")):
            raise ValueError("引用的视频没有可下载地址，请重新发送视频")
        host = link_host(url)
        if not any(host == domain or host.endswith("." + domain) for domain in QQ_VIDEO_DOMAINS):
            raise ValueError("引用视频的地址不属于 QQ 视频服务，请重新发送视频")
        return url
    return None


async def _resolve_cached(cached: parsed_share.ParsedShare) -> parsed_share.ParsedShare:
    # B 站普通预览不下载视频，用户明确请求 GIF 时才补取播放地址。
    if not cached.video_url and cached.platform == "bilibili":
        return await bili_video(cached.url)
    return cached


async def _shared_video(scope: tuple, text: str) -> parsed_share.ParsedShare | None:
    urls = [match[0].rstrip(TRAILING_PUNCT) for match in SHARE_URL_RE.finditer(text)]
    for url in urls:
        cached = parsed_share.cache.video(scope, url)
        if cached:
            return await _resolve_cached(cached)
        for platform in platform_media.HOSTS:
            if platform_media.classify(platform, url):
                result = await platform_media.fetch(platform, url)
                if not result.video_url:
                    raise ValueError("这个作品暂无可下载的普通视频地址")
                return result
        identity = parsed_share.canonical_url(url)
        if re.fullmatch(r"bilibili:(?:BV[A-Za-z0-9]{10}|av\d+)", identity, re.I) or link_host(url) == "b23.tv":
            return await bili_video(url)
    if urls:
        raise ValueError("这条分享暂无可用视频；请引用 QQ 视频，或先成功解析视频分享")
    match = re.search(r"(?<![A-Za-z0-9_])(BV[A-Za-z0-9]{10}|av\d+)(?![A-Za-z0-9_])", text)
    if match:
        return await bili_video("https://www.bilibili.com/video/" + match[1])
    return None


async def video_source(event):
    """优先引用或当前消息，只有没有引用也没有链接时才用本会话最近的视频。"""
    reply = getattr(event, "reply", None)
    message = reply.message if reply is not None else event.get_message()
    if url := _qq_video(message):
        return url, None, "", ""
    scope = parsed_share.scope_for(event)
    selected = await _shared_video(scope, message_values(message))
    if selected is None and reply is None:
        cached = parsed_share.cache.video(scope)
        if cached:
            selected = await _resolve_cached(cached)
    if selected is None:
        raise ValueError("请引用一条 QQ 视频或视频分享后发送 /转gif 5 3")
    return selected.video_url, selected.duration, selected.platform, selected.video_protocol


async def bili_video(url):
    """使用受限yt-dlp子进程补取B站播放信息，返回统一视频对象，不在这里下载完整视频。"""
    import json
    import sys
    from src.bot_core.media_process import run_process
    from src.proxy_access import first_available_proxy
    if link_host(url) not in {"www.bilibili.com", "bilibili.com", "m.bilibili.com", "b23.tv"}:
        raise ValueError("只支持 B站视频链接")
    raw = await run_process([sys.executable, "-m", "yt_dlp", "--ignore-config", "--dump-single-json",
        "--skip-download", "--no-playlist", "--socket-timeout", "12", "--retries", "1",
        "--proxy", first_available_proxy() or "", url], timeout=45)
    result = platform_media.video_metadata(json.loads(raw), "bilibili", url)
    if not result.video_url:
        raise ValueError("B站视频受限或没有可用的播放地址，暂时无法转换")
    return result


@gif.handle()
async def handle_gif(event: MessageEvent, matcher: Matcher, args: Message = CommandArg()):
    """解析时间/尺寸参数，选择视频并转换；成功回发GIF，失败保留明确的操作提示。"""
    try:
        options = video_gif.parse_options(args.extract_plain_text())
    except ValueError as exc:
        await matcher.finish(cute_reply(str(exc), "usage"))
        return

    try:
        url, duration, platform, protocol = await video_source(event)
        if duration is not None and options.start >= duration:
            raise ValueError("开始时间超出视频长度")
        await matcher.send(cute_reply("正在生成 GIF…", "waiting"))
        referer = {"bilibili": "https://www.bilibili.com/", "acfun": "https://www.acfun.cn/"}.get(platform)
        headers = {"Referer": referer} if referer else None
        data = await video_gif.convert_url(url, options, headers=headers, protocol=protocol)
    except (ValueError, httpx.HTTPError, TimeoutError, OSError) as exc:
        health.record("video_gif", "convert", ok=False, error=exc)
        detail = str(exc) if isinstance(exc, ValueError) else "下载或转换暂时失败，请稍后重试"
        await matcher.finish(cute_reply(detail, "error"))
        return
    health.record("video_gif", "convert")
    await matcher.finish(MessageSegment.image(data))
