"""OneBot 图片段的选择、读取顺序和 get_image 回退。上传、压缩与业务判断由调用方完成。"""

import asyncio
import base64
import binascii
from collections.abc import Awaitable, Callable
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import url2pathname

import httpx
from nonebot.log import logger

from src.bot_core.qq_segments import segment_data, segment_type

Resolver = Callable[[str], Awaitable[bytes | None]]
TOO_LARGE = "图片太大，请发送小于 15 MB 的单张图片。"
MAX_DOWNLOAD_BYTES = 32 * 1024 * 1024


def _size_error(limit: int) -> ValueError:
    if limit == 15 * 1024 * 1024:
        return ValueError(TOO_LARGE)
    amount = f"{limit // (1024 * 1024)} MB" if limit % (1024 * 1024) == 0 else f"{limit} 字节"
    return ValueError(f"图片太大，请发送不超过 {amount} 的单张图片。")


def first_image(event):
    """优先命令附图。没有附图才考虑引用，坏掉的引用按无图处理。"""
    for segment in event.get_message():
        if segment_type(segment) == "image":
            return segment
    quoted = getattr(getattr(event, "reply", None), "message", None)
    try:
        return next((seg for seg in quoted if segment_type(seg) == "image"), None)
    except (AttributeError, TypeError):
        return None


def _local_bytes(raw: str, limit: int | None) -> bytes | None:
    """只接受适配器返回的绝对路径，不访问共享目录或工作目录下的同名文件。"""
    try:
        if raw.startswith("file://"):
            parsed = urlsplit(raw)
            if parsed.netloc:
                return None
            raw = url2pathname(parsed.path)
        path = Path(raw)
        if not path.is_absolute() or str(path).startswith(("\\\\", "//")) or not path.is_file():
            return None
        if limit is not None and path.stat().st_size > limit:
            raise _size_error(limit)
        with path.open("rb") as source:
            data = source.read(-1 if limit is None else limit + 1)
    except OSError:
        return None
    if limit is not None and len(data) > limit:
        raise _size_error(limit)
    return data


async def _read_image(response: httpx.Response, limit: int) -> bytes | None:
    """先排除错误页，边读边检查大小，超限就停止下载。"""
    if response.status_code != 200:
        return None
    content_type = response.headers.get("content-type", "").partition(";")[0].strip().lower()
    if content_type.startswith("text/") or content_type in {"application/json", "application/xml"}:
        return None
    data = bytearray()
    async for chunk in response.aiter_bytes():
        if len(data) + len(chunk) > limit:
            raise _size_error(limit)
        data.extend(chunk)
    return bytes(data) or None


async def download_image(
    client: httpx.AsyncClient, url: str, *, limit: int = MAX_DOWNLOAD_BYTES,
) -> bytes | None:
    """过期链接可能以 200 返回登录页。拒绝错误页和空文件，继续尝试适配器。"""
    async with client.stream("GET", url, timeout=30.0) as response:
        return await _read_image(response, limit)


async def download_push_image(url: str, *, headers: dict, timeout: float, proxy: str = "") -> bytes | None:
    """一次订阅图片请求只走指定线路。是否改用直连由各平台决定。"""
    if not isinstance(url, str) or not url.startswith(("https://", "http://")):
        return None
    try:
        async with httpx.AsyncClient(
            timeout=timeout, headers=headers, proxy=proxy or None, trust_env=False, follow_redirects=True,
        ) as client:
            async with client.stream("GET", url) as response:
                return await _read_image(response, MAX_DOWNLOAD_BYTES)
    except (httpx.HTTPError, httpx.InvalidURL, ValueError):
        return None


async def _download(url: str) -> bytes | None:
    async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
        return await download_image(client, url)


async def resolve_ref(
    ref: str, *, download: Resolver = _download, allow_local: bool = False,
    limit: int | None = MAX_DOWNLOAD_BYTES, strict: bool = False,
) -> bytes | None:
    """处理内联数据、本地路径及网址。下载器负责请求策略和流式大小限制。"""
    if not isinstance(ref, str) or not (ref := ref.strip()):
        return None
    if ref.startswith(("base64://", "data:image/")):
        if ref.startswith("data:"):
            header, _, encoded = ref.partition(",")
            if not header.endswith(";base64"):
                return None
        else:
            encoded = ref[9:]
        if limit is not None and len(encoded) > ((limit + 2) // 3) * 4:
            raise _size_error(limit)
        try:
            data = base64.b64decode(encoded, validate=strict)
        except (ValueError, binascii.Error):
            return None
        if limit is not None and len(data) > limit:
            raise _size_error(limit)
        return data or None
    if ref.startswith(("http://", "https://")):
        try:
            data = await download(ref)
        except (httpx.HTTPError, httpx.InvalidURL, OSError):
            return None
        if limit is not None and data and len(data) > limit:
            raise _size_error(limit)
        return data or None
    if allow_local:
        return await asyncio.to_thread(_local_bytes, ref, limit)
    return None


async def _try_refs(refs, resolve: Resolver, tried: set[str]) -> bytes | None:
    for ref in refs:
        if not isinstance(ref, str) or not ref or ref in tried:
            continue
        tried.add(ref)
        try:
            data = await resolve(ref)
        except (httpx.HTTPError, OSError):
            continue
        if data:
            return data
    return None


def _adapter_reference(file: object) -> bool:
    """适配器可以刷新失效的网址或图片编号，不能让原始路径绕回本地读取。"""
    if not isinstance(file, str) or not file:
        return False
    if file.startswith(("http://", "https://")):
        return True
    return len(file) <= 1024 and not any(c in file for c in ("/", "\\", ":", "\0")) and file not in {".", ".."}


async def _api_image(reply: dict, resolve: Resolver, tried: set[str], api_resolve: Resolver | None) -> bytes | None:
    file = reply.get("file")
    if api_resolve is not None:
        # 反向搜图沿用插件自己的域名和大小限制，只认适配器的 file。
        return await _try_refs([file], api_resolve, set())
    if isinstance(file, str) and file not in tried and not file.startswith(("base64://", "data:image/", "http://", "https://")):
        local = await asyncio.to_thread(_local_bytes, file, MAX_DOWNLOAD_BYTES)
        if local:
            return local
    return await _try_refs([file, reply.get("url")], resolve, tried)


async def image_bytes(
    bot, segment, resolve: Resolver, *, error: str,
    file_first: bool = False, api_resolve: Resolver | None = None,
) -> bytes:
    """先试直链和文件，再给 NapCat 15 秒。支持合并转发里的原始字典段。"""
    data = segment_data(segment)
    if data is None:
        raise ValueError(error)
    file, url = data.get("file"), data.get("url")
    tried: set[str] = set()
    image = await _try_refs((file, url) if file_first else (url, file), resolve, tried)
    if image is not None:
        return image
    if _adapter_reference(file):
        try:
            reply = await asyncio.wait_for(bot.get_image(file=file), timeout=15.0)
        except Exception as exc:
            logger.warning(f"[qq-image] get_image 调用失败：{type(exc).__name__}")
        else:
            if isinstance(reply, dict):
                image = await _api_image(reply, resolve, tried, api_resolve)
                if image is not None:
                    return image
    raise ValueError(error)
