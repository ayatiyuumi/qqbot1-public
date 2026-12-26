"""有时间、体积和缓存上限的 Emoji Kitchen 下载。

处理路线：解析两个 emoji → 查成功缓存和短期不存在缓存 → 合并同组合的
并发下载 → 流式限量下载 → 在线程中校验 PNG → 缓存成功结果。
交换两个 emoji 会得到同一个缓存键；只有全部候选都返回 404 才记为暂无组合。
SharedWork 表示多人等待同一份工作；resource_phase 记录实际计算中的工作数量。
"""
import asyncio
from io import BytesIO
import time

import emoji
import httpx
from PIL import Image
from nonebot_plugin_emojimix.data_source import create_url, find_emoji
from nonebot_plugin_emojimix.emoji_data import dates
from src.bot_core import health
from src.bot_core.shared_cache import SharedWork, TTLCache
from src.bot_core.workload import resource_phase, run_blocking, WorkloadDenied
from src.bot_core.share_preview import setting
from src.proxy_access import first_available_proxy

# 成功缓存保留一天的 PNG 字节，按最近使用顺序淘汰；只在当前进程里保留。
# _missing 是短期“确定不存在”的缓存，_work 是尚未完成的共享下载，不存图片文件。
_cache = TTLCache(32, 86400)
_MAX_BYTES = 1024 * 1024
_MAX_EDGE = 2048
_missing = TTLCache(32, 300)
_work = SharedWork()


class NoCombination(ValueError):
    """仅代表所有候选图片均返回 404，可安全短暂缓存；网络失败不算。"""


def _validate_image(data):
    """文件头不代表图片完整；先限制尺寸，再校验结构和实际像素解码。"""
    try:
        with Image.open(BytesIO(data)) as image:
            if (image.format != "PNG" or not 1 <= image.width <= _MAX_EDGE
                    or not 1 <= image.height <= _MAX_EDGE or getattr(image, "n_frames", 1) != 1):
                raise ValueError
            # verify 检查文件结构；它会耗尽读取状态，实际解码要重新打开。
            image.verify()
        with Image.open(BytesIO(data)) as image:
            # load 真实读取像素，继续排除结构看似完整却无法解码的图片。
            image.load()
    except Exception:
        # 异常细节可能包含外部内容，只向群里返回固定提示。
        raise ValueError("图片服务返回了无效、不完整或尺寸超限的图片。") from None


async def _download(numbers, proxy):
    """按日期从新到旧、按两种排列尝试候选图片。404 只表示这一候选不存在；
    HTTP 错误、下载超限或 PNG 校验失败立即向上报告，不冒充没有组合。
    """
    tried = set()
    async with httpx.AsyncClient(proxy=proxy or None, timeout=8, trust_env=False) as client:
        for date in reversed(dates):
            for a, b in (numbers, numbers[::-1]):
                url = create_url(date, a, b)
                if url in tried:
                    continue
                tried.add(url)
                async with client.stream("GET", url) as response:
                    if response.status_code == 404:
                        continue
                    response.raise_for_status()
                    chunks, size = [], 0
                    async for chunk in response.aiter_bytes():
                        size += len(chunk)
                        if size > _MAX_BYTES:
                            raise ValueError("合成图片超过大小限制。")
                        chunks.append(chunk)
                data = b"".join(chunks)
                if not data.startswith(b"\x89PNG\r\n\x1a\n"):
                    raise ValueError("图片服务返回了无效图片。")
                await run_blocking(_validate_image, data)
                return data
    raise NoCombination("暂时没有找到这个 emoji 组合，换一组试试。")


def parse_pair(text: str) -> tuple[str, str] | None:
    """只接受两个单码点 emoji；显示变体符不影响实际组合身份。"""
    text = text.strip().replace("\ufe0f", "").replace("\ufe0e", "")
    found = emoji.emoji_list(text)
    if len(found) != 2 or any(len(item["emoji"]) != 1 for item in found):
        return None
    first, second = found
    if (text[:first["match_start"]].strip() or text[second["match_end"]:].strip()
            or text[first["match_end"]:second["match_start"]].strip() not in {"", "+"}):
        return None
    return first["emoji"], second["emoji"]


# 两个 emoji 排序后作为组合身份，交换顺序复用同一次下载和缓存。
# 成功图片长期短时缓存；所有候选都是 404 才缓存暂无组合，网络错误/坏 PNG 不进入负缓存。
async def _fetch_pair(key, numbers) -> bytes:
    """同一个组合只在真正下载时占用名额。仅所有候选均为 404 时缓存缺失。"""
    proxy = await asyncio.to_thread(first_available_proxy, setting("http_proxy"))
    started = time.monotonic()
    try:
        async with resource_phase("memes"):
            data = await asyncio.wait_for(_download(numbers, proxy), timeout=30)
        # 只有成功取得并校验的图片保留一天；失败不阻止立即重试。
        _cache.put(key, data, size=len(data))
        health.cache_stats("emojimix", "image", len(_cache))
        health.record("emojimix", "fetch", elapsed=time.monotonic() - started)
        health.gauge("emojimix", cache_entries=len(_cache), cache_hit=False)
        return data
    except NoCombination:
        _missing.put(key, True)
        health.cache_stats("emojimix", "missing", len(_missing))
        health.skip("emojimix", "fetch", "unsupported_combination")
        health.gauge("emojimix", missing_entries=len(_missing), cache_hit=False)
        raise
    except WorkloadDenied:
        health.skip("emojimix", "fetch", "workload_busy")
        health.gauge("emojimix", last_rejected_stage="fetch", last_rejected_at=time.time())
        raise
    except Exception as exc:
        health.record("emojimix", "fetch", ok=False, error=exc, elapsed=time.monotonic() - started)
        raise


async def mix(pair: tuple[str, str]) -> bytes:
    """交换顺序共用缓存，同时查询只下载一次。"""
    key = tuple(sorted(pair))
    data = _cache.get(key)
    health.cache_stats("emojimix", "image", len(_cache), hit=data is not None)
    if data is not None:
        health.record("emojimix", "fetch", elapsed=0)
        health.gauge("emojimix", cache_entries=len(_cache), cache_hit=True)
        return data

    missing = _missing.get(key)
    health.cache_stats("emojimix", "missing", len(_missing), hit=bool(missing))
    if missing:
        health.skip("emojimix", "fetch", "unsupported_combination")
        health.gauge("emojimix", missing_entries=len(_missing), cache_hit=True)
        raise NoCombination("暂时没有找到这个 emoji 组合，换一组试试。")
    numbers = [find_emoji(code) for code in pair]
    if any(number is None for number in numbers):
        raise ValueError("上游数据暂不支持其中一个 emoji，试试 😎+😁。")
    return await _work.run(key, lambda: _fetch_pair(key, numbers))
