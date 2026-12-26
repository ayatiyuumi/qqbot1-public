"""受限的视频片段 GIF 转换：先下载临时文件，再让 FFmpeg 只读本地媒体。

网络、时长、分辨率和输出大小都有上限；字幕通过 Pillow 绘制，不拼接滤镜代码。
取消或失败后清理文件与子进程，视频地址和签名不进入日志。

入口是 parse_options（读命令参数）和 convert_url（返回 GIF 字节）。普通视频经
download_video 下载；HLS 交给 hls_clip 选所需分段。convert_file 调 FFmpeg 生成调色板
和动画，finish_gif 检查输出并绘字幕。中间文件统一放在一次性临时目录里。
公网地址检查是请求前的检查，不是把 DNS 结果固定给 HTTP 客户端的连接机制。
"""
import asyncio
from contextlib import contextmanager
from dataclasses import dataclass
import ipaddress
import math
from pathlib import Path
import re
import socket
import tempfile
from typing import BinaryIO
from urllib.parse import urljoin, urlsplit
import httpx
from PIL import Image, ImageDraw, ImageFont, ImageSequence
from src.bot_core.media_process import run_process
from src.bot_core.workload import run_blocking
from src.proxy_access import first_available_proxy

MAX_INPUT = 40 * 1024 * 1024
MAX_OUTPUT = 6 * 1024 * 1024


@dataclass(frozen=True)
class GifOptions:
    """秒为单位的裁剪区间、输出宽度/帧率和字幕；解析后即为不可变配置。"""
    start: float = 0
    duration: float = 3
    width: int = 480
    fps: int = 10
    caption: str = ""


def _parse_seconds(token: str) -> float:
    """允许十进制秒或 分:秒。带冒号时右侧只表示秒，必须小于 60。"""
    try:
        if ":" in token or "：" in token:
            match = re.fullmatch(r"(\d+)[：:](\d{1,2}(?:\.\d+)?)", token)
            if not match or float(match[2]) >= 60:
                raise ValueError
            number = int(match[1]) * 60 + float(match[2])
        else:
            number = float(token)
        if not math.isfinite(number):
            raise ValueError
        return number
    except (ValueError, OverflowError):
        raise ValueError("用法：/转gif [开始秒数] [持续秒数] [--宽 480] [--帧率 10] [--文字 字幕]") from None


def parse_options(text):
    """起点和长度用秒或 mm:ss；选项明确写名字，错误时给出范围提示。"""
    tokens = text.split()
    values, seconds, caption = {}, [], ""
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if token in {"--文字", "--caption"}:
            caption = " ".join(tokens[i + 1:])
            if not caption:
                raise ValueError("请在 --文字 后面填写字幕，或去掉这一项")
            break
        if token in {"--宽", "--width", "--帧率", "--fps"}:
            if i + 1 >= len(tokens):
                raise ValueError("宽度/帧率选项缺少数字")
            option = "width" if token in {"--宽", "--width"} else "fps"
            if option in values:
                raise ValueError("宽度和帧率各填一次即可")
            try:
                values[option] = int(tokens[i + 1])
            except ValueError:
                raise ValueError("宽度和帧率必须填写整数") from None
            i += 2
            continue
        seconds.append(_parse_seconds(token))
        i += 1
    if len(seconds) > 2:
        raise ValueError("只需要开始时间和持续时间两个数字")
    option = GifOptions(seconds[0] if seconds else 0, seconds[1] if len(seconds) == 2 else 3,
                        values.get("width", 480), values.get("fps", 10), caption)
    if not 0 <= option.start <= 3600 or not .5 <= option.duration <= 8:
        raise ValueError("开始时间需为 0～3600 秒，持续时间需为 0.5～8 秒")
    if not 160 <= option.width <= 640 or not 6 <= option.fps <= 15 or len(caption) > 80:
        raise ValueError("宽度需为 160～640，帧率需为 6～15，字幕最多 80 字")
    return option


async def public_url(url):
    """检查普通 HTTP(S) 地址与此刻的 DNS 结果均为公网；失败给固定提示。"""
    try:
        part = urlsplit(url)
        if part.scheme not in {"http", "https"} or not part.hostname or part.username or part.password or part.port not in {None, 80, 443}:
            raise ValueError()
        records = await asyncio.wait_for(asyncio.get_running_loop().getaddrinfo(
            part.hostname, part.port or (443 if part.scheme == "https" else 80), type=socket.SOCK_STREAM), 5)
        if not records or any(not ipaddress.ip_address(record[4][0]).is_global for record in records):
            raise ValueError()
    except (ValueError, OSError, TimeoutError):
        raise ValueError("视频地址不是可访问的公共网络地址") from None
    return url


@contextmanager
def media_output(target):
    """在目标旁边写独立临时文件，完成后再替换。异常和取消都不会留下半截视频。"""
    target = Path(target)
    with tempfile.TemporaryDirectory(dir=target.parent, prefix="qqbot-media-") as directory:
        partial = Path(directory) / "download"
        with partial.open("wb") as stream:
            yield stream
        partial.replace(target)


async def _copy_response(response, stream: BinaryIO, limit: int, too_large: str) -> int:
    """先判断声明的大小，再按实际解码字节数核对剩余预算。"""
    length = response.headers.get("content-length", "")
    if length.isdecimal() and (len(length) > 20 or int(length) > limit):
        raise ValueError(too_large)
    size = 0
    async for chunk in response.aiter_bytes():
        size += len(chunk)
        if size > limit:
            raise ValueError(too_large)
        stream.write(chunk)
    if not size:
        raise ValueError("视频内容为空")
    return size


async def write_media(url: str, stream: BinaryIO, headers, *, limit: int, too_large: str,
                      playlist: bool = False) -> tuple[str, int]:
    """普通视频与 HLS 共用重定向校验，返回最终地址和实际写入字节数。"""
    safe_headers = {"User-Agent": "Mozilla/5.0", **(headers or {})}
    async with httpx.AsyncClient(
        timeout=12 if playlist else 15, follow_redirects=False,
        trust_env=False, proxy=first_available_proxy() or None,
    ) as client:
        for _ in range(4 if playlist else 5):
            await public_url(url)
            async with client.stream("GET", url, headers=safe_headers) as response:
                if response.status_code not in {301, 302, 303, 307, 308}:
                    response.raise_for_status()
                    size = await _copy_response(response, stream, limit, too_large)
                    return url, size
                location = response.headers.get("location")
                if not location:
                    raise ValueError("视频重定向缺少目标地址")
                next_url = urljoin(url, location)
                if urlsplit(next_url)[:2] != urlsplit(url)[:2]:
                    safe_headers = {k: v for k, v in safe_headers.items()
                                    if k.lower() not in {"cookie", "authorization", "proxy-authorization"}}
                url = next_url
    raise ValueError("视频清单跳转过多" if playlist else "视频重定向过多")


async def download_video(url, target, *, headers=None):
    """只向平台提取或 QQ 引用提供的视频地址请求，不接受本机文件路径。"""
    async with asyncio.timeout(60):
        with media_output(target) as stream:
            await write_media(url, stream, headers, limit=MAX_INPUT, too_large="视频超过 40 MiB，请引用较短的视频")


def finish_gif(path, caption):
    """在真实帧上画字幕；读取前检查尺寸和帧数，编码后检查 QQ 输出大小。"""
    path = Path(path)
    if path.stat().st_size > MAX_OUTPUT:
        raise ValueError("GIF 超过 6 MiB，请降低宽度、帧率或持续时间")
    with Image.open(path) as source:
        if max(source.size) > 640 or source.n_frames > 120:
            raise ValueError("转换结果超过尺寸或帧数限制")
        if not caption:
            return path.read_bytes()
        try:
            font = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", max(14, min(30, source.width // 18)))
        except OSError:
            font = ImageFont.load_default()
        frames, durations = [], []
        for frame in ImageSequence.Iterator(source):
            canvas = frame.convert("RGB")
            draw = ImageDraw.Draw(canvas)
            # 最多两行，超出则省略；不让字幕挤满画面。
            lines, line = [], ""
            for char in caption:
                if draw.textlength(line + char, font=font) > canvas.width - 16:
                    lines.append(line)
                    line = char
                else:
                    line += char
            lines.append(line)
            if len(lines) > 2:
                lines = [lines[0], lines[1][:-1] + "…"]
            label = "\n".join(lines)
            box = draw.multiline_textbbox((0, 0), label, font=font, spacing=2)
            draw.multiline_text((canvas.width / 2, max(2, canvas.height - (box[3] - box[1]) - 10)),
                label, font=font, anchor="mt", align="center", spacing=2, fill="white", stroke_width=2, stroke_fill="black")
            frames.append(canvas)
            durations.append(frame.info.get("duration", 100))
        frames[0].save(path, format="GIF", save_all=True, append_images=frames[1:], loop=0, duration=durations)
    if path.stat().st_size > MAX_OUTPUT:
        raise ValueError("带字幕的 GIF 超过 6 MiB，请降低宽度或时长")
    return path.read_bytes()


async def convert_file(source, target, options):
    """从本地 source 裁剪生成 target，在线程中校验/绘字幕后返回可发送的字节。"""
    import imageio_ffmpeg
    # 只允许 FFmpeg 访问本地文件和管道，不让媒体容器里的外部引用发网络请求。
    # 同一段视频拆成两路：一路统计专用调色板，一路用这份调色板编码 GIF。
    # 色彩来自实际画面，比直接采用固定的 256 色调色板更适合视频。
    filters = (f"fps={options.fps},scale=w='min({options.width},iw)':h='min(640,ih)':"
               "force_original_aspect_ratio=decrease,split[a][b];"
               "[a]palettegen=stats_mode=diff[p];[b][p]paletteuse=dither=bayer:bayer_scale=3")
    # 调色板依赖所有输入帧，必须先裁剪输入，避免短片段也读完余下整段视频。
    await run_process([imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-y",
        "-threads", "1", "-protocol_whitelist", "file,pipe", "-ss", str(options.start),
        "-t", str(options.duration), "-i", source, "-an", "-filter_complex_threads", "1",
        "-filter_complex", filters, "-loop", "0", target], timeout=60)
    return await run_blocking(finish_gif, target, options.caption)


async def convert_url(url, options, *, headers=None, protocol=""):
    """下载和转换统一入口；无论异常或取消，退出临时目录上下文就清理中间文件。"""
    with tempfile.TemporaryDirectory(prefix="qqbot-video-gif-") as folder:
        source, target = Path(folder) / "source.media", Path(folder) / "clip.gif"
        if protocol in {"m3u8", "m3u8_native"} or urlsplit(url).path.lower().endswith(".m3u8"):
            from src.bot_core.hls_clip import download_clip
            options = await download_clip(url, source, options, headers)
        else:
            await download_video(url, source, headers=headers)
        return await convert_file(source, target, options)
