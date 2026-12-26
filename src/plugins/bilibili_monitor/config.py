"""bilibili_monitor 的配置、状态与订阅数据读写。

本模块不发送消息。handlers 每轮重读订阅配置，api 使用请求常量，
forward 使用图片上限和代理。新版 delivery.json 同时保存已看到的位置
与待发送事件；旧 state.json 只在首次读取时作为迁移来源。
"""

from pathlib import Path

from src.bot_core.subscription_config import (
    load_config,
    max_images,
    poll_interval as _poll_interval,
    save_config,
    save_journal,
    subscriptions as _subscriptions,
)
from src.proxy_access import first_available_proxy


CONFIG_FILE = Path(__file__).resolve().parent / "config.json"
STATE_FILE = Path(__file__).resolve().parent / "state.json"

_TIMEOUT = 20
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Referer": "https://www.bilibili.com/",
}
_DEBUG = False


def _load_config() -> dict:
    return load_config(CONFIG_FILE, "bili")


def _save_config(cfg: dict) -> None:
    """原子写回订阅配置，避免进程中断时破坏原文件。"""
    save_config(CONFIG_FILE, cfg)


DELIVERY_FILE = Path(__file__).resolve().parent / "delivery.json"


def _load_state() -> dict:
    """首次读取迁移旧基线；之后只读取游标和投递确认的共同日志。"""
    from src.bot_core.subscription_queue import load_journal
    return load_journal(DELIVERY_FILE, STATE_FILE, "last_guid")


def _save_state(state: dict) -> None:
    save_journal(DELIVERY_FILE, state)


def _max_images(cfg: dict) -> int:
    return max_images(cfg, "max_images_per_item")


def _proxy(cfg: dict) -> str:
    """优先使用统一代理；config.json 中旧值仅作后备。"""
    return first_available_proxy((cfg.get("proxy") or "").strip())


class AmbiguousNameError(ValueError):
    """重名时调用方须让用户提供确切的 UID。"""


def _find_sub(cfg: dict, key: str):
    """数字只匹配 UID，不能让重名或数字昵称截走另一个 UP 主的操作。"""
    normalized = (key or "").strip().casefold()
    if not normalized:
        return None
    subs = _subscriptions(cfg)
    if normalized.isdecimal():
        if len(normalized) > 16:
            return None
        uid = str(int(normalized))
        return next((sub for sub in subs if str(sub.get("uid") or "").strip() == uid), None)
    matches = [sub for sub in subs if (sub.get("name") or "").strip().casefold() == normalized]
    if len(matches) > 1:
        raise AmbiguousNameError("多个 UP 主同名，请用 /b站列表 查看编号，再用 UID 指定。")
    return matches[0] if matches else None


def _feed_url(sub: dict) -> str:
    """保留旧 RSS 地址展示逻辑，实际动态抓取仍走 B站 官方接口。"""
    feed = (sub.get("feed_url") or "").strip()
    if feed:
        return feed
    cfg = _load_config()
    base = (cfg.get("rsshub_base") or "").strip().rstrip("/")
    uid = str(sub.get("uid") or "").strip()
    if base and uid:
        return f"{base}/bilibili/user/dynamic/{uid}"
    return ""
