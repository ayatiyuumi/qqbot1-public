"""仅缓存校验成功的图片字节：按 URL 复用，过期和容量限制防止内存持续增长。

get_image 先清过期项和查缓存，未命中时同一 URL 共用一个下载任务。
asyncio.shield 让取消一个等待者不取消下载；即使所有等待者都离开，下载
仍可完成并缓存，close 才统一取消在途下载。缓存只收 fetch 已校验的字节。
"""

import asyncio
from collections import OrderedDict
from time import monotonic

# 默认最多 128 张、总计 32 MiB、单张 4 MiB，六小时过期。
# 缓存和在途任务都仅在本进程中存在，重启后重新按需下载。
MAX_ITEMS = 128
MAX_BYTES = 32 * 1024 * 1024
MAX_ITEM_BYTES = 4 * 1024 * 1024
TTL_SECONDS = 6 * 3600
_items = OrderedDict()
_inflight = {}


# 按有效期、条目数和总字节数清理；过期判断与最近使用淘汰顺序分别处理。
def _prune(now: float) -> None:
    for url, (expires, _) in list(_items.items()):
        if expires <= now:
            _items.pop(url, None)
    total = sum(len(data) for _, data in _items.values())
    while _items and (len(_items) > MAX_ITEMS or total > MAX_BYTES):
        _, (_, data) = _items.popitem(last=False)
        total -= len(data)


async def get_image(url: str, fetch) -> bytes | None:
    """合并同 URL 的并发下载；失败不缓存，取消一个调用者不取消其他调用者。"""
    if not url:
        return None
    now = monotonic()
    _prune(now)
    if url in _items:
        _items.move_to_end(url)
        return _items[url][1]
    if url not in _inflight:
        # 只有成功取得并校验的字节才能进入缓存，失败不会制造长期空结果。
        # finally 清理同 URL 的在途任务登记；其它等待者共享下载结果，不共享群权限。
        async def download():
            try:
                data = await fetch(url)
                if data and len(data) <= MAX_ITEM_BYTES:
                    _items[url] = (monotonic() + TTL_SECONDS, data)
                    _prune(monotonic())
                return data
            finally:
                _inflight.pop(url, None)
        task = asyncio.create_task(download())
        # 全部等待者被取消后仍取走异常，避免后台未处理异常警告。
        task.add_done_callback(lambda completed: None if completed.cancelled() else completed.exception())
        _inflight[url] = task
    return await asyncio.shield(_inflight[url])


async def close() -> None:
    """停机时取消尚未完成的下载并清空内存。"""
    tasks = list(_inflight.values())
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    _inflight.clear()
    _items.clear()
