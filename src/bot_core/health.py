"""保存本次机器人进程的运行观测，供监控台读取。

record 计成功/失败，skip 表示正常跳过，gauge 保存当前数量或状态。
缓存和外部服务使用 cache_stats/service_state 提供更明确的字段。
snapshot 返回深拷贝，页面读取不会修改内部记录；重启后这些内存指标清零。
记录者只应传入阶段、数量、时间和异常类型，不传消息、缓存键或配置内容。
"""
from copy import deepcopy
from threading import RLock
import time

_lock = RLock()
_started = time.time()
_items = {}


# 按插件和阶段累计成功/失败，并更新最近结果；不把异常全文、消息正文或凭据写进观测。
# elapsed 输入秒数，转成非负毫秒展示；成功会清连续失败计数，但不会清历史失败总数。
def record(plugin, stage, *, ok=True, error=None, elapsed=None):
    """按“插件 + 阶段”累加一次结果；elapsed 的输入单位为秒，展示为毫秒。"""
    if stage != "execution":
        from . import debug_trace
        debug_trace.business(plugin, stage, ok=ok, error=error, elapsed=elapsed)
    with _lock:
        item = _items.setdefault(plugin, {"stages": {}, "gauges": {}})
        entry = item["stages"].setdefault(stage, {
            "successes": 0, "failures": 0, "consecutive_failures": 0,
            "last_success": None, "last_failure": None, "error_type": "",
        })
        if ok:
            entry["successes"] += 1
            entry["last_success"] = time.time()
            entry["consecutive_failures"] = 0
            entry["error_type"] = ""
        else:
            entry["failures"] += 1
            entry["last_failure"] = time.time()
            entry["consecutive_failures"] += 1
            entry["error_type"] = type(error).__name__ if error is not None else "OperationFailed"
        if elapsed is not None:
            entry["elapsed_ms"] = round(max(0, elapsed) * 1000)
        entry["last_outcome"] = "success" if ok else "failure"
        entry["skip_reason"] = ""


# 用于无样本、主动跳过等正常分支；不增加 successes/failures，只更新跳过原因和次数。
# 会清旧耗时和连续失败，避免上一次失败被当成这一次跳过的结果。
def skip(plugin, stage, reason):
    """空样本、用户主动跳过等均是正常结果，不增加成功或失败次数。"""
    with _lock:
        item = _items.setdefault(plugin, {"stages": {}, "gauges": {}})
        entry = item["stages"].setdefault(stage, {
            "successes": 0, "failures": 0, "consecutive_failures": 0,
            "last_success": None, "last_failure": None, "error_type": "",
        })
        # 跳过保留历史成功/失败次数，但清除当前故障；没有运行就不沿用上次耗时。
        entry.update(last_outcome="skipped", skip_reason=reason, last_skipped=time.time(),
                     skipped=entry.get("skipped", 0) + 1, consecutive_failures=0, error_type="")
        entry.pop("elapsed_ms", None)


def gauge(plugin, **values):
    """覆盖当前观测值，不累加；例如 pending 是此刻待投递的群目标数量。"""
    with _lock:
        _items.setdefault(plugin, {"stages": {}, "gauges": {}})["gauges"].update(values)


# entries 是业务操作时观测的缓存条目数，并非空闲时实时计数；observed_at 表示测量时间。
# hit=None 只更新数量；True/False 才分别累加命中/未命中，本次进程重启后计数归零。
def cache_stats(plugin, name, entries, *, hit=None):
    """缓存指标只保留数量；命中/未命中累计到本次启动，不记录缓存键。"""
    with _lock:
        gauges = _items.setdefault(plugin, {"stages": {}, "gauges": {}})["gauges"]
        stats = gauges.setdefault("caches", {}).setdefault(name, {"hits": 0, "misses": 0})
        stats.update(entries=entries, observed_at=time.time())
        if hit is not None:
            stats["hits" if hit else "misses"] += 1


def service_state(plugin, state, **values):
    """服务状态独立于历史成功次数，断线后不能仍显示“最近成功”。"""
    with _lock:
        gauges = _items.setdefault(plugin, {"stages": {}, "gauges": {}})["gauges"]
        if gauges.get("service_state") != state:
            gauges["state_since"] = time.time()
            if "error_type" not in values:
                gauges["error_type"] = ""
        gauges.update(service_state=state, observed_at=time.time(), **values)


# RLock 保护复制期间的完整性；deepcopy 后调用方修改返回字典不会改动内部指标。
# 这是当前进程观测快照，不是历史数据库，也不能根据旧成功次数判断当前连接状态。
def snapshot():
    """锁内复制全部指标，保证协程和后台线程同时更新时得到一份独立结果。"""
    with _lock:
        return {"started_at": _started, "observed_at": time.time(), "plugins": deepcopy(_items)}
