"""启动和 OneBot 的本机巡检日志。只写调用方选定的事件和结果。"""

from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import time
from uuid import uuid4

from .launcher_utils import ProcessLock, RotatingLog


_DEFAULT_DIR = Path(__file__).resolve().parents[2] / ".runtime" / "audit"
LOG_PATH = Path(os.environ.get("QQBOT_OPS_AUDIT_DIR") or _DEFAULT_DIR) / "operations.jsonl"
_RUN_ID = uuid4().hex[:12]
_write_failure_reported = False


def record(component, stage, outcome="ok", *, task_id=None, error=None):
    """阶段和结果用固定值。异常只记录类型。"""
    global _write_failure_reported
    row = {
        "time": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        "run_id": _RUN_ID,
        "level": "INFO" if outcome in ("ok", "started", "queued") else "WARNING",
        "component": component,
        "stage": stage,
        "outcome": outcome,
    }
    if task_id is not None:
        row["task_id"] = task_id
    if error is not None:
        row["error_type"] = type(error).__name__

    lock = ProcessLock(LOG_PATH.with_suffix(".lock"))
    try:
        # 第二次启动也可能在端口检查前写日志，统一串行处理追加和轮换。
        for attempt in range(3):
            if lock.acquire():
                try:
                    RotatingLog(LOG_PATH).write(json.dumps(row, separators=(",", ":")) + "\n")
                finally:
                    lock.close()
                _write_failure_reported = False
                return
            if attempt < 2:
                time.sleep(0.005)
        raise BlockingIOError
    except OSError as exc:
        if not _write_failure_reported:
            _write_failure_reported = True
            logging.getLogger(__name__).warning("巡检日志无法写入 (%s)", type(exc).__name__)
