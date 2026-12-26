"""从用户明确引用或附上的 QQ 消息提取可收藏内容。"""

import asyncio
import base64
import binascii
from io import BytesIO
from pathlib import Path
import re
from urllib.parse import urlsplit
from urllib.request import url2pathname

import httpx
from nonebot.adapters.onebot.v11 import Message, MessageSegment
from PIL import Image

from src.bot_core.qq_segments import forward_node, forward_records, node_content
from src.bot_core.share_preview import _card, _card_field, find_share

MAX_TEXT_LENGTH = 8000
MAX_IMAGES = 5
MAX_IMAGE_BYTES = 12 * 1024 * 1024
MAX_TOTAL_IMAGE_BYTES = 24 * 1024 * 1024
_QQ_NT_IMAGE_HOSTS = {"multimedia.nt.qq.com", "multimedia.nt.qq.com.cn"}


class CaptureError(ValueError):
    """能安全发回私聊的收藏失败原因。"""


def _web_link(url: str) -> bool:
    try:
        parsed = urlsplit(url)
        return parsed.scheme in {"http", "https"} and bool(parsed.hostname)
    except ValueError:
        return False


def _card_text(segment: MessageSegment) -> str:
    card = _card(segment)
    url = _card_field(card, "jumpUrl", "qqdocurl", "url", "webUrl", "shareUrl", "jump_url")
    if not _web_link(url):
        share = find_share(Message([segment]), lambda link: ("link", link) if _web_link(link) else None)
        url = share.url if share else ""
    if not url:
        raise CaptureError("这张分享卡片里没有找到可保存的网址，请复制链接后发送 /收 链接。")
    title = _card_field(card, "title", "tag")
    return f"{title}\n{url}" if title and title != url else url


def _read_local_image(ref: str) -> bytes | None:
    if ref.startswith("file://"):
        parsed = urlsplit(ref)
        if parsed.netloc:
            return None
        ref = url2pathname(parsed.path)
    if ref.startswith(("\\\\", "//")):
        return None
    path = Path(ref)
    if not path.is_absolute():
        return None
    try:
        with path.open("rb") as handle:
            return handle.read(MAX_IMAGE_BYTES + 1)
    except OSError:
        return None


async def _read_image_reference(ref: object, *, trusted_local: bool = False) -> bytes | None:
    if not isinstance(ref, str) or not ref:
        return None
    if ref.startswith("base64://"):
        encoded = ref[9:]
        if len(encoded) > (MAX_IMAGE_BYTES + 2) // 3 * 4:
            raise CaptureError("单张收藏图片最大 12 MiB。")
        try:
            return base64.b64decode(encoded, validate=True)
        except (ValueError, binascii.Error):
            return None
    try:
        parsed = urlsplit(ref)
        host = (parsed.hostname or "").lower()
        http = parsed.scheme in {"http", "https"}
        qq_host = host == "qpic.cn" or host.endswith(".qpic.cn") or host in _QQ_NT_IMAGE_HOSTS
        allowed = http and qq_host and not parsed.username and not parsed.password and parsed.port in (None, 80, 443)
    except ValueError:
        return None
    if not allowed:
        if trusted_local and not http:
            return await asyncio.to_thread(_read_local_image, ref)
        return None
    try:
        async with httpx.AsyncClient(timeout=8, follow_redirects=False, trust_env=False) as client:
            async with client.stream("GET", ref) as response:
                if response.status_code != 200:
                    return None
                content = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(chunk) + len(content) > MAX_IMAGE_BYTES:
                        raise CaptureError("单张收藏图片最大 12 MiB。")
                    content.extend(chunk)
                return bytes(content)
    except (httpx.HTTPError, OSError):
        return None


def _verify_image(content: bytes) -> bytes:
    if len(content) > MAX_IMAGE_BYTES:
        raise CaptureError("单张收藏图片最大 12 MiB。")
    try:
        with Image.open(BytesIO(content)) as image:
            if image.width * image.height > 40_000_000:
                raise ValueError("too many pixels")
            image.verify()
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError) as error:
        raise CaptureError("图片无法校验，请把图片单独发给机器人再收藏。") from error
    return content


async def _get_image(bot, segment: MessageSegment) -> bytes:
    data = segment.data
    for ref in dict.fromkeys(value for value in (data.get("url"), data.get("file")) if isinstance(value, str)):
        image = await _read_image_reference(ref)
        if image:
            return _verify_image(image)
    file_id = data.get("file")
    if isinstance(file_id, str) and re.fullmatch(r"[A-Za-z0-9_.{}()+=-]{1,256}", file_id):
        try:
            result = await asyncio.wait_for(bot.get_image(file=file_id), timeout=10)
        except Exception:
            result = None
        if isinstance(result, dict):
            for key in ("file", "url"):
                image = await _read_image_reference(result.get(key), trusted_local=key == "file")
                if image:
                    return _verify_image(image)
    raise CaptureError("有图片读取失败，请把图片重新发给机器人再收藏。")


async def _load_records(bot, segment: MessageSegment) -> list:
    records = segment.data.get("content")
    if not records:
        forward_id = segment.data.get("id")
        if not isinstance(forward_id, (str, int)) or not str(forward_id) or len(str(forward_id)) > 512:
            raise CaptureError("合并转发缺少消息编号，请将要收藏的原消息单独转发。")
        try:
            response = await asyncio.wait_for(bot.get_forward_msg(id=str(forward_id)), timeout=10)
        except Exception as error:
            raise CaptureError("读取合并转发失败，请将要收藏的原消息单独转发。") from error
        records = forward_records(response)
    if isinstance(records, dict):
        records = [records]
    if not isinstance(records, list) or not 1 <= len(records) <= 20:
        raise CaptureError("一次可收藏最多 20 条合并转发消息，请把需要的内容单独转发。")
    return records


def _record_message(record: object) -> Message:
    """只接受结构化的图片。字符串中的 CQ 示例必须按原文保存。"""
    node = forward_node(record)
    value = node_content(node) if node is not None else None
    if isinstance(value, str):
        return Message(MessageSegment.text(value))
    if not isinstance(value, (list, Message)):
        raise CaptureError("部分合并转发无法读取，请把要收藏的原消息单独发来。")

    parts = Message()
    for item in value:
        if isinstance(item, MessageSegment):
            parts.append(item)
        elif isinstance(item, dict) and isinstance(item.get("type"), str) and isinstance(item.get("data"), dict):
            parts.append(MessageSegment(item["type"], item["data"]))
        else:
            raise CaptureError("这条合并转发无法解析，请单独转发原消息。")
    return parts


async def _forward_messages(bot, segment: MessageSegment) -> list[Message]:
    return [_record_message(record) for record in await _load_records(bot, segment)]


async def _expand_attachments(bot, message: Message) -> Message:
    segments = Message()
    forwards = 0
    for segment in message:
        if segment.type == "forward":
            forwards += 1
            if forwards > 3:
                raise CaptureError("一次最多处理三条合并转发，请分开收藏。")
            for item in await _forward_messages(bot, segment):
                segments.extend(item)
                segments.append(MessageSegment.text("\n"))
        else:
            segments.append(segment)

    return segments


def _collect_content(segments: Message) -> tuple[str, list[MessageSegment]]:
    text = []
    images = []
    for segment in segments:
        if segment.type == "text":
            text.append(str(segment.data.get("text", "")))
        elif segment.type == "json":
            text.append("\n" + _card_text(segment) + "\n")
        elif segment.type == "image":
            images.append(segment)
        elif segment.type == "forward":
            raise CaptureError("合并转发里还有嵌套转发，请单独发要收藏的原消息。")
    joined = "".join(text).strip()
    if len(joined) > MAX_TEXT_LENGTH:
        raise CaptureError("这条文字超过 8000 字，请分段收藏。")
    if len(images) > MAX_IMAGES:
        raise CaptureError("一次最多收藏 5 张图，请分几次发送。")
    if not joined and not images:
        raise CaptureError("引用要保存的文字、链接或图片后发 /收，也可以直接发 /收 链接。")

    return joined, images


async def capture(bot, message: Message) -> tuple[str, tuple[bytes, ...]]:
    """先检查整组消息，再按顺序下载。任意一项失败都不交给书签库。"""
    joined, images = _collect_content(await _expand_attachments(bot, message))
    payload = []
    total_size = 0
    for image in images:
        data = await _get_image(bot, image)
        total_size += len(data)
        if total_size > MAX_TOTAL_IMAGE_BYTES:
            raise CaptureError("一次收藏的图片总大小最大 24 MiB，请分几次发送。")
        payload.append(data)
    return joined, tuple(payload)
