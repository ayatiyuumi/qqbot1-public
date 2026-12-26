"""快手、AcFun、YouTube 的公共内容解析；自动预览不下载整个视频。

YouTube/AcFun 通过独立 yt-dlp 进程取元数据；快手只解析公开页面中的 JSON。
生成 GIF 时才下载选中的普通视频或所需 HLS 分段。平台拒绝访问时保留原链接。

fetch 是业务入口，返回统一 ParsedShare；classify 在网络请求前判断支持的作品地址。
extract_video 调用受限 yt-dlp 子进程，select_video 只选择媒体地址，尚不下载。
快手走 fetch_html → kuaishou_state 的公开页面流程，执行网页脚本不是解析的一部分。
"""
import asyncio
import json
import re
import sys
from urllib.parse import urlsplit
from src.bot_core.media_process import run_process
from src.bot_core.parsed_share import ParsedShare, canonical_url
from src.bot_core.response_values import positive_number
from src.bot_core.share_preview import Share, fetch_html, setting
from src.proxy_access import first_available_proxy

HOSTS = {"kuaishou": {"kuaishou.com", "www.kuaishou.com", "v.kuaishou.com", "v.m.chenzhongtech.com"},
         "acfun": {"acfun.cn", "www.acfun.cn", "m.acfun.cn"},
         "youtube": {"youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be"}}


def classify(platform, url):
    """检查平台域名和作品路径；成功返回 Share，格式/平台错误返回 None。"""
    try:
        part = urlsplit(url)
        valid_host = part.hostname in HOSTS[platform] or (platform == "kuaishou" and (part.hostname or "").endswith(".m.chenzhongtech.com"))
        if (part.scheme not in {"http", "https"} or not valid_host
                or part.username is not None or part.password is not None
                or part.port not in {None, 80, 443}):
            return None
        key = canonical_url(url)
        valid = key.startswith(platform + ":")
        if platform == "kuaishou":
            valid = valid or (part.hostname == "v.kuaishou.com" and bool(re.fullmatch(r"/[A-Za-z0-9_-]+/?", part.path)))
            valid = valid or bool(re.fullmatch(r"/fw/(?:photo|long-video)/[A-Za-z0-9_-]+", part.path))
        return Share(url, "video", key) if valid else None
    except (ValueError, KeyError):
        return None


def _video_format(data: dict) -> dict | None:
    """优先选 40 MiB 内且接近 480p 的直链。备用 HLS 也保留对应的协议。"""
    if data.get("is_live"):
        return None
    formats = data.get("formats")
    if not isinstance(formats, list) or not formats:
        formats = [data]

    direct, streams = [], []
    for entry in formats:
        if not isinstance(entry, dict) or entry.get("vcodec") == "none":
            continue
        url = entry.get("url")
        if not isinstance(url, str) or not url.startswith(("http://", "https://")):
            continue
        protocol = entry.get("protocol", "https")
        if protocol in ("m3u8", "m3u8_native"):
            streams.append(entry)
        elif protocol in ("http", "https") and entry.get("ext") in ("mp4", "webm"):
            size = positive_number(entry.get("filesize")) or positive_number(entry.get("filesize_approx"))
            if size is None or size <= 40 * 1024 * 1024:
                direct.append(entry)

    def rank(entry):
        height = positive_number(entry.get("height")) or 480
        return abs(height - 480), positive_number(entry.get("filesize")) or 0

    return min(direct or streams, key=rank, default=None)


def select_video(data):
    """兼容只需要下载地址的调用方。"""
    selected = _video_format(data)
    return selected["url"] if selected else ""


def video_metadata(data: object, platform: str, url: str) -> ParsedShare:
    """作品页地址用于去重，播放地址和协议必须来自同一个候选格式。"""
    if not isinstance(data, dict) or data.get("_type") in ("playlist", "multi_video"):
        raise ValueError("只支持单个视频")
    selected = _video_format(data) or {}
    protocol = selected.get("protocol", "")
    # 没有 formats 的旧式直链默认按 HTTP 下载；清单则要保留协议才能选分段。
    if selected is data and protocol in ("http", "https"):
        protocol = ""
    fields = {
        **data,
        "video_url": selected.get("url", ""),
        "video_protocol": protocol,
        "url": data.get("webpage_url") or url,
    }
    return ParsedShare.from_mapping(platform, fields, url)


async def extract_video(url, platform):
    """仅提取单个作品的 JSON 元数据，不接受播放列表，不读取 yt-dlp 用户配置。"""
    if classify(platform, url) is None:
        raise ValueError("不支持这个视频链接")
    args = [sys.executable, "-m", "yt_dlp", "--ignore-config", "--dump-single-json", "--skip-download",
            "--no-playlist", "--no-warnings", "--socket-timeout", "12", "--retries", "1",
            "--extractor-retries", "1", "--js-runtimes", "node", "--proxy", first_available_proxy() or "", url]
    raw = await run_process(args, timeout=45)
    return video_metadata(json.loads(raw), platform, url)


def kuaishou_state(document, url):
    """从 INIT_STATE 的 JSON 找作品字段，兼容视频与图集，返回统一预览记录。"""
    match = re.search(r"window\.INIT_STATE\s*=\s*(.*?)</script>", document, re.S)
    if not match:
        raise ValueError("快手公开页面暂未提供作品数据")
    # raw_decode 允许 JSON 后的分号，不执行网页 JavaScript。
    state, _ = json.JSONDecoder().raw_decode(match[1].strip())
    if not isinstance(state, dict):
        raise ValueError("快手页面数据格式暂不支持")
    photo = next((item.get("photo") for item in state.values() if isinstance(item, dict) and item.get("photo")), None)
    if not isinstance(photo, dict):
        raise ValueError("快手作品可能需要登录或已不可访问")
    def first_url(field):
        values = photo.get(field)
        if not isinstance(values, list):
            return ""
        return next((v["url"] for v in values if isinstance(v, dict) and v.get("url")), "")

    params = photo.get("ext_params")
    atlas = params.get("atlas") if isinstance(params, dict) else None
    images = []
    if isinstance(atlas, dict):
        cdns, paths = atlas.get("cdnList"), atlas.get("list")
        if isinstance(cdns, list) and cdns and isinstance(cdns[0], dict) and isinstance(paths, list):
            host = cdns[0].get("cdn")
            if isinstance(host, str) and host:
                images = [f"https://{host}/{path.lstrip('/')}" for path in paths[:12] if isinstance(path, str)]
    milliseconds = positive_number(photo.get("duration"))
    return ParsedShare.from_mapping("kuaishou", {"url": url, "title": photo.get("caption"),
        "author": photo.get("userName"), "cover": first_url("coverUrls"), "video_url": first_url("mainMvUrls"),
        "duration": milliseconds / 1000 if milliseconds else None, "images": images}, url)


async def fetch(platform, url):
    """按平台选择公开页面或 yt-dlp；有界联网/进程错误交给上层安全提示。"""
    if platform == "kuaishou":
        async with asyncio.timeout(30):
            cookie = setting("KUAISHOU_COOKIE")
            document, final = await fetch_html(url.replace("/fw/long-video/", "/fw/photo/"), HOSTS[platform],
                cookie=lambda target: cookie if (urlsplit(target).hostname or "").endswith(".kuaishou.com") else "",
                user_agent="Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148",
                proxy=first_available_proxy() or "", host_suffixes=("m.chenzhongtech.com",))
        return kuaishou_state(document, final)
    return await extract_video(url, platform)
