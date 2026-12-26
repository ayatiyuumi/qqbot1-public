"""Steam HTTP 客户端在代理切换后会重建。"""

from __future__ import annotations

import asyncio
import unittest
from unittest.mock import patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.steam_monitor import config


class SteamProxyClientTests(unittest.IsolatedAsyncioTestCase):
    async def asyncTearDown(self) -> None:
        await config._close_client()

    async def asyncSetUp(self) -> None:
        await config._close_client()

    async def test_client_rebuilds_when_proxy_changes(self) -> None:
        with patch.object(config, "_proxy", return_value=""):
            first = config._get_client()
            same = config._get_client()
            self.assertIs(first, same)
        with patch.object(config, "_proxy", return_value="http://127.0.0.1:12334"):
            second = config._get_client()
            again = config._get_client()
            self.assertIsNot(first, second)
            self.assertIs(second, again)

    async def test_close_detaches_before_slow_aclose(self) -> None:
        with patch.object(config, "_proxy", return_value=""):
            first = config._get_client()
        started = asyncio.Event()
        release = asyncio.Event()
        original = first.aclose

        async def slow_aclose() -> None:
            started.set()
            await release.wait()
            await original()

        first.aclose = slow_aclose
        closing = asyncio.create_task(config._close_client())
        await asyncio.wait_for(started.wait(), timeout=2)
        with patch.object(config, "_proxy", return_value=""):
            second = config._get_client()
        self.assertIsNot(first, second)
        self.assertFalse(second.is_closed)
        release.set()
        await closing
        self.assertTrue(first.is_closed)

    async def test_client_does_not_enable_http2(self) -> None:
        with patch.object(config, "_proxy", return_value="http://127.0.0.1:12334"):
            client = config._get_client()
        pools = []
        transport = getattr(client, "_transport", None)
        if transport is not None and hasattr(transport, "_pool"):
            pools.append(transport._pool)
        for proxy in getattr(client, "_mounts", {}).values():
            if proxy is not None and hasattr(proxy, "_pool"):
                pools.append(proxy._pool)
        self.assertTrue(pools)
        self.assertFalse(any(getattr(pool, "_http2", False) for pool in pools))


if __name__ == "__main__":
    unittest.main()
