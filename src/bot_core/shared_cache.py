"""有上限的短时缓存，以及等待同一项工作的多个调用者。

这里仅复用计算结果，不处理群权限。调用者仍须先通过自己的权限与限流检查。
缓存只在内存中保存；相同工作全部取消时，也取消后台任务并等待它清理完成。

TTLCache 保存已完成结果，SharedWork 合并正在计算的相同工作，两者可分别使用。
先读 TTLCache 的 get/put，再读 SharedWork.run 的等待者计数与 finally 清理。
这些对象供同一 asyncio 事件循环使用，不自带跨线程锁；缓存字节数由调用者提供。
"""
import asyncio
from collections import OrderedDict
from dataclasses import dataclass
import hashlib
import json
import time


def digest(value):
    """用内容摘要作身份，不把 Cookie、模型密钥或评论原文暴露在缓存键里。"""
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


class TTLCache:
    """有效期 + 最久未使用淘汰的缓存，容量和可选字节上限同时生效。

    entry 的三个字段是 (过期时间, 值, 调用者估算的字节数)。读取会延后淘汰次序，
    不延长有效期；每次 get/put/len/items 才清理过期项，没有额外后台清理任务。
    """
    # capacity 是条目数量上限，ttl 是秒数；max_bytes 是调用方估算的总内容字节上限。
    # entries 的值是 (过期时间, 内容, 大小)，bytes 与条目同步增减；clock 便于测试控制时间。
    def __init__(self, capacity, ttl, *, max_bytes=None, clock=time.monotonic):
        self.capacity, self.ttl, self.max_bytes, self.clock = capacity, ttl, max_bytes, clock
        self.entries, self.bytes = OrderedDict(), 0
        self._next_expiry = float("inf")

    # 删除一个已存在的条目，同时减掉它贡献的字节数；只删字典会使总大小计数越来越偏大。
    def _drop(self, key):
        _, _, size = self.entries.pop(key)
        self.bytes -= size

    def _expire(self):
        """未到最早过期时间就直接返回。访问会改变顺序，清理时仍需检查整个表。"""
        now = self.clock()
        if now < self._next_expiry:
            return
        self._next_expiry = float("inf")
        for key, (expires, _, _) in list(self.entries.items()):
            if expires <= now:
                self._drop(key)
            elif expires < self._next_expiry:
                self._next_expiry = expires

    # 读取前清过期项；命中后移到队尾，表示最近使用，但不续期。
    # 未命中返回 None；如业务需要缓存真正的空结果，应包装该结果以区分这两种情况。
    def get(self, key):
        """返回仍有效的值；找不到返回 None，所以需用其它值表示缓存的空结果。"""
        self._expire()
        entry = self.entries.get(key)
        if entry is None:
            return None
        self.entries.move_to_end(key)
        return entry[1]

    # 先移除同键旧值，再写入新的有效期和大小；超容量/总字节上限时逐个淘汰最久未访问的项。
    # 单项比 max_bytes 还大时不保存；其原有同键值已移除，这不是保留旧内容的更新。
    def put(self, key, value, *, size=0):
        """写入新有效期；size 为调用者提供的大小，超过总字节上限的单项不保存。"""
        self._expire()
        if key in self.entries:
            self._drop(key)
        if self.max_bytes is not None and size > self.max_bytes:
            return
        expires = self.clock() + self.ttl
        self.entries[key] = (expires, value, size)
        # 覆盖或淘汰最早到期的项只会让下一次检查提前，不会延长其他项的有效期。
        self._next_expiry = min(self._next_expiry, expires)
        self.bytes += size
        # OrderedDict 的头部是最久未被访问的条目，超限时从这里逐个淘汰。
        while len(self.entries) > self.capacity or (self.max_bytes is not None and self.bytes > self.max_bytes):
            self._drop(next(iter(self.entries)))

    # 条目与总字节计数一起清空，避免下一次写入沿用已不存在内容的占用数。
    def clear(self):
        self.entries.clear()
        self.bytes = 0
        self._next_expiry = float("inf")

    # 计数前清理过期项；这里返回有效条目数，不代表已分配对象的精确内存大小。
    def __len__(self):
        self._expire()
        return len(self.entries)

    def items(self):
        """只返回仍有效的条目；小容量缓存可用它查找同一对象的不同编号。"""
        self._expire()
        return [(key, entry[1]) for key, entry in self.entries.items()]


@dataclass
class _Flight:
    """一份实际计算及其当前等待者数量；每个调用者等待同一个 task。"""
    task: asyncio.Task
    waiters: int = 0


class SharedWork:
    """只合并尚在共享中的工作；完成结果是否缓存由 factory 或调用方决定。"""
    # entries 只登记正在共享的任务；完成内容需要另交给 TTLCache 或业务缓存保存。
    def __init__(self):
        self.entries = {}

    # 同一个 key 只有第一位调用者执行 factory，其余调用者等待同一 task 的结果或异常。
    # shield 隔离单个等待者的取消；finally 减少人数，最后一位离开才移除登记并取消剩余工作。
    # 先移除登记再等待旧任务结束，使新请求不会加入一个正在取消的任务。
    # 绘图线程不能强制停止，因此最后一次清理可能要等实际线程结束，才允许名额被复用。
    async def run(self, key, factory):
        """factory 是无参数异步工厂，只有第一位等待者会调用；结果/异常共享。"""
        flight = self.entries.get(key)
        if flight is None:
            flight = _Flight(asyncio.create_task(factory()))
            self.entries[key] = flight
        flight.waiters += 1
        try:
            # 一个人取消，不应把其他群仍在等待的任务一起取消。
            return await asyncio.shield(flight.task)
        finally:
            flight.waiters -= 1
            if not flight.waiters:
                if self.entries.get(key) is flight:
                    # 先移除登记，后续新请求不会接到正在取消清理的旧任务上。
                    del self.entries[key]
                if not flight.task.done():
                    flight.task.cancel()
                    # run_blocking 中的绘图线程不能强杀，要等它结束才释放资源。
                    # 多次取消也不能让这里提前返回、遗留没有调用者的后台工作。
                    while not flight.task.done():
                        try:
                            await asyncio.shield(flight.task)
                        except asyncio.CancelledError:
                            continue
                        except Exception:
                            break
                # 即使最后一个等待者取消，也取走任务异常，避免未观察异常日志。
                if flight.task.done() and not flight.task.cancelled():
                    flight.task.exception()
