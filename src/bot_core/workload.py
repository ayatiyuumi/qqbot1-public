"""记录耗时任务及各阶段的运行数量，并负责阻塞线程的取消清理。

先读 Gate.acquire/Lease.release，了解“开始记录—执行—结束记录”；再读 Workflow.phase，
了解一次查询如何记录抓取、绘图、AI 阶段。use_workflow 把查询关联到当前协程，
resource_phase 是插件使用的阶段入口。run_blocking 负责阻塞线程被取消后的等待清理。
运行状态只存在内存；计数只用于观测，不限制同一用户、同一群或全局的任务数量与频率。
"""
import asyncio
from contextlib import contextmanager, asynccontextmanager
from contextvars import ContextVar
from threading import RLock

# 类别只用于健康面板显示，没有容量或每分钟次数上限。
CATEGORIES = ("ai", "search", "memes", "screenshot", "steam", "parser", "video")


class WorkloadDenied(Exception):
    """兼容现有插件的异常导入；任务记录器已不再抛出繁忙或频率拒绝。"""
    pass


class Lease:
    """本次任务记录，记住需要结束的计数键；release 重复调用只减少一次。"""
    def __init__(self, gate, keys):
        # gate 是创建记录的统计器；keys 是本次确实加过 1 的计数键。
        self.gate, self.keys, self.released = gate, keys, False

    def release(self):
        # finally 和后置钩子都可调用；第二次不再减计数，不影响其它在途任务。
        with self.gate.lock:
            if self.released:
                return
            self.released = True
            for key in self.keys:
                self.gate.active[key] -= 1
                if not self.gate.active[key]:
                    del self.gate.active[key]


class Gate:
    """只记录任务数量；沿用旧类名，方便现有运行钩子和插件继续调用。

    active 是正在运行的计数。锁只保护计数增减，不让业务排队，也不会拒绝新任务。
    旧的 clock/config_path 参数仍可传入，但不会读取限流配置或维护请求历史。
    """
    def __init__(self, clock=None, config_path=None):
        self.lock, self.active = RLock(), {}

    def acquire(self, category, user, group=None, *, continuation=False,
                _owner=None, _capacity=True, _charge_rate=True, _user_scope=None):
        """开始记录并返回 Lease；已有多少条任务都不影响这次执行。

        _capacity=False 只记录整条查询，实际阶段随后单独计数；_owner 避免把阶段
        重复算成新查询。continuation/_charge_rate 仅保留原调用兼容性，不再扣次数。
        """
        with self.lock:
            if _owner is None:
                user_key = ("user", user) if _user_scope is None else ("user", user, _user_scope)
                keys = [user_key]
            else:
                # 共享工作可以在原发起者取消后仍被别人等待，所以不检查 owner.released。
                # 这里只防止程序把另一个记录器或用户的记录误作阶段归属。
                if _owner.gate is not self or not any(key[:2] == ("user", user) for key in _owner.keys):
                    raise ValueError("InvalidWorkflowOwner")
                keys = []
            if _capacity:
                keys.append(("category", category))
                if group is not None:
                    keys.append(("group", category, group))
            # 这里只增加计数，没有“繁忙”“请求太频繁”或排队分支。
            for key in keys:
                self.active[key] = self.active.get(key, 0) + 1
            return Lease(self, keys)

    def snapshot(self):
        """提供各类当前工作数和查询数；省略用户/群身份。"""
        with self.lock:
            return {"limits_enabled": False, "active": {
                name: self.active.get(("category", name), 0) for name in CATEGORIES
            }, "queries": sum(value for key, value in self.active.items() if key[0] == "user")}


gate = Gate()


class Workflow:
    """记录整条查询，实际工作按阶段计数。

    同一查询并行抓评论和弹幕时记为一个抓取阶段；共享任务由首先发起它的
    查询记录阶段，直到实际工作结束。计数不限制新的查询或阶段。
    """
    def __init__(self, gate, owner, user, group, entry_category):
        self.gate, self.owner, self.user, self.group = gate, owner, user, group
        self.phases = {}

    @asynccontextmanager
    async def phase(self, category):
        """同类并行阶段共用一份记录，最后一个退出时结束计数。"""
        phase = self.phases.get(category)
        if phase is None:
            lease = self.gate.acquire(category, self.user, self.group, _owner=self.owner)
            # 两个字段是 [任务记录, 当前进入此阶段的数量]，不是线程数量或可用名额。
            phase = [lease, 0]
            self.phases[category] = phase
        phase[1] += 1
        try:
            yield
        finally:
            phase[1] -= 1
            if not phase[1]:
                del self.phases[category]
                phase[0].release()


_workflow = ContextVar("workload_workflow", default=None)


@contextmanager
def use_workflow(workflow):
    """在处理函数范围内设置查询上下文，退出时恢复之前的值，不影响其它协程。"""
    # NoneBot 前置钩子可能在别的协程执行，必须在处理函数中明确设置上下文。
    token = _workflow.set(workflow)
    try:
        yield
    finally:
        _workflow.reset(token)


@asynccontextmanager
async def resource_phase(category):
    """插件用 async with 包住真正耗时的阶段；缓存命中应在进入前返回。"""
    workflow = _workflow.get()
    if workflow is None:
        # 独立离线工具没有 QQ 调用上下文；普通插件仍由原执行钩子管理。
        yield
    else:
        async with workflow.phase(category):
            yield


# 把同步函数移到工作线程，shield 防止等待方取消直接中断资源回收流程。
# 线程无法强杀，收到取消后仍等 worker 真正完成，再继续抛取消；临时文件不能提前清理。
async def run_blocking(function, *args, **kwargs):
    """线程不可强杀。取消时等线程结束，避免下载/绘图仍在使用文件时提前清理。"""
    worker = asyncio.create_task(asyncio.to_thread(function, *args, **kwargs))
    cancelled = False
    while True:
        try:
            # shield 只保护线程任务本身；调用者仍收到取消信号，在这里记下取消意图。
            result = await asyncio.shield(worker)
            break
        except asyncio.CancelledError:
            cancelled = True
            if worker.cancelled():
                raise
    if cancelled:
        # 工作已结束、清理可以继续，最后再把取消传回调用者，不把它当成功结果。
        raise asyncio.CancelledError
    return result
