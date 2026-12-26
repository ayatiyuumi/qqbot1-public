"""X 公开接口定义的下载与检查。各插件持有独立缓存，登录态只在调用方使用。"""

import httpx

from src.bot_core.shared_cache import TTLCache

_METADATA_URL = "https://cdn.jsdelivr.net/gh/fa0311/TwitterInternalAPIDocument@master/docs/json/API.json"


async def load_metadata(
    client: httpx.AsyncClient,
    cache: TTLCache,
    *,
    error: type[ValueError],
    unavailable: str,
    invalid: str,
    missing_auth: str,
) -> dict:
    """缓存已通过检查的接口定义。网络或格式错误都不能污染下一次请求。"""
    cached = cache.get(_METADATA_URL)
    if cached is not None:
        return cached

    response = await client.get(_METADATA_URL)
    if response.status_code != 200:
        raise error(unavailable)
    data = response.json()
    if not isinstance(data, dict) or not isinstance(data.get("graphql"), dict):
        raise error(invalid)
    headers = data.get("header")
    bearer = headers.get("authorization") if isinstance(headers, dict) else None
    if not isinstance(bearer, str) or not bearer.startswith("Bearer "):
        raise error(missing_auth)
    cache.put(_METADATA_URL, data)
    return data
