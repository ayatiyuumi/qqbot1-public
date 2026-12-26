"""B 站和 X 的订阅配置。不同平台的文件位置、游标名和图片上限键仍由插件指定。"""

from pathlib import Path

from nonebot.log import logger

from src.bot_core.json_store import atomic_write_json, load_json


def _validate_source(sub: dict) -> None:
    # B 站 UID 允许数字和字符串，X 的账号名必须是文字。
    source = sub.get("uid") or sub.get("screen_name")
    if isinstance(source, bool) or not isinstance(source, (int, str)) or not str(source).strip().lstrip("@"):
        raise ValueError("InvalidSubscriptionSource")
    for field in ("screen_name", "feed_url", "name"):
        if sub.get(field) is not None and not isinstance(sub[field], str):
            raise ValueError("InvalidSubscriptionText")


def _validate_subscription(sub: dict) -> None:
    """只有空列表表示这个来源没有推送群。缺字段、坏群号或损坏的代次表都不能当退订。"""
    if not isinstance(sub, dict) or not isinstance(sub.get("groups"), list):
        raise ValueError("InvalidSubscriptionEntry")
    _validate_source(sub)
    for group in sub["groups"]:
        gid = str(group)
        if not gid.isascii() or not gid.isdecimal():
            raise ValueError("InvalidSubscriptionGroup")
    tokens = sub.get("target_tokens", {})
    if not isinstance(tokens, dict) or not all(isinstance(token, str) for token in tokens.values()):
        raise ValueError("InvalidSubscriptionTokens")


def _validate_config(data: dict) -> None:
    if not isinstance(data, dict) or not isinstance(data.get("subscriptions", []), list):
        raise ValueError("InvalidSubscriptionConfig")
    for sub in data.get("subscriptions", []):
        _validate_subscription(sub)


def _read_config(path: Path) -> dict:
    data = load_json(path)
    _validate_config(data)
    return data


def load_config(path: Path, label: str) -> dict:
    """轮询时读不到配置就暂停抓取。缺少 subscriptions 与显式清空订阅分开处理。"""
    try:
        return _read_config(path)
    except FileNotFoundError:
        logger.warning(f"[{label}] 找不到 {path.name}，本插件不会做任何事")
    except Exception as exc:
        logger.warning(f"[{label}] 读取 {path.name} 失败：{type(exc).__name__}")
    return {}


def save_config(path: Path, cfg: dict) -> None:
    """允许第一次添加订阅，但不允许空的回退配置覆盖已有的损坏文件。"""
    try:
        _read_config(path)
    except FileNotFoundError:
        pass
    _validate_config(cfg)
    atomic_write_json(path, cfg)


def add_group(sub: dict, gid: int) -> bool:
    """兼容字符串群号。真正加入时才换令牌，重复操作不使旧队列失效。"""
    from .subscription_queue import rotate_target

    groups = sub.setdefault("groups", [])
    key = str(gid)
    if any(str(group) == key for group in groups):
        return False
    groups.append(gid)
    rotate_target(sub, gid)
    return True


def remove_group(cfg: dict, sub: dict, gid: int) -> bool:
    """只修改手里的配置副本。退订时一并移除同一群号的旧重复记录。"""
    groups = sub.get("groups") or []
    key = str(gid)
    remaining = [group for group in groups if str(group) != key]
    if len(remaining) == len(groups):
        return False
    sub["groups"] = remaining
    if "target_tokens" in sub:
        sub["target_tokens"].pop(key, None)
    if not remaining:
        cfg["subscriptions"] = [item for item in cfg["subscriptions"] if item is not sub]
    return True


def save_journal(path: Path, state: dict) -> None:
    """一次写入抓取游标和待发内容，写入异常由轮询或投递流程处理。"""
    state.setdefault("events", [])
    state.setdefault("version", 1)
    atomic_write_json(path, state)


def subscriptions(cfg: dict) -> list:
    """只检查最外层，具体订阅字段由平台校验。"""
    entries = cfg.get("subscriptions") or []
    return entries if isinstance(entries, list) else []


def poll_interval(cfg: dict) -> int:
    """轮询间隔按秒计算，只允许正数。"""
    try:
        value = int(cfg.get("poll_interval_seconds", 60))
    except (TypeError, ValueError, OverflowError):
        return 60
    return value if value > 0 else 60


def max_images(cfg: dict, key: str) -> int:
    """每条可发的图片上限。0 仍是合法值。"""
    try:
        value = int(cfg.get(key, 4))
    except (TypeError, ValueError, OverflowError):
        return 4
    return value if value >= 0 else 4
