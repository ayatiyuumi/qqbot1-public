"""读取 X 网页登录态，供单帖解析和用户搜索复用。

只返回 auth_token 字符串，不发请求、不打印凭证。读取顺序与 RSSHub 启动脚本一致：
本机保存的浏览器 Cookie → 进程环境变量 → rsshub-server/.env。
"""

from __future__ import annotations

import os
from pathlib import Path

from src.bot_core.browser_cookies import cookie_value


_RSSHUB_ENV = Path(__file__).resolve().parents[3] / "rsshub-server" / ".env"


def twitter_auth_token() -> str:
    """取出当前可用的 X auth_token；没有登录态时返回空字符串。"""
    saved = cookie_value("TWITTER_AUTH_TOKEN", "auth_token")
    if saved:
        return saved
    value = os.getenv("TWITTER_AUTH_TOKEN", "").strip()
    if not value:
        try:
            for line in _RSSHUB_ENV.read_text(encoding="utf-8-sig").splitlines():
                key, sep, raw = line.strip().partition("=")
                if sep and key.strip() == "TWITTER_AUTH_TOKEN":
                    value = raw.strip().strip("\"'")
                    break
        except OSError:
            pass
    return value.split(",", 1)[0].strip()
