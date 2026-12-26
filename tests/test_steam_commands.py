"""Steam 命令只使用临时目录和合成账号，不调用真实 Steam 或 QQ。"""

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, GroupMessageEvent, Message
from nonebot.exception import FinishedException

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init(_env_file=None)
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.steam_monitor import api, config, group_status, handlers, monitor, steamid

SID = "76561198000000000"
SID2 = "76561198000000001"


class SteamCommandTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        for attr in ("BINDINGS_FILE", "STATE_FILE", "LIBRARY_SETTINGS_FILE", "MONITOR_FILE"):
            self.enterContext(patch.object(config, attr, root / (attr + ".json")))
        self.enterContext(patch.object(config, "_cfg", return_value="offline"))
        self.enterContext(patch.object(api, "_api_get", AsyncMock(return_value={
            "response": {"success": 1, "steamid": SID},
        })))
        self.summaries = self.enterContext(patch.object(api, "_get_summaries", AsyncMock(return_value={
            SID: {"personaname": "样例账号", "steamid": SID},
        })))
        self.matcher = SimpleNamespace(send=AsyncMock(), finish=AsyncMock(side_effect=FinishedException))
        self.event = GroupMessageEvent.model_construct(group_id=110001, user_id=88)

    async def send(self, handler, *args):
        self.matcher.finish.reset_mock()
        with self.assertRaises(FinishedException):
            await handler(self.event, self.matcher, *args)
        return str(self.matcher.finish.await_args.args[0])

    async def test_invalid_ids_and_urls_are_not_sent_as_vanity_names(self):
        for raw in ("0", "0" * 17, "9" * 11, "9" * 17, "bad arg", "STEAM_0:2:257",
                    "[U:1:0]", "U:1:1234]", "[U:1:" + "9" * 5000 + "]", "STEAM_0:0:" + "1" * 5000,
                    "https://badsteamcommunity.com/id/demo", "https://example.invalid/" + SID,
                    "https://steamcommunity.com/profiles/123", "https://["):
            with self.subTest(raw=raw[:42]):
                sid, error = await steamid._resolve_steamid(raw)
                self.assertIsNone(sid)
                self.assertTrue(error)
        api._api_get.assert_not_awaited()

    async def test_supported_identifiers_and_qualified_profile_links(self):
        number = int(SID) - config._STEAM64_BASE
        for raw in (SID, str(number), f"STEAM_0:0:{number // 2}", f"[U:1:{number}]", f"U:1:{number}",
                    "HTTPS://WWW.STEAMCOMMUNITY.COM/profiles/" + SID + "/?l=schinese"):
            self.assertEqual(await steamid._resolve_steamid(raw), (SID, None))
        api._api_get.assert_not_awaited()
        self.assertEqual(await steamid._resolve_steamid("steamcommunity.com/id/demo-user/"), (SID, None))
        self.assertEqual(api._api_get.await_args.args[1]["vanityurl"], "demo-user")

    async def test_unexpected_vanity_response_or_network_detail_is_not_echoed(self):
        for payload in (None, {"response": []}, {"response": {"success": 1, "steamid": "bad"}},
                        {"response": {"message": "sensitive_detail"}}):
            api._api_get.return_value = payload
            sid, message = await steamid._resolve_steamid("example")
            self.assertIsNone(sid)
            self.assertNotIn("sensitive_detail", message)
        api._api_get.side_effect = OSError("sensitive_detail")
        self.assertNotIn("sensitive_detail", (await steamid._resolve_steamid("example"))[1])

    async def test_binding_storage_error_does_not_replace_existing_users(self):
        for bad in ("{", "[]", '{"44": {"broken": true}}', '{"22":{"steamid":"123","group_id":0}}'):
            with self.subTest(data=bad):
                config.BINDINGS_FILE.write_text(bad, encoding="utf-8")
                text = await self.send(handlers.handle_bind, Message(SID))
                self.assertIn("绑定", text)
                self.assertNotIn("已绑定", text)
                self.assertEqual(config.BINDINGS_FILE.read_text(encoding="utf-8"), bad)
        self.summaries.assert_not_awaited()

    async def test_concurrent_unbind_wins_over_an_older_network_response(self):
        config._save_bindings({"88": {"steamid": SID2, "group_id": 110001, "token": "old"}})

        async def answer(_):
            config._save_bindings({"89": {"steamid": SID2, "group_id": 110001, "token": "other"}})
            return {SID: {"steamid": SID}}

        self.summaries.side_effect = answer
        text = await self.send(handlers.handle_bind, Message(SID))
        self.assertNotIn("已绑定", text)
        self.assertEqual(list(config._load_bindings()), ["89"])

    async def test_corrupt_monitor_does_not_hide_the_actual_binding_result(self):
        config.MONITOR_FILE.write_text("broken", encoding="utf-8")
        text = await self.send(handlers.handle_bind, Message(SID))
        self.assertIn("已绑定", text)
        self.assertIn("监控", text)
        self.assertEqual(config._load_bindings()["88"]["steamid"], SID)
        text = await self.send(handlers.handle_unbind)
        self.assertIn("已解绑", text)
        self.assertFalse(config._load_bindings())
        self.assertEqual(config.MONITOR_FILE.read_text(encoding="utf-8"), "broken")

    async def test_legacy_format_and_other_members_extra_fields_survive_bind(self):
        config._save_bindings({"7": SID2, "8": {"steamid": SID2, "group_id": None, "tag": "legacy"}})
        self.summaries.side_effect = TimeoutError()
        text = await self.send(handlers.handle_bind, Message(SID))
        self.assertIn("已绑定", text)
        result = config._load_bindings()
        self.assertEqual(result["7"]["steamid"], SID2)
        self.assertEqual(result["8"]["tag"], "legacy")
        self.assertEqual(result["88"]["group_id"], 110001)

    async def test_settings_error_and_invalid_group_id_do_not_publish(self):
        for target in ("0", "9007199254740992", "9" * 5000):
            with self.subTest(target=target[:18]):
                self.assertIn("群号", await self.send(handlers.handle_library_setting, "开 " + target))
                self.assertFalse(config.LIBRARY_SETTINGS_FILE.exists())
        for data in ("{", '{"12": "bad"}', '{"12":{"enabled":"false","token":"x"}}'):
            config.LIBRARY_SETTINGS_FILE.write_text(data, encoding="utf-8")
            reply = await self.send(handlers.handle_library_setting, "开")
            self.assertNotIn("已开启", reply)
            self.assertEqual(config.LIBRARY_SETTINGS_FILE.read_text(encoding="utf-8"), data)
        self.assertFalse(monitor._enabled_library({"12": {"enabled": "false", "token": "x"}}, "12"))

    async def test_group_status_rechecks_members_after_fetching_qq_names(self):
        config._save_bindings({"88": {"steamid": SID, "group_id": 110001}})
        async def leave(**kwargs):
            config._save_bindings({})
            return [{"user_id": 88, "card": "已解绑成员"}]
        bot = SimpleNamespace(get_group_member_list=AsyncMock(side_effect=leave))
        with self.assertRaises(FinishedException):
            await handlers.handle_group_status(bot, self.event, self.matcher)
        replies = [str(call.args[0]) for call in self.matcher.send.await_args_list if call.args]
        self.assertNotIn("已解绑成员", "".join(replies))
        self.assertNotIn("样例账号", "".join(replies))

    def test_bad_player_metadata_does_not_break_another_members_status(self):
        accounts = {"a": ["1"], "b": ["2"], "c": ["3"]}
        players = {"a": {"gameid": "4"}, "b": {"personastate": []}, "c": {"personastate": 1}}
        for state in (["bad"], {"gameid": "4", "started_at": float("-inf")}):
            lines = group_status.format_status(accounts, players, {"a": state})
            self.assertIn("在线", lines[-1])
            self.assertNotIn("已观测", "".join(lines))

    async def test_info_error_does_not_print_the_proxy_address(self):
        with patch.object(config, "_proxy", return_value="http://proxy.invalid"), \
                patch.object(handlers.card, "_build_card", AsyncMock(side_effect=RuntimeError("ConnectError"))):
            text = await self.send(handlers.handle_info, Message(SID))
        self.assertNotIn("proxy.invalid", text)
