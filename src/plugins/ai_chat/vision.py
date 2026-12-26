"""识图：把消息里的图片交给视觉模型，默认用 Grok 生成文字描述。

包含：图片字节获取、格式判断、大图预处理、识别结果缓存、调用视觉模型。
对外主要用 `describe_image`。

数据流：图片消息段 → 找到图片字节 → 必要时缩小 → 视觉模型 → 简短描述。
缓存只在当前进程中保存；它按图片引用标识复用成功结果，重启后清空。
图片段可能是 NoneBot 对象或转发 API 的字典，读取字段时必须同时兼容两种形状。
"""

import asyncio
import base64
import hashlib
import threading
import time
from collections import OrderedDict
from io import BytesIO

from nonebot.adapters.onebot.v11 import Bot
from nonebot.log import logger
from PIL import Image, ImageOps

from src.bot_core import qq_image
from src.bot_core.qq_segments import segment_data

from . import config, model_routing


async def _download_image(url: str) -> bytes | None:
    from . import llm

    client, close_after = llm.borrow_http_client(30.0, follow_redirects=True)
    try:
        return await qq_image.download_image(client, url)
    except Exception:
        return None
    finally:
        if close_after:
            await client.aclose()


async def _resolve_image_ref(ref: str) -> bytes | None:
    return await qq_image.resolve_ref(ref, download=_download_image)


async def _get_image_bytes(bot: Bot, seg) -> bytes:
    return await qq_image.image_bytes(
        bot, seg, _resolve_image_ref, error="无法获取图片内容",
    )


# 图片识别结果缓存：{标识: 描述}，LRU 淘汰，避免同一张图被反复引用/发送时重复识图
_vision_cache: OrderedDict[str, str] = OrderedDict()


def _image_cache_key(seg) -> str:
    """文件名可能重复。用完整引用的摘要区分不同链接，不在缓存键中保留图片或签名。"""
    data = segment_data(seg) or {}
    file = data.get("file")
    url = data.get("url")
    file = file if isinstance(file, str) else ""
    url = url if isinstance(url, str) else ""
    if not (file or url):
        return ""
    return hashlib.sha256(f"{len(file)}:{file}{url}".encode("utf-8", errors="replace")).hexdigest()


_IMAGINE_MAX_EDGE = 2048
_IMAGINE_MAX_BYTES = 8 * 1024 * 1024
_PREPARE_LIMIT = asyncio.Semaphore(max(1, config.VISION_MAX_CONCURRENCY))


def _prepare_raster(data: bytes, *, editing: bool) -> tuple[bytes, str]:
    """图片必须实际可解码。先校正手机照片方向，再取首帧、等比缩放。"""
    edge = _IMAGINE_MAX_EDGE if editing else config.VISION_MAX_EDGE
    with Image.open(BytesIO(data)) as image:
        fmt = image.format
        animated = fmt == "GIF" or getattr(image, "is_animated", False)
        image.load()
        rotate = image.getexif().get(274, 1) != 1
        shrink = max(image.size) > edge or (editing and len(data) > _IMAGINE_MAX_BYTES)
        if not (animated or rotate or shrink) and fmt in {"JPEG", "PNG", "WEBP"}:
            return data, Image.MIME[fmt]

        # 小图原样保留，转换时识图走 JPEG，改图优先保留透明通道。
        alpha = "A" in image.getbands() or "transparency" in image.info
        png = editing and (alpha or fmt == "PNG")
        oriented = ImageOps.exif_transpose(image) if rotate else image
        resized = oriented.convert("RGBA" if png else "RGB")
    resized.thumbnail((edge, edge), Image.Resampling.LANCZOS)
    output = BytesIO()
    if png:
        resized.save(output, format="PNG")
        if output.tell() > _IMAGINE_MAX_BYTES:
            # RGBA 噪点图即使边长合规也可能过大，按像素数保守缩小一次。
            safe_edge = max(1, int((_IMAGINE_MAX_BYTES / 5) ** 0.5))
            resized.thumbnail((safe_edge, safe_edge), Image.Resampling.LANCZOS)
            output = BytesIO()
            resized.save(output, format="PNG")
        return output.getvalue(), "image/png"
    resized.save(output, format="JPEG", quality=90 if editing else config.VISION_JPEG_QUALITY)
    return output.getvalue(), "image/jpeg"


def _preprocess_image(data: bytes) -> tuple[bytes, str]:
    return _prepare_raster(data, editing=False)


def _preprocess_image_for_imagine(data: bytes) -> tuple[bytes, str]:
    return _prepare_raster(data, editing=True)


async def preprocess_image(data: bytes, *, editing: bool = False) -> tuple[bytes, str]:
    """让耗时的解码和缩放离开消息事件循环，并限制同时展开的大图数量。"""
    async with _PREPARE_LIMIT:
        process = _preprocess_image_for_imagine if editing else _preprocess_image
        return await asyncio.to_thread(process, data)


async def _prepare_segment(bot: Bot, seg, *, editing: bool) -> tuple[bytes, str] | None:
    """下载失败或无法预处理时跳过该图片，取消操作仍会向上传播。"""
    try:
        data = await _get_image_bytes(bot, seg)
        data, mime = await preprocess_image(data, editing=editing)
    except Exception:
        return None
    return (data, mime) if data else None


async def prepare_image(bot: Bot, seg) -> tuple[bytes, str] | None:
    """下载并预处理图片，不调用视觉模型。失败返回 None。

    给命令聊天把原图直接塞进对应模型的请求用；表情标注等仍走 describe_bytes。
    """
    return await _prepare_segment(bot, seg, editing=False)


async def prepare_image_for_imagine(bot: Bot, seg) -> tuple[bytes, str] | None:
    """下载参考图并做成 Imagine 改图可用的 JPEG/PNG/WebP。失败返回 None。"""
    return await _prepare_segment(bot, seg, editing=True)


async def describe_image(bot: Bot, seg) -> str:
    """识别一张图片并返回描述（带缓存 + 大图预处理）；失败返回「识别失败」。"""
    if not config.VISION_ENABLED:
        return "图片"

    key = _image_cache_key(seg)
    if key:
        with _vision_cache_lock:
            if key in _vision_cache:
                # 命中缓存：把这条挪到末尾（LRU），直接返回，不再下载、不再识图
                desc = _vision_cache[key]
                _vision_cache.move_to_end(key)
                return desc

    try:
        data = await _get_image_bytes(bot, seg)
        data, mime = await preprocess_image(data)
        desc = await _call_vision(data, mime)
        desc = " ".join(desc.split())
        if not desc:
            return "识别失败"
    except Exception:
        return "识别失败"

    if key:
        with _vision_cache_lock:
            _vision_cache[key] = desc
            while len(_vision_cache) > max(0, config.VISION_CACHE_MAX):
                _vision_cache.popitem(last=False)

    return desc


def _iter_vision_configs() -> list[dict]:
    """按 VISION_COMMAND 再 VISION_FALLBACK_COMMANDS 收集可用识图配置。"""
    preferred = str(getattr(config, "VISION_COMMAND", "grok") or "grok").strip() or "grok"
    fallbacks = getattr(config, "VISION_FALLBACK_COMMANDS", ("deepseek",)) or ()
    order: list[str] = []
    seen: set[str] = set()
    for cmd in (preferred, *fallbacks):
        cmd = str(cmd or "").strip()
        if not cmd or cmd in seen:
            continue
        seen.add(cmd)
        order.append(cmd)
    by_cmd = model_routing.command_models()
    out: list[dict] = []
    for cmd in order:
        entry = by_cmd.get(cmd)
        if not entry:
            continue
        api_key = (entry.get("api_key") or "").strip()
        base_url = (entry.get("base_url") or "").rstrip("/")
        model_name = str(entry.get("model") or "").strip() or str(
            getattr(config, "VISION_MODEL", "") or ""
        ).strip()
        if not api_key or not base_url or not model_name:
            continue
        out.append(
            {
                "command": cmd,
                "api_key": api_key,
                "base_url": base_url,
                "model": model_name,
            }
        )
    return out


def _get_vision_config() -> dict:
    """取识图用的视觉模型配置：默认 grok，没有可用条目时再退回 deepseek。"""
    configs = _iter_vision_configs()
    if configs:
        return configs[0]
    return {
        "api_key": "",
        "base_url": "",
        "model": getattr(config, "VISION_MODEL", ""),
        "command": "",
    }


# 所有识图共用这个信号量，同一时刻最多 VISION_MAX_CONCURRENCY 张图在请求视觉模型。
_vision_semaphore = asyncio.Semaphore(config.VISION_MAX_CONCURRENCY)
# 缓存本身不是协程安全的结构。只锁住查和写，下载和识图仍并行。
_vision_cache_lock = threading.Lock()


async def _call_vision_once(
    cfg: dict,
    image_bytes: bytes,
    mime: str,
    prompt: str | None = None,
) -> str:
    """用一条视觉模型配置识别一张图片。失败抛异常。"""
    b64 = base64.b64encode(image_bytes).decode("ascii")
    url = f"{cfg['base_url']}/chat/completions"
    headers = {"Authorization": f"Bearer {cfg['api_key']}"}
    text_prompt = (prompt or config.VISION_PROMPT).strip() or config.VISION_PROMPT
    payload = {
        "model": cfg["model"],
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": text_prompt},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:{mime};base64,{b64}"},
                    },
                ],
            }
        ],
        "temperature": 0,
        "max_tokens": int(getattr(config, "VISION_MAX_TOKENS", 256) or 256),
    }
    base = (cfg.get("base_url") or "").lower()
    # 官方不传 thinking 时默认 high，一张图的描述会按思考输出计费。识图显式关掉。
    if "api.deepseek.com" in base:
        payload["thinking"] = {"type": "disabled"}
    else:
        # Grok 等接口默认思考偏重，识图描述只需要短回答。
        payload["reasoning_effort"] = "low"

    # 限流：拿到名额才发请求，超出并发的请求会在这里排队等待。
    # 连接池跟聊天请求分开计超时，但复用到同一家接口的 TLS。
    from . import llm

    started = time.monotonic()
    async with _vision_semaphore:
        client, close_after = llm.borrow_http_client(60.0)
        try:
            resp = await client.post(url, json=payload, headers=headers, timeout=60.0)
        finally:
            if close_after:
                await client.aclose()

    if resp.status_code != 200:
        raise ValueError(f"视觉模型返回 {resp.status_code}")

    try:
        data = resp.json()
        usage = data.get("usage") if isinstance(data, dict) else None
        if isinstance(usage, dict):
            logger.info(
                f"[ai-chat] vision usage model={cfg.get('model')} "
                f"command={cfg.get('command')} thinking=False "
                f"hit={usage.get('prompt_cache_hit_tokens')} "
                f"miss={usage.get('prompt_cache_miss_tokens')} "
                f"completion={usage.get('completion_tokens')} "
                f"elapsed={time.monotonic() - started:.2f}s"
            )
        text = llm._visible_content(data["choices"][0]["message"]["content"])
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise ValueError("解析视觉模型响应失败") from exc
    if not text:
        raise ValueError("视觉模型没有返回可见正文")
    return text


async def _call_vision(image_bytes: bytes, mime: str, prompt: str | None = None) -> str:
    """用视觉模型识别一张图片，返回文字描述。失败抛异常。

    默认走 Grok，失败再按 VISION_FALLBACK_COMMANDS 回退。
    prompt 可覆盖默认 VISION_PROMPT（表情场景标注等复用同一模型与 Key）。
    """
    configs = _iter_vision_configs()
    if not configs:
        raise ValueError("models.json 里没有可用的识图模型，无法识图")

    last_exc: Exception | None = None
    for index, cfg in enumerate(configs):
        try:
            return await _call_vision_once(cfg, image_bytes, mime, prompt)
        except Exception as exc:
            last_exc = exc
            if index < len(configs) - 1:
                nxt = configs[index + 1].get("command")
                logger.warning(
                    f"[ai-chat] 识图 {cfg.get('command')} 失败，改试 {nxt}：{type(exc).__name__}"
                )
                continue
            raise
    raise last_exc or ValueError("识图失败")


async def describe_bytes(
    image_bytes: bytes,
    mime: str = "image/jpeg",
    prompt: str | None = None,
) -> str:
    """对已有图片字节调用视觉模型（供表情场景标注等复用）。"""
    return await _call_vision(image_bytes, mime, prompt=prompt)
