"""检索清单只允许选当前会话刚刚看到的结果。各插件分别管理自己的过期时间。"""

from collections.abc import Callable
import re
from weakref import WeakValueDictionary

from nonebot.exception import FinishedException
from nonebot.matcher import Matcher

from .command_args import record_number


def _unbracket(text: str) -> str:
    text = text.strip()
    if (text[:1], text[-1:]) in {("[", "]"), ("【", "】"), ("［", "］")}:
        return text[1:-1].strip()
    return text


def is_selection(text: str) -> bool:
    """超长纯数字仍按错误编号处理，不能转成另一条搜索请求。"""
    return bool(re.fullmatch(r"[#＃]?\s*\d+", _unbracket(text)))


def displayed_id(text: str) -> str | None:
    """接受清单里可直接复制的 [#123]，只转换有长度限制的正整数。"""
    value = record_number(_unbracket(text))
    return str(value) if value is not None else None


def candidate_id(value: object) -> str:
    """服务返回的作品 ID 只接受标准十进制编号，不接受空值、浮点数或任意文字。"""
    if not isinstance(value, (str, int)):
        return ""
    if isinstance(value, int) and not 0 < value < 10 ** 20:
        return ""
    text = str(value)
    return text if re.fullmatch(r"[1-9][0-9]{0,19}", text) else ""


def selected_item(items: list[dict], text: str) -> dict | None:
    """实际 ID 优先。显式带 # 的编号找不到时，不按位置选另一件。"""
    value = displayed_id(text)
    if value is None:
        return None
    for item in items:
        if str(item.get("id")) == value:
            return item
    if _unbracket(text).isdecimal() and int(value) <= len(items):
        return items[int(value) - 1]
    return None


class SelectionRequest:
    """同一用户在同一聊天和插件中的请求，只有最新一次可以交付可选号清单。"""

    def __init__(self, plugin: str, key: str, pending: dict) -> None:
        pending.pop(key, None)
        self._slot = (plugin, key)
        _latest[self._slot] = self

    async def finish(self, matcher: Matcher, message: str, remember: Callable[[], None]) -> None:
        """发送前和发送后都检查先后顺序，错误或取消时不留下看不见的清单。"""
        if _latest.get(self._slot) is not self:
            return await matcher.finish()
        try:
            await matcher.finish(message)
        except FinishedException:
            # NoneBot 把正常结束也表示成异常。原样交回框架，只有这一种异常算已发送。
            if _latest.get(self._slot) is self:
                remember()
            raise
        if _latest.get(self._slot) is self:
            remember()


# 弱引用只记录还在执行的请求。即使新请求先结束，也不会把旧请求重新变成最新的。
_latest: WeakValueDictionary[tuple[str, str], SelectionRequest] = WeakValueDictionary()
