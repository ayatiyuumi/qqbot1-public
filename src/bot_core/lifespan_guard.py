"""一个启动或关闭钩子失败时，只记下日志，让其它插件继续。"""

from __future__ import annotations

import logging

log = logging.getLogger(__name__)


async def run_hooks_isolated(funcs) -> None:
    from nonebot.utils import is_coroutine_callable, run_sync

    for func in funcs:
        name = getattr(func, "__qualname__", None) or getattr(func, "__name__", repr(func))
        try:
            if is_coroutine_callable(func):
                await func()
            else:
                await run_sync(func)()
        except Exception:
            log.exception("钩子失败，已跳过，其它插件继续：%s", name)


def install_isolated_hooks(driver) -> None:
    driver._lifespan.__class__._run_lifespan_func = staticmethod(run_hooks_isolated)
