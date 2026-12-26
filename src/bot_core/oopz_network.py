"""Oopz 的系统 DNS 接入层：供监控插件和独立调试脚本共用。

Windows 上，aiohttp 在装有 aiodns 时可能自动选用它的异步解析器。
某些网卡 / VPN 的 DNS 配置只能被系统解析器正确读取，此时系统能解析
域名，aiodns 却会报 Could not contact DNS servers。这里仅为 Oopz
指定 ThreadedResolver（在线程里调用系统 DNS），不用修改全局网络设置。

插件只需在创建 OopzBot 后调用 use_system_dns。先读这个入口，再看两个会话工厂：
WebSocket 重连和 REST 查询都创建带系统解析器的 aiohttp 会话。入口自身不联网；
之后的连接、代理、认证、关闭仍由 SDK 执行，升级 SDK 时应核对这里使用的内部字段。
"""
from types import MethodType

import aiohttp
from oopz_sdk.transport.http import HttpTransport
from oopz_sdk.transport.ws import WebSocketTransport


async def _system_dns_session(headers) -> aiohttp.ClientSession:
    """会话拥有连接池，SDK 关闭会话时也会正常释放连接池。"""
    connector = aiohttp.TCPConnector(resolver=aiohttp.ThreadedResolver())
    try:
        return aiohttp.ClientSession(headers=headers, connector=connector)
    except BaseException:
        # headers 等参数异常时，会话还没创建成功，也不能遗留连接池。
        await connector.close()
        raise


class SystemDNSWebSocketTransport(WebSocketTransport):
    """只接管会话创建，握手、代理、收发和关闭仍交给 SDK。"""

    async def connect(self) -> None:
        # SDK 每次断线都会关闭并清空会话，所以每轮重连都要指定解析器。
        # 只在第一次连接前塞一个会话，第二轮就会退回有问题的默认 DNS。
        if self._session is None or self._session.closed:
            self._session = await _system_dns_session(self.config.get_headers())
        await super().connect()


async def _ensure_system_http_session(transport) -> aiohttp.ClientSession:
    """昵称、房间查询也通过 aiohttp，和 WebSocket 使用相同的 DNS。"""
    session = transport._client_session
    if session is None or session.closed:
        session = await _system_dns_session(transport.headers)
        transport._client_session = session
    return session


def use_system_dns(bot) -> None:
    """在 OopzBot 构造后、run() 前调用；不会登录，也不会发请求。

    oopz-sdk 0.15.0 没有公开的 session / connector 工厂参数，因此这里
    将兼容 SDK 内部字段的代码集中在一处。REST 的各个 service 共用同一个
    transport：只给这个实例绑定会话工厂，保留它们已有的引用、签名和鉴权。
    不修改 aiohttp 或 SDK 的全局类，其他插件仍使用各自的连接方式。
    """
    ws = bot.ws.transport
    http = bot.rest.transport
    if not isinstance(ws, WebSocketTransport) or not isinstance(http, HttpTransport):
        raise RuntimeError("Oopz SDK 传输接口已变更，请检查系统 DNS 接入层兼容性")
    # 必须先检查完再修改，避免不兼容时留下只改了一半的实例。
    if not hasattr(ws, "_session") or not hasattr(http, "_client_session"):
        raise RuntimeError("Oopz SDK 会话接口已变更，请检查系统 DNS 接入层兼容性")
    if ws._session is not None or http._client_session is not None:
        raise RuntimeError("Oopz 系统 DNS 必须在连接启动前设置")
    bot.ws.transport = SystemDNSWebSocketTransport(ws.config)
    http._ensure_client_session = MethodType(_ensure_system_http_session, http)
