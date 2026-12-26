"""全插件调试开关的兼容入口；详细记录统一交给 bot_core。"""

from __future__ import annotations

from src.bot_core import debug_trace

is_enabled = debug_trace.is_enabled
set_enabled = debug_trace.set_enabled
parse_arg = debug_trace.parse_arg


def clear_all() -> None:
    debug_trace._enabled.clear()


def format_failure(public: str, detail: str = "", *, user_id: object | None = None) -> str:
    """原回复只显示结果；详情进入本次调用的独立调试记录。"""
    if (detail or "").strip():
        debug_trace.failure("business.failure", detail)
    return public
