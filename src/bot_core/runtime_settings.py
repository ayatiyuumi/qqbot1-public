"""在每次调用时读取设置，避免把运行时值或凭证写入模块常量。"""

import os

from nonebot import get_driver


def read_setting(name: str, default: str = "") -> str:
    """读配置：系统环境变量 > NoneBot 配置 > 默认值。"""
    value = os.getenv(name.upper())
    if value:
        return value
    try:
        driver_config = get_driver().config
    except Exception:
        return default
    for key in (name, name.lower(), name.upper()):
        try:
            value = getattr(driver_config, key, None)
        except Exception:
            continue
        if value not in (None, ""):
            return str(value)
    return default


def stripped_setting(name: str, default: str) -> str:
    """聊天开关和话题记忆忽略纯空白，保留数值 0 和 False。"""
    value = os.getenv(name)
    if value is None or not str(value).strip():
        try:
            value = getattr(get_driver().config, name.lower(), None)
        except Exception:
            value = None
    return str(value if value is not None and str(value).strip() else default).strip()
