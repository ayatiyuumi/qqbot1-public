"""按命令反查图片的共同步骤。索引范围、相似度和候选的解释仍归各插件。"""

import os
from io import BytesIO
from urllib.parse import urlsplit

import httpx
from PIL import Image, UnidentifiedImageError

from . import qq_image


def require_key(get_driver, feature: str) -> str:
    """环境变量优先。NoneBot 从 .env.prod 加载的值可能只存在配置对象中。"""
    key = os.getenv("SAUCENAO_API_KEY", "").strip()
    if not key:
        try:
            key = str(getattr(get_driver().config, "saucenao_api_key", "") or "").strip()
        except ValueError:
            pass
    if not key:
        raise ValueError(f"{feature}尚未配置：请在 .env.prod 中设置 SAUCENAO_API_KEY 并重启机器人。")
    return key


async def resolve_ref(
    ref: str, *, trusted_local: bool, max_bytes: int, timeout: float, qq_only: bool,
) -> bytes | None:
    async def download(url: str) -> bytes | None:
        if qq_only:
            try:
                host = urlsplit(url).hostname or ""
            except ValueError:
                return None
            if host not in ("qpic.cn", "qq.com") and not host.endswith((".qpic.cn", ".qq.com")):
                return None
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=not qq_only) as client:
            async with client.stream("GET", url) as response:
                response.raise_for_status()
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(data) + len(chunk) > max_bytes:
                        raise ValueError(qq_image.TOO_LARGE)
                    data.extend(chunk)
                return bytes(data)

    return await qq_image.resolve_ref(
        ref, download=download, allow_local=trusted_local, limit=max_bytes, strict=True,
    )


def prepare_jpeg(raw: bytes, *, max_bytes: int, max_pixels: int, max_edge: int) -> bytes:
    """解码前限制像素总数。单张 RGB 缩略图足以提交检索。"""
    if len(raw) > max_bytes:
        raise ValueError(qq_image.TOO_LARGE)
    try:
        with Image.open(BytesIO(raw)) as original:
            if original.width * original.height > max_pixels:
                raise ValueError("图片分辨率太高，请缩小后重试。")
            original.load()
            image = original.convert("RGB")
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError) as exc:
        raise ValueError("图片无法读取，请换一张 JPG、PNG 或 WebP 图片。") from exc
    with image, BytesIO() as output:
        image.thumbnail((max_edge, max_edge))
        image.save(output, format="JPEG", quality=85)
        return output.getvalue()


async def search(image: bytes, api_key: str, *, database: str, proxy: str) -> dict:
    """网络和 JSON 错误只返回固定提示，避免把密钥、原始响应等带入群聊。"""
    try:
        async with httpx.AsyncClient(timeout=35, proxy=proxy or None, trust_env=False) as client:
            response = await client.post(
                "https://saucenao.com/search.php",
                data={"api_key": api_key, "output_type": "2", "db": database, "numres": "8"},
                files={"file": ("query.jpg", image, "image/jpeg")},
            )
    except httpx.TimeoutException:
        raise ValueError("图片检索接口请求超时，请稍后重试。") from None
    except httpx.HTTPError:
        raise ValueError("图片检索接口网络连接失败，请检查网络和代理后重试。") from None
    if response.status_code == 429:
        raise ValueError("图片检索接口已限流，请稍后重试。")
    if response.status_code != 200:
        raise ValueError(f"图片检索接口返回 {response.status_code}，请稍后重试。")
    try:
        payload = response.json()
        if not isinstance(payload, dict) or not isinstance(payload.get("header"), dict):
            raise ValueError
    except (TypeError, ValueError):
        raise ValueError("图片检索接口没有返回有效结果，请稍后重试。") from None
    return payload
