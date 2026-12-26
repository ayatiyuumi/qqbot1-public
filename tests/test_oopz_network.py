"""Oopz DNS 接入回归：使用真正的 SDK / aiohttp，不登录、不连接 QQ。"""
import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import aiohttp
from Crypto.PublicKey import RSA
from oopz_sdk import OopzBot, OopzConfig
from oopz_sdk.config.settings import ProxyConfig
from oopz_sdk.exceptions import OopzConnectionError
from oopz_sdk.transport.http import HttpTransport

from src.bot_core.oopz_network import SystemDNSWebSocketTransport, use_system_dns


class OopzNetworkTests(unittest.IsolatedAsyncioTestCase):
    def ws_transport(self):
        config = SimpleNamespace(
            ws_url="wss://ws.oopz.cn",
            get_headers=lambda: {"X-DNS-Test": "local"},
            proxy=ProxyConfig(websocket="http://proxy.invalid:8080"),
        )
        return SystemDNSWebSocketTransport(config)

    async def test_websocket_reconnect_keeps_system_dns_headers_and_proxy(self):
        transport = self.ws_transport()
        ws = SimpleNamespace(closed=False, close=AsyncMock())
        with patch.object(aiohttp.ClientSession, "ws_connect", AsyncMock(return_value=ws)) as connect, \
             patch("oopz_sdk.transport.ws.build_aiohttp_proxy", return_value="http://proxy.invalid:8080") as proxy:
            try:
                await transport.connect()
                first = transport._session
                self.assertIsInstance(first.connector._resolver, aiohttp.ThreadedResolver)
                self.assertEqual(first.headers["X-DNS-Test"], "local")
                self.assertEqual(connect.call_args.kwargs["proxy"], "http://proxy.invalid:8080")
                proxy.assert_called_once_with(transport.config.ws_url, transport.config.proxy)
                self.assertTrue(connect.call_args.kwargs["autoping"])
                await transport.close()
                self.assertTrue(first.closed)
                ws.close.assert_awaited_once()
                await transport.connect()
                self.assertIsNot(first, transport._session)
                self.assertIsInstance(transport._session.connector._resolver, aiohttp.ThreadedResolver)
            finally:
                await transport.close()

    async def test_failed_handshake_can_close_and_reconnect_without_session_leak(self):
        transport = self.ws_transport()
        ws = SimpleNamespace(closed=False, close=AsyncMock())
        with patch.object(aiohttp.ClientSession, "ws_connect", AsyncMock(
            side_effect=[aiohttp.ClientConnectionError("test failure"), ws]
        )):
            try:
                with self.assertRaises(OopzConnectionError):
                    await transport.connect()
                failed = transport._session
                await transport.close()
                self.assertTrue(failed.closed)
                await transport.connect()
                self.assertIsInstance(transport._session.connector._resolver, aiohttp.ThreadedResolver)
            finally:
                await transport.close()

    async def test_cancelled_handshake_still_allows_sdk_cleanup(self):
        transport = self.ws_transport()
        entered = asyncio.Event()
        async def connecting(*args, **kwargs):
            entered.set()
            await asyncio.Event().wait()
        with patch.object(aiohttp.ClientSession, "ws_connect", side_effect=connecting):
            task = asyncio.create_task(transport.connect())
            await asyncio.wait_for(entered.wait(), timeout=2)
            session = transport._session
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            await transport.close()
            self.assertTrue(session.closed)

    async def test_real_sdk_http_services_keep_transport_and_recreate_system_session(self):
        # 测试生成自己的临时签名密钥；不会读取用户的环境变量或账号配置。
        config = OopzConfig(device_id="dns-test", person_uid="dns-test",
            jwt_token="dns-test", private_key=RSA.generate(1024).export_key())
        bot = OopzBot(config)
        original_http = bot.rest.transport
        original_factory = HttpTransport._ensure_client_session
        use_system_dns(bot)
        self.assertIs(bot.rest.transport, original_http)
        self.assertIs(HttpTransport._ensure_client_session, original_factory)
        self.assertIsInstance(bot.ws.transport, SystemDNSWebSocketTransport)
        try:
            first = await original_http._ensure_client_session()
            self.assertIsInstance(first.connector._resolver, aiohttp.ThreadedResolver)
            self.assertIs(await original_http._ensure_client_session(), first)
            await bot.rest.close()
            self.assertTrue(first.closed)
            second = await original_http._ensure_client_session()
            self.assertIsNot(second, first)
            self.assertIsInstance(second.connector._resolver, aiohttp.ThreadedResolver)
        finally:
            await bot.stop()
        self.assertTrue(second.closed)

    async def test_adapter_rejects_already_started_bot_before_changing_it(self):
        transport = self.ws_transport()
        session = aiohttp.ClientSession()
        transport._session = session
        # 用 SDK 的真实 HTTP 类，但不给它启动任何网络请求。
        http = HttpTransport(SimpleNamespace(get_headers=lambda: {}), None)
        bot = SimpleNamespace(ws=SimpleNamespace(transport=transport), rest=SimpleNamespace(transport=http))
        try:
            with self.assertRaisesRegex(RuntimeError, "连接启动前"):
                use_system_dns(bot)
            self.assertIs(bot.ws.transport, transport)
            self.assertNotIn("_ensure_client_session", http.__dict__)
        finally:
            await transport.close()


if __name__ == "__main__":
    unittest.main()
