"""只下载 GIF 覆盖的 HLS 分段，然后给 FFmpeg 一个本地文件。

拒绝加密、外部密钥、字节区间和跨断点片段；清单最多 1 MB/三层，目标片段最多
30 段/40 MiB/60 秒。不会让 FFmpeg 自己展开网络清单。

HLS 清单列出多个按时间连续的视频文件。阅读顺序是 parse_playlist（识别变体和
分段）→ read_playlist（受限联网）→ download_clip（只选覆盖目标时间的分段）。
download_clip 写入调用方提供的临时文件，并返回调整起点后的 GifOptions；临时目录
整体由 video_gif.convert_url 回收，下载或解析失败会保留异常供调用方提示。
"""
import asyncio
from dataclasses import replace
from io import BytesIO
import re
from urllib.parse import urljoin

from src.bot_core.video_gif import MAX_INPUT, media_output, write_media


def _segment_duration(value: str) -> float:
    try:
        duration = float(value.partition(",")[0])
    except ValueError:
        raise ValueError("HLS 分段时长无效") from None
    if not 0 < duration <= 60:
        raise ValueError("HLS 分段时长无效")
    return duration


def _check_tag(line: str) -> None:
    """加密或字节范围清单不进入分段下载。只接受明确的无加密标记。"""
    if line.startswith("#EXT-X-SESSION-KEY:"):
        raise ValueError("暂不支持加密 HLS 视频")
    if line.startswith("#EXT-X-KEY:") and line.partition(":")[2].strip() != "METHOD=NONE":
        raise ValueError("暂不支持加密 HLS 视频")
    if line.startswith("#EXT-X-BYTERANGE:"):
        raise ValueError("暂不支持按字节区间存储的 HLS 视频")


def _init_url(line: str, url: str) -> str:
    match = re.search(r'URI="([^"]+)"', line)
    if not match or "BYTERANGE=" in line:
        raise ValueError("HLS 初始化片段格式不支持")
    return urljoin(url, match[1])


def parse_playlist(document, url):
    """将每个地址与前面的标签配对。变体记录高度，媒体分段记录起点、时长和初始化地址。"""
    if not document.lstrip().startswith("#EXTM3U"):
        raise ValueError("视频清单格式不支持")
    lines = [line.strip() for line in document.splitlines() if line.strip()]
    if len(lines) > 20000:
        raise ValueError("视频清单过大")
    variants, segments = [], []
    duration = variant_height = None
    at, init, discontinuity = 0.0, "", False
    for line in lines:
        _check_tag(line)
        if line.startswith("#EXT-X-MAP:"):
            init = _init_url(line, url)
        elif line.startswith("#EXT-X-STREAM-INF:"):
            match = re.search(r"RESOLUTION=\d+x(\d+)", line)
            variant_height = int(match[1]) if match else 480
        elif line.startswith("#EXTINF:"):
            duration = _segment_duration(line.partition(":")[2])
        elif line == "#EXT-X-DISCONTINUITY":
            discontinuity = True
        elif line.startswith("#"):
            continue
        elif variant_height is not None:
            variants.append((variant_height, urljoin(url, line)))
            variant_height = None
        elif duration is not None:
            segments.append({"url": urljoin(url, line), "start": at, "duration": duration,
                             "discontinuity": discontinuity, "init": init})
            at += duration
            duration, discontinuity = None, False
    return variants, segments


async def read_playlist(url, headers):
    """清单最多 1 MB，使用最终响应地址解析相对路径。"""
    data = BytesIO()
    final, _ = await write_media(
        url, data, headers, limit=1_000_000, too_large="视频清单过大", playlist=True,
    )
    return data.getvalue().decode("utf-8-sig"), final


async def _media_segments(url: str, headers, width: int) -> list[dict]:
    """最多读取三层，按请求尺寸就近选择变体。"""
    for _ in range(3):
        document, final = await read_playlist(url, headers)
        variants, segments = parse_playlist(document, final)
        if not variants:
            return segments
        url = min(variants, key=lambda item: abs(item[0] - width))[1]
    raise ValueError("视频清单嵌套过多")


def _clip_sources(segments: list[dict], options) -> tuple[list[str], float]:
    """只取与目标区间相交的媒体片段，fMP4 初始化头在最前面拼接一次。"""
    selected = [s for s in segments if s["start"] < options.start + options.duration
                and s["start"] + s["duration"] > options.start]
    if not selected or len(selected) > 30:
        raise ValueError("视频清单没有所需片段，或片段数量过多")
    first = selected[0]
    if any(s["discontinuity"] or s["init"] != first["init"] for s in selected[1:]):
        raise ValueError("目标片段跨越视频断点，请调整开始时间")
    urls = [s["url"] for s in selected]
    if first["init"]:
        urls.insert(0, first["init"])
    return urls, max(0, options.start - first["start"])


async def download_clip(url, target, options, headers=None):
    """按顺序流式拼接选中分段，各段共用 40 MiB 预算，写完后才交给本地转码。"""
    headers = headers or {}
    async with asyncio.timeout(60):
        segments = await _media_segments(url, headers, options.width)
        urls, start = _clip_sources(segments, options)
        remaining = MAX_INPUT
        with media_output(target) as combined:
            for address in urls:
                _, size = await write_media(
                    address, combined, headers, limit=remaining,
                    too_large="所需视频片段超过 40 MiB，请减少时长",
                )
                remaining -= size
        return replace(options, start=start)
