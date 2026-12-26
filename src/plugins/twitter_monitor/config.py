"""twitter_monitor 的配置与状态读写。

集中放：config.json / state.json 的路径与读写，以及从配置里取轮询间隔、图片上限、
代理、订阅列表等小工具。其它子模块从这里 import 常量与工具函数。

STATE_FILE 是旧版迁移来源，运行中 _load_state/_save_state 使用
DELIVERY_FILE：已看到的最新推文与待投递事件始终放在同一份原子记录中。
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


# 配置文件 / 状态文件路径

# config.json：本插件的「订阅清单」，和本文件放同一文件夹。用户主要编辑这个。
CONFIG_FILE = Path(__file__).resolve().parent / "config.json"

# state.json：机器人自己维护的「每个博主上次看到的最新推文ID」，不用手动改。
STATE_FILE = Path(__file__).resolve().parent / "state.json"

# 单次 HTTP 请求超时（秒）
_TIMEOUT = 20

# 请求头：RSSHub 一般不看 UA，但带上浏览器 UA 更稳妥，避免被个别反爬拦截。
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "application/rss+xml, application/xml, text/xml, */*;q=0.9",
}

# 排查用开关：True 时会把 RSS 解析出来的每条推文结构打到日志。排查完改回 False。
_DEBUG = False


# 读 / 写配置和状态

def _load_config() -> dict:
    return load_config(CONFIG_FILE, "twitter")


def _save_config(cfg: dict) -> None:
    """把配置写回 config.json（命令增删订阅时调用）。"""
    save_config(CONFIG_FILE, cfg)


DELIVERY_FILE = Path(__file__).resolve().parent / "delivery.json"


def _load_state() -> dict:
    """首次读取迁移旧基线；之后只读取游标和投递确认的共同日志。"""
    from src.bot_core.subscription_queue import load_journal
    return load_journal(DELIVERY_FILE, STATE_FILE, "last_id")


def _save_state(state: dict) -> None:
    save_journal(DELIVERY_FILE, state)


def _max_images(cfg: dict) -> int:
    return max_images(cfg, "max_images_per_tweet")


def _proxy(cfg: dict) -> str:
    """优先使用统一代理；config.json 中旧值仅作后备。"""
    return first_available_proxy((cfg.get("proxy") or "").strip())


def _find_sub(cfg: dict, screen_name: str):
    """按博主名（screen_name，忽略大小写）找到对应订阅；找不到返回 None。"""
    name = (screen_name or "").strip().lstrip("@").lower()
    for sub in _subscriptions(cfg):
        if (sub.get("screen_name") or "").strip().lstrip("@").lower() == name:
            return sub
    return None


def _feed_url(sub: dict) -> str:
    """计算某条订阅的 RSS 地址。

    优先用订阅里写死的 feed_url；没写就用 config 里的 rsshub_base 拼：
      rsshub_base/twitter/user/博主名
    """
    feed = (sub.get("feed_url") or "").strip()
    if feed:
        return feed

    cfg = _load_config()
    base = (cfg.get("rsshub_base") or "").strip().rstrip("/")
    name = (sub.get("screen_name") or "").strip().lstrip("@")
    if base and name:
        return f"{base}/twitter/user/{name}"
    return ""
