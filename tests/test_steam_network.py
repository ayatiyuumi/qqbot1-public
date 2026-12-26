"""Steam 下载与失败缓存回归测试：不加载机器人、真实配置或账号缓存。"""
import asyncio
import copy
import importlib.util
import io
import sys
import time
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import httpx
from PIL import Image


package = types.ModuleType('_steam_network_test')
package.__path__ = [str(Path(__file__).resolve().parents[1] / 'src/plugins/steam_monitor')]
package.config = types.SimpleNamespace()
sys.modules[package.__name__] = package
spec = importlib.util.spec_from_file_location(
    package.__name__ + '.api', Path(package.__path__[0]) / 'api.py')
api = importlib.util.module_from_spec(spec)
spec.loader.exec_module(api)


def image_bytes():
    buffer = io.BytesIO()
    Image.new('RGB', (8, 8), 'red').save(buffer, format='PNG')
    return buffer.getvalue()


class SteamNetworkTests(unittest.IsolatedAsyncioTestCase):
    async def test_malformed_player_response_is_not_an_explicit_not_found(self):
        with patch.object(api, "_api_get", AsyncMock()) as fetch:
            for bad in ({}, {"response": {"players": "not a list"}},
                        {"response": {"players": [{"steamid": "other"}]}}):
                fetch.return_value = bad
                with self.assertRaises(ValueError):
                    await api._get_summaries(["sample"])
            fetch.return_value = {"response": {"players": []}}
            self.assertEqual(await api._get_summaries(["sample"]), {})
            player = {"steamid": "sample", "personaname": "test"}
            fetch.return_value = {"response": {"players": [None, {}, player]}}
            self.assertEqual(await api._get_summaries(["sample"]), {"sample": player})

    async def asyncSetUp(self):
        self.cache = {}
        self.clients = []
        self.config = types.SimpleNamespace(
            _MAX_RETRIES=3, _CACHE_TTL=21600,
            _proxy=lambda: 'http://localhost:12334',
            _direct_fallback_enabled=lambda: False,
            _cfg=lambda key: 'test-key',
            _load_cache=lambda: copy.deepcopy(self.cache),
            _save_cache=Mock(), _close_client=AsyncMock(),
        )
        self.patches = [patch.object(api, 'config', self.config),
                        patch.object(api, '_retry_wait', AsyncMock())]
        for item in self.patches:
            item.start()

    async def asyncTearDown(self):
        for client in self.clients:
            await client.aclose()
        for item in reversed(self.patches):
            item.stop()

    def client(self, handler):
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        self.clients.append(client)
        self.config._get_client = lambda: client
        return client

    async def test_image_retries_temporary_error_and_decodes_response(self):
        calls = []
        content = image_bytes()
        def handler(request):
            calls.append(request)
            if len(calls) == 1:
                return httpx.Response(503)
            return httpx.Response(200, content=content)
        self.client(handler)
        self.assertEqual(await api._download_image('https://cdn.example/image.png'), content)
        self.assertEqual(len(calls), 2)
        self.config._close_client.assert_not_awaited()

    async def test_image_rejects_html_and_does_not_retry_permanent_404(self):
        calls = []
        def handler(request):
            calls.append(request)
            return httpx.Response(404) if request.url.path == '/missing' else httpx.Response(200, text='<html>blocked</html>')
        self.client(handler)
        self.assertIsNone(await api._download_image('https://cdn.example/blocked'))
        self.assertEqual(len(calls), 3)
        calls.clear()
        self.assertIsNone(await api._download_image('https://cdn.example/missing'))
        self.assertEqual(len(calls), 1)

    async def test_owned_games_missing_or_partial_response_is_not_empty_baseline(self):
        with patch.object(api, '_api_get', AsyncMock(return_value={'response': {}})):
            self.assertIsNone(await api._get_owned_games_full('user'))
        with patch.object(api, '_api_get', AsyncMock(return_value={'response': {'game_count': 3}})):
            self.assertIsNone(await api._get_owned_games_full('user'))
        with patch.object(api, '_api_get', AsyncMock(return_value={'response': {'game_count': 3, 'games': []}})):
            self.assertIsNone(await api._get_owned_games_full('user'))
        with patch.object(api, '_api_get', AsyncMock(return_value={'response': {'game_count': 0}})):
            self.assertEqual(await api._get_owned_games_full('user'), [])

    async def test_api_retry_keeps_shared_client_open(self):
        calls = []
        def handler(request):
            calls.append(request)
            if len(calls) == 1:
                raise httpx.ConnectError('temporary connection failure')
            return httpx.Response(200, json={'response': {'ok': True}})
        client = self.client(handler)
        self.config._close_client.side_effect = client.aclose
        self.assertEqual(await api._api_get('test/', {}), {'response': {'ok': True}})
        self.config._close_client.assert_not_awaited()
        self.assertFalse(client.is_closed)

    async def test_pool_timeout_retires_client_before_retry(self):
        calls = []

        def handler(request):
            calls.append(request)
            if len(calls) == 1:
                raise httpx.PoolTimeout("pool")
            return httpx.Response(200, json={"response": {"ok": True}})

        client = self.client(handler)
        retired = []
        self.config._retire_client = retired.append
        self.assertEqual(await api._api_get("test/", {}), {"response": {"ok": True}})
        self.assertEqual(retired, [client])
        self.assertFalse(client.is_closed)
        self.config._close_client.assert_not_awaited()

    async def test_api_failure_does_not_include_secret_url_in_message(self):
        def handler(request):
            raise httpx.ConnectError('https://example/?key=private-secret')
        self.client(handler)
        with self.assertRaises(ValueError) as caught:
            await api._api_get('test/', {'key': 'private-secret'})
        self.assertNotIn('private-secret', str(caught.exception))

    async def test_old_achievement_task_cannot_overwrite_new_library_or_extend_ttl(self):
        games = [{"appid": 1}]
        self.cache["user"] = {"games": games, "updated_at": 1234}
        with patch.object(api.asyncio, "sleep", AsyncMock()), patch.object(
            api, "_compute_achievements_summary", AsyncMock(return_value={"total": 2})
        ):
            await api._compute_and_cache_achievements("user", [{"appid": 9}])
            self.config._save_cache.assert_not_called()
            await api._compute_and_cache_achievements("user", games)
        entry = self.config._save_cache.call_args.args[0]["user"]
        self.assertEqual(entry["updated_at"], 1234)
        self.assertEqual(entry["achievements"], {"total": 2})

    async def test_duplicate_request_and_immediate_cancellation_release_slot(self):
        with patch.object(api, "_computing", set()), patch.object(api, "_achievement_tasks", {}):
            api._schedule_achievements("one", [])
            task = api._achievement_tasks["one"]
            api._schedule_achievements("one", [])
            self.assertIs(api._achievement_tasks["one"], task)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            await asyncio.sleep(0)
            self.assertFalse(api._achievement_tasks)
            self.assertFalse(api._computing)

    async def test_no_unlocks_need_no_schema_and_do_not_count_as_perfect(self):
        self.config._ACH_CONCURRENCY = 2
        self.config._ACH_RECENT = 5
        with (
            patch.object(api, "_get_achievements", AsyncMock(return_value=(0, 12, []))),
            patch.object(api, "_get_achievement_schema", AsyncMock()) as schema,
        ):
            summary = await api._compute_achievements_summary("u", [{"appid": 1, "playtime_forever": 3}])
        self.assertEqual(summary, {"total": 12, "achieved": 0, "perfect_games": 0, "recent": []})
        schema.assert_not_awaited()

    async def test_wrong_cache_timestamp_and_old_library_version_are_refetched(self):
        for stamp, version in (("today", 2), (time.time() + 1000, 2), (time.time(), 1)):
            self.cache["u"] = {"games": [], "games_version": version, "updated_at": stamp}
            with patch.object(api, "_get_owned_games_full", AsyncMock(return_value=[])) as fetch, patch.object(
                api, "_schedule_achievements",
            ):
                result = await api._get_game_stats("u")
            fetch.assert_awaited_once_with("u")
            self.assertEqual(result["games_version"], 2)

    async def test_failed_achievement_cache_is_invalidated_and_not_saved(self):
        self.cache['user'] = {
            'profile_card_achievements_at': time.time(),
            'profile_card_achievement_appids': ['730'],
            'profile_card_achievements': {'730': {'total': 0, 'achieved': 0, 'icon_urls': []}},
        }
        failed = {'730': {'status': 'unavailable', 'icon_urls': []}}
        with patch.object(api, '_get_profile_game_achievements', AsyncMock(return_value=failed)) as fetch:
            result = await api._get_profile_game_achievements_cached('user', [{'appid': 730}])
        fetch.assert_awaited_once()
        self.assertEqual(result['730']['status'], 'unavailable')
        self.config._save_cache.assert_not_called()

    async def test_failure_uses_previous_success_without_refreshing_timestamp(self):
        self.cache['user'] = {'profile_card_achievements': {
            '730': {'total': 1, 'achieved': 1, 'icon_urls': ['https://cdn.example/a.png']}}}
        failed = {'730': {'status': 'unavailable', 'icon_urls': []}}
        with patch.object(api, '_get_profile_game_achievements', AsyncMock(return_value=failed)):
            result = await api._get_profile_game_achievements_cached('user', [{'appid': 730}])
        self.assertEqual(result['730']['total'], 1)
        self.assertTrue(result['730']['stale'])
        self.config._save_cache.assert_not_called()

    async def test_schema_failure_preserves_real_achievement_progress(self):
        with patch.object(api, '_get_achievements', AsyncMock(return_value=(1, 12, []))), \
             patch.object(api, '_get_achievement_schema', AsyncMock(side_effect=ValueError('offline'))):
            result = await api._get_profile_game_achievements('user', [{'appid': 730}])
        self.assertEqual(result['730']['achieved'], 1)
        self.assertEqual(result['730']['total'], 12)
        self.assertEqual(result['730']['status'], 'partial')

    async def test_confirmed_empty_achievements_can_be_cached(self):
        with patch.object(api, '_get_achievements', AsyncMock(return_value=(0, 0, []))), \
             patch.object(api, '_get_achievement_schema', AsyncMock(return_value=None)):
            result = await api._get_profile_game_achievements_cached('user', [{'appid': 730}])
        self.assertEqual(result['730']['status'], 'ok')
        self.config._save_cache.assert_called_once()

    async def test_profile_items_failure_is_not_cached_for_six_hours(self):
        self.cache['user'] = {'profile_items_at': time.time(), 'profile_items_version': 3, 'profile_items': {}}
        with patch.object(api, '_get_profile_equipped', AsyncMock(return_value=None)) as fetch:
            result = await api._get_profile_equipped_cached('user')
        fetch.assert_awaited_once()
        self.assertEqual(result, {})
        self.config._save_cache.assert_not_called()

    async def test_profile_items_keeps_previous_background_on_failure(self):
        old = {'background_url': 'https://cdn.example/background.jpg'}
        self.cache['user'] = {'profile_items': old}
        with patch.object(api, '_get_profile_equipped', AsyncMock(return_value=None)):
            self.assertEqual(await api._get_profile_equipped_cached('user'), old)
        self.config._save_cache.assert_not_called()


if __name__ == '__main__':
    unittest.main()
