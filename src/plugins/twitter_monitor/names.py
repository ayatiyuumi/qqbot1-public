"""把订阅账号与 RSS 中的显示昵称对应起来。

昵称可以重名，也可以带空格；始终用 screen_name 保存订阅和构造 RSS 地址。
缓存只保存在内存里，后台抓取时更新，重启后第一次按昵称查找会自动补齐。

输入以 @ 开头或是 X 链接时直接按账号定位；其他文字仅按已学习的
显示昵称完整匹配。陌生昵称的全站搜索在 user_search，不在本模块。
昵称缓存用于显示和查找，不替代订阅中保存的稳定账号名。
"""

import asyncio
import re
from urllib.parse import urlparse

from . import config, feed


_display_names: dict[str, str] = {}


class AmbiguousNameError(ValueError):
    """多个订阅用了同一个昵称，请用户改用账号名。"""


_HOSTS = {"x.com", "www.x.com", "mobile.x.com", "twitter.com", "www.twitter.com", "mobile.twitter.com"}
_NON_PROFILES = {
    "i", "home", "explore", "notifications", "messages", "search", "settings", "login",
    "logout", "signup", "intent", "share", "compose", "hashtag", "account", "tos", "privacy",
}


def _link_parts(value: str) -> list[str] | None:
    """昵称返回 None。看起来像链接却找不到账号的，返回空列表，不能拿网址去搜索昵称。"""
    host = value.split("/", 1)[0].casefold()
    if host in _HOSTS:
        value = "https://" + value
    elif "://" not in value and not value.startswith("//"):
        return None
    try:
        parsed = urlparse(value)
        if parsed.scheme not in {"", "http", "https"} or parsed.hostname not in _HOSTS:
            return []
    except ValueError:
        return []
    parts = parsed.path.strip("/").split("/")
    if not parts[0] or parts[0].casefold() in _NON_PROFILES:
        return []
    return parts


def _account_input(value: str) -> str:
    """去掉 @，或从 X / Twitter 主页和推文链接取出账号。"""
    value = value.strip()
    parts = _link_parts(value)
    if parts is not None:
        return parts[0] if parts else ""
    return value.removeprefix("@").removeprefix("＠")


def _is_account_input(value: str) -> bool:
    """链接和 @账号 都走账号校验，不把错误链接当昵称搜索。"""
    value = value.strip()
    return value.startswith(("@", "＠")) or _link_parts(value) is not None


def _remember_name(sub: dict, items: list) -> None:
    """只认自己账号的有效推文。单条链接或编号损坏不能中断整轮订阅。"""
    account = (sub.get("screen_name") or "").strip().lstrip("@").casefold()
    latest = -1
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("link"), str):
            continue
        parts = _link_parts(item["link"].strip())
        if not parts or len(parts) < 3 or parts[0].casefold() != account or parts[1] not in {"status", "statuses"}:
            continue
        author = item.get("author")
        if not isinstance(author, str) or not author.strip():
            continue
        # 不依赖 RSS 的可选 status_id，推文链接本身就有稳定的十进制编号。
        if not re.fullmatch(r"[0-9]{1,20}", parts[2]):
            continue
        number = int(parts[2])
        if number > latest:
            latest = number
            _display_names[account] = author.strip()


def _label(sub: dict) -> str:
    """列表同时展示昵称与账号名，方便下次输入。"""
    account = (sub.get("screen_name") or "?").strip().lstrip("@")
    name = _display_names.get(account.casefold())
    return f"{name}（@{account}）" if name else f"@{account}"


async def _refresh_missing(cfg: dict) -> None:
    """补齐尚未学到的昵称；抓取失败不影响按账号名使用命令。"""
    semaphore = asyncio.Semaphore(4)

    async def refresh(sub: dict) -> None:
        account = (sub.get("screen_name") or "").strip().lstrip("@").casefold()
        if not account or account in _display_names:
            return
        url = config._feed_url(sub)
        if not url:
            return
        async with semaphore:
            try:
                items = await feed._fetch_feed(url)
            except Exception:
                return
        _remember_name(sub, items)

    await asyncio.gather(*(refresh(sub) for sub in config._subscriptions(cfg)))


async def _resolve_sub(cfg: dict, value: str):
    """有 @ 按账号名查找；无 @ 仅按昵称完整匹配，忽略大小写。"""
    if _is_account_input(value):
        return config._find_sub(cfg, _account_input(value))
    await _refresh_missing(cfg)
    name = value.strip().casefold()
    matches = [
        sub for sub in config._subscriptions(cfg)
        if _display_names.get((sub.get("screen_name") or "").lstrip("@").casefold(), "").casefold() == name
    ]
    if len(matches) > 1:
        candidates = "、".join(_label(sub) for sub in matches)
        raise AmbiguousNameError(f"昵称“{value}”对应多个订阅：{candidates}。请改用 @账号名。")
    return matches[0] if matches else None


def _valid_new_account(value: str) -> bool:
    """新增订阅的 RSS 路由需要账号名；显示昵称不能用于定位陌生账号。"""
    return bool(re.fullmatch(r"[A-Za-z0-9_]{1,15}", value))
