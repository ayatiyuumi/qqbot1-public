"""把插件的长期后台协程包装成可启动、可停止的单个任务。

阅读顺序是 start → stop → _on_done：启动时用工厂创建协程，停机时等待清理，
结束回调取走意外异常。本模块不会自动运行任务；插件在 startup/shutdown 中调用。
这里管理任务的生命周期，重试间隔和业务循环仍由传入的协程自己决定。
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from threading import Event
from typing import Any


class BackgroundTask:
    """管理一个长期运行的 asyncio 任务。

    ``start`` 可重复调用但不会重复创建任务；``stop`` 会取消并等待任务结束，适合在
    NoneBot 的 startup/shutdown 钩子中使用。意外退出的异常会被主动取走并记录，
    避免出现“Task exception was never retrieved”。
    """

    # 只保存任务名、日志接口和空任务引用；创建对象不会立即启动长期协程。
    def __init__(self, name: str, logger: Any | None = None) -> None:
        self.name = name
        self._logger = logger
        self._task: asyncio.Task[Any] | None = None
        self._stopping: asyncio.Task[Any] | None = None

    @property
    def running(self) -> bool:
        """任务是否存在且仍在运行。"""
        return self._task is not None and not self._task.done()

    # coroutine_factory 是无参数函数，只有确实要启动新任务时才调用，避免生成未等待的协程。
    # 返回 True 表示任务已创建，False 表示原任务仍运行；均不代表业务连接已经成功。
    def start(self, coroutine_factory: Callable[[], Coroutine[Any, Any, Any]]) -> bool:
        """启动任务；已经在运行时返回 False，不重复启动。"""
        if self.running:
            return False

        # 接收“创建协程的函数”，而不是提前创建的协程。重复 start 被拒绝时，
        # 便不会留下一个从未被 await 的协程对象。
        async def observed():
            from .debug_trace import background_task
            with background_task(self.name):
                return await coroutine_factory()

        task = asyncio.create_task(observed(), name=self.name)
        self._task = task
        task.add_done_callback(self._on_done)
        return True

    # 清理结束前仍保留任务引用，避免 stop 等待 finally 时另一处 start 启动第二份任务。
    # 多处同时 stop 只发一次取消；wait 不会把停止调用者的取消传给任务的 finally。
    async def stop(self) -> None:
        """取消任务并等待其清理逻辑完成。"""
        task = self._task
        if task is None:
            return

        if self._stopping is not task:
            self._stopping = task
            if not task.done():
                task.cancel()
        # wait 等待“任务已经结束”，不传播被等任务的取消/异常，取消这里只可能来自调用者。
        # 因此无需检查调用者的取消次数，工作任务的清理也不会收到重复取消。
        cancelled = False
        while not task.done():
            try:
                await asyncio.wait({task})
            except asyncio.CancelledError:
                cancelled = True
        if self._task is task:
            self._task = None
        if self._stopping is task:
            self._stopping = None
        if cancelled:
            if not task.cancelled():
                task.exception()
            raise asyncio.CancelledError
        if not task.cancelled():
            task.result()

    # 任务正常结束、失败和取消都会来到这个回调；仅在引用仍指向它时才清空，避免误清新任务。
    # 主动读取 task.exception() 既取得失败原因，也避免出现无人观察的后台异常提示。
    def _on_done(self, task: asyncio.Task[Any]) -> None:
        # 旧任务的回调可能晚于下一次启动，不能因此清空新任务的引用。
        if self._task is task:
            self._task = None
        if self._stopping is task:
            self._stopping = None
        if task.cancelled():
            return

        exception = task.exception()
        if exception is not None and self._logger is not None:
            self._logger.error(f"后台任务 {self.name} 意外退出：{exception}")



async def run_startup_worker(start: Callable[[], None], stopping: Event) -> None:
    """等待启动线程。取消时通知它放弃尚未提交的启动，并等它退出再传播取消。"""
    if stopping.is_set():
        return
    worker = asyncio.create_task(asyncio.to_thread(start))
    try:
        await asyncio.shield(worker)
    except asyncio.CancelledError:
        stopping.set()
        while not worker.done():
            try:
                await asyncio.wait({worker})
            except asyncio.CancelledError:
                continue
        if not worker.cancelled():
            worker.exception()
        raise
