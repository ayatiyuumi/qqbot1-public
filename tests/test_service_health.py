# -*- coding: utf-8 -*-
"""service_health probes and Chinese summary; no real API keys in asserts."""

from __future__ import annotations

from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile

import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import nonebot
from nonebot.adapters.onebot.v11 import Adapter

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init(_env_file=None)
    nonebot.get_driver().register_adapter(Adapter)

from src.bot_core import service_health, sqlite_store
from src.plugins.bot_info import handlers


class ServiceHealthTests(unittest.IsolatedAsyncioTestCase):
    def test_format_chinese_summary(self) -> None:
        items = [
            service_health.CheckItem("NapCat/OneBot", True, "ok-detail"),
            service_health.CheckItem("DeepSeek", False, "fail-detail"),
        ]
        text = service_health.format_chinese_summary(items)
        self.assertIn("NapCat/OneBot", text)
        self.assertIn("DeepSeek", text)
        self.assertIn("ok-detail", text)
        self.assertIn("fail-detail", text)
        self.assertTrue("1" in text)

    def test_format_all_ok(self) -> None:
        items = [service_health.CheckItem("SQLite", True, "readable")]
        text = service_health.format_chinese_summary(items, title="[deps]")
        self.assertIn("[deps]", text)
        self.assertIn("SQLite", text)

    def test_deepseek_endpoint_no_key_leak(self) -> None:
        with patch.dict(
            "os.environ",
            {
                "DEEPSEEK_API_KEY": "sk-secret-should-not-appear",
                "DEEPSEEK_BASE_URL": "https://api.deepseek.com",
            },
            clear=False,
        ):
            base, has_key = service_health.deepseek_endpoint()
        self.assertTrue(has_key)
        self.assertEqual(base, "https://api.deepseek.com")
        self.assertNotIn("sk-secret", base)

    async def test_check_onebot_connected(self) -> None:
        bot = AsyncMock()
        bot.get_login_info = AsyncMock(return_value={"user_id": 1})
        item = await service_health.check_onebot(bot)
        self.assertTrue(item.ok)
        self.assertEqual(item.name, "NapCat/OneBot")

    async def test_check_onebot_no_bots(self) -> None:
        with patch("nonebot.get_bots", return_value={}):
            item = await service_health.check_onebot(None)
        self.assertFalse(item.ok)

    async def test_check_deepseek_no_key(self) -> None:
        with patch.object(
            service_health,
            "deepseek_endpoint",
            return_value=("https://api.deepseek.com", False),
        ):
            item = await service_health.check_deepseek()
        self.assertFalse(item.ok)

    async def test_check_deepseek_reachable(self) -> None:
        mock_resp = MagicMock()
        mock_resp.status_code = 401

        class _Client:
            def __init__(self, *a, **k):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def get(self, url):
                return mock_resp

        with patch.object(
            service_health,
            "deepseek_endpoint",
            return_value=("https://api.deepseek.com", True),
        ):
            with patch("httpx.AsyncClient", _Client):
                item = await service_health.check_deepseek()
        self.assertTrue(item.ok)
        self.assertIn("401", item.detail)
        self.assertNotIn("sk-", item.detail)

    def test_check_sqlite_readable(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "聊天 #1.db"
            with patch.object(sqlite_store, "DEFAULT_DB", path):
                self.assertFalse(service_health.check_sqlite().ok)
                self.assertFalse(path.exists())
                with closing(sqlite3.connect(path)) as conn:
                    conn.execute("CREATE TABLE meta (value TEXT)")
                snapshot = path.read_bytes()
                item = service_health.check_sqlite()
                self.assertFalse(item.ok)
                self.assertIn("chat_sessions", item.detail)
                self.assertEqual(path.read_bytes(), snapshot)
                with closing(sqlite3.connect(path)) as conn:
                    for table in ("topics", "stickers", "chat_sessions"):
                        conn.execute(f"CREATE TABLE {table} (value TEXT)")
                self.assertTrue(service_health.check_sqlite().ok)

    def test_deepseek_selection_has_no_implicit_model_fallback(self):
        with (
            patch.dict("os.environ", {"DEEPSEEK_API_KEY": "", "DEEPSEEK_BASE_URL": "https://api.example"}),
            patch.object(service_health, "load_search_models", side_effect=ValueError) as load,
        ):
            self.assertEqual(service_health.deepseek_endpoint(), ("https://api.example", False))
            load.assert_called_once_with("deepseek")

    async def test_speech_requires_known_schema_and_never_contacts_tts(self):
        from src.plugins.ai_chat import config

        calls = []
        payload = {}
        status = 404
        async def respond(request):
            calls.append((request.method, str(request.url)))
            return httpx.Response(status, json=payload)

        real_client = httpx.AsyncClient
        with (
            patch.dict("os.environ", {"TTS_MODE": "gptsovits", "GPT_SOVITS_DIR": ""}),
            patch.object(config, "TTS_API_URL", "http://127.0.0.1:9880/test/tts/?test=not-public"),
            patch.object(service_health.httpx, "AsyncClient",
                         side_effect=lambda **kw: real_client(transport=httpx.MockTransport(respond), **kw)),
        ):
            item = await service_health.check_gptsovits()
            self.assertFalse(item.ok)
            self.assertNotIn("not-public", item.detail)
            status = 200
            routes = ("/tts", "/set_gpt_weights", "/set_sovits_weights")
            payload["paths"] = list(routes)
            self.assertFalse((await service_health.check_gptsovits()).ok)
            payload["paths"] = {route: {} for route in routes}
            self.assertTrue((await service_health.check_gptsovits()).ok)
        self.assertEqual(calls, [("GET", "http://127.0.0.1:9880/test/openapi.json")] * 3)

    def test_can_view_status_uses_ai_memory(self) -> None:
        with patch("src.plugins.bot_info.handlers.has_admin_role", return_value=True):
            self.assertTrue(handlers.can_view_status(12345))
        with patch("src.plugins.bot_info.handlers.has_admin_role", return_value=False):
            with patch("src.plugins.bot_info.handlers.get_driver") as gd:
                gd.return_value.config.superusers = {"999"}
                self.assertTrue(handlers.can_view_status(999))
                self.assertFalse(handlers.can_view_status(111))

    def test_botinfo_still_formats(self) -> None:
        text = handlers.format_info(latency_ms=12.0, plugin_count=3, persona="ZY")
        self.assertIn("12 ms", text)
        self.assertIn("ZY", text)

    def test_botstatus_is_separate_command(self) -> None:
        src = Path(__file__).resolve().parents[1] / "src/plugins/bot_info/handlers.py"
        # Path imported below
        text = src.read_text(encoding="utf-8")
        self.assertIn("botstatus = on_command", text)
        self.assertIn("service_health", text)
        self.assertIn("_startup_soft_health", text)
        self.assertIn("soft_startup_check", text)
        self.assertIn("_startup_soft_health", text)


if __name__ == "__main__":
    unittest.main()
