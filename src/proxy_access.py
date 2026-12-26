"""给需要访问境外网站的插件选择可连接的代理地址。

机器上可能会同时安装多个代理客户端。这里约定优先使用 Hiddify 的混合端口，
它未启动时再回退到 SakuraCat 的端口；两个都不可用则返回空字符串，让调用方
按原来的直连逻辑处理。

以上两个端口是未配置时的本机默认值；OUTBOUND_PROXY_PRIMARY/FALLBACK 也可指定
其它主机。可用性检查只尝试连接地址的 TCP 端口，不验证代理协议或目标网站是否可达。
"""

import os
import socket
from urllib.parse import urlparse


# 这两个默认值只在 .env.prod 尚未配置统一代理时使用，保证旧部署仍能工作。
DEFAULT_PROXY_CANDIDATES = (
    "http://127.0.0.1:12334",  # Hiddify mixed port
    "http://127.0.0.1:7897",  # SakuraCat
)


def configured_proxy_candidates() -> tuple[str, ...]:
    """返回统一代理配置，顺序为主代理、备用代理。

    日常只需要在 .env.prod 修改 OUTBOUND_PROXY_PRIMARY 和
    OUTBOUND_PROXY_FALLBACK。未设置时保留历史默认端口，避免升级代码后
    机器人突然失去代理。
    """
    primary = os.getenv("OUTBOUND_PROXY_PRIMARY", "").strip()
    fallback = os.getenv("OUTBOUND_PROXY_FALLBACK", "").strip()
    configured = tuple(value for value in (primary, fallback) if value)
    return configured or DEFAULT_PROXY_CANDIDATES


# 只尝试建立 0.2 秒的 TCP 连接并立即关闭，没有请求目标平台，也没验证代理认证或代理协议。
# True 只说明地址上的端口可连接，不能据此把平台 API 状态显示为已连通。
def _is_listening(proxy_url: str) -> bool:
    """代理地址对应的 TCP 端口是否真的在监听。"""
    parsed = urlparse(proxy_url)
    host = parsed.hostname
    port = parsed.port
    if not host or not port:
        return False

    try:
        # 检测所配置主机的 TCP 端口；默认地址在本机，也允许配置远端主机。
        # 超时设短，避免选择代理时被不可连接的地址拖慢。
        with socket.create_connection((host, port), timeout=0.2):
            return True
    except OSError:
        return False


# 候选顺序是统一主/备用配置，然后调用方补充的旧代理；相同地址只探测一次。
# 返回首个端口可连接的代理字符串，全不可用返回空字符串；是否直连由请求客户端决定。
def first_available_proxy(*extra_candidates: str) -> str:
    """按统一配置优先级返回第一个可用代理；旧插件配置仅作后备。"""
    seen = set()
    for proxy_url in (*configured_proxy_candidates(), *extra_candidates):
        proxy_url = (proxy_url or "").strip()
        if proxy_url and proxy_url not in seen:
            seen.add(proxy_url)
            if _is_listening(proxy_url):
                return proxy_url
    return ""
