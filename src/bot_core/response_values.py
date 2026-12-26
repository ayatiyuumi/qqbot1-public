"""查询接口的基础字段校验，避免把错误值当成价格、汇率或计数。"""

import math


def positive_number(value: object) -> float | None:
    """JSON 的 true 在 Python 中也能转成 1，不能拿来当数字。"""
    if isinstance(value, bool) or not isinstance(value, (float, int, str)):
        return None
    try:
        number = float(value)
    except (OverflowError, ValueError):
        return None
    return number if math.isfinite(number) and number > 0 else None
