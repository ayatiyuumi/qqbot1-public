"""退群摘推送目标：只动临时目录里的配置，不连 QQ。"""
import json
import unittest
from pathlib import Path
from types import SimpleNamespace

from src.bot_core.json_store import atomic_write_json
from src.bot_core.left_group import (
    collect_push_group_ids,
    drop_groups_not_in,
    drop_push_target,
    is_left_group_error,
    live_group_ids,
)
from src.group_settings_access import push_group_label
from unittest.mock import patch


class LeftGroupTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.plugins = self.root / "plugins"
        self.data = self.root / "data"
        self._write(self.plugins / "bilibili_monitor" / "config.json", {
            "subscriptions": [
                {
                    "uid": "1",
                    "name": "甲",
                    "groups": [111, 222],
                    "target_tokens": {"111": "tok", "222": "keep"},
                },
                {"uid": "2", "name": "乙", "groups": [111]},
            ],
        })
        self._write(self.plugins / "twitter_monitor" / "config.json", {
            "subscriptions": [{"screen_name": "a", "groups": [111], "target_tokens": {"111": "x"}}],
        })
        self._write(self.plugins / "oopz_monitor" / "config.json", {"groups": [111, 222]})
        self._write(self.plugins / "steam_monitor" / "bindings.json", {
            "9": {"steamid": "7656119", "group_id": 111, "token": "t"},
            "8": {"steamid": "7656118", "group_id": 222, "token": "u"},
        })
        self._write(self.plugins / "reminders" / "reminders.json", {
            "reminders": [
                {"id": 1, "group_id": 111, "content": "群里"},
                {"id": 2, "group_id": None, "content": "私聊"},
            ],
        })
        self._write(self.data / "morning_news_push.json", {
            "v": 1,
            "groups": {"111": {"enabled": True}, "222": {"enabled": True}},
        })
        self._write(self.plugins / "bilibili_monitor" / "delivery.json", {
            "last_guid": {"1": "seen"},
            "events": [{"id": "e", "targets": [{"gid": "111"}]}],
        })

    def _write(self, path: Path, data: dict):
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(path, data)

    def _read(self, path: Path):
        return json.loads(path.read_text(encoding="utf-8"))

    def test_parse_error_with_same_retcode_is_not_a_leave(self):
        exc = RuntimeError("ActionFailed")
        exc.info = {"retcode": 1200, "wording": "消息体无法解析"}
        self.assertFalse(is_left_group_error(exc))
        gone = RuntimeError("发送失败")
        gone.info = {"retcode": 1200, "wording": "发送失败，你已被移出该群，请重新加群。"}
        self.assertTrue(is_left_group_error(gone))

    def test_drop_removes_push_targets_and_keeps_seen_state(self):
        notes = drop_push_target(111, plugins_dir=self.plugins, data_dir=self.data)
        self.assertTrue(notes)
        bili = self._read(self.plugins / "bilibili_monitor" / "config.json")
        self.assertEqual(bili["subscriptions"][0]["groups"], [222])
        self.assertEqual(bili["subscriptions"][0]["target_tokens"], {"222": "keep"})
        self.assertEqual(bili["subscriptions"][1]["groups"], [])
        twitter = self._read(self.plugins / "twitter_monitor" / "config.json")
        self.assertEqual(twitter["subscriptions"][0]["groups"], [])
        self.assertNotIn("target_tokens", twitter["subscriptions"][0])
        oopz = self._read(self.plugins / "oopz_monitor" / "config.json")
        self.assertEqual(oopz["groups"], [222])
        steam = self._read(self.plugins / "steam_monitor" / "bindings.json")
        self.assertNotIn("9", steam)
        self.assertEqual(steam["8"]["group_id"], 222)
        reminders = self._read(self.plugins / "reminders" / "reminders.json")
        self.assertEqual([item["id"] for item in reminders["reminders"]], [2])
        morning = self._read(self.data / "morning_news_push.json")
        self.assertEqual(list(morning["groups"]), ["222"])
        delivery = self._read(self.plugins / "bilibili_monitor" / "delivery.json")
        self.assertEqual(delivery["last_guid"], {"1": "seen"})
        self.assertEqual(delivery["events"][0]["targets"][0]["gid"], "111")

    def test_empty_live_list_drops_nothing(self):
        self.assertEqual(
            drop_groups_not_in(set(), plugins_dir=self.plugins, data_dir=self.data),
            [],
        )
        self.assertIn("111", collect_push_group_ids(plugins_dir=self.plugins, data_dir=self.data))

    def test_incomplete_or_invalid_list_is_not_evidence_of_removal(self):
        valid = [{"group_id": 111}, SimpleNamespace(group_id=" 222 ")]
        self.assertEqual(live_group_ids(valid), {"111", "222"})
        for invalid in (None, {}, True, 0, "0", "0202", "abc", "", "3.14"):
            self.assertEqual(live_group_ids([*valid, {"group_id": invalid}]), set())
            self.assertEqual(
                drop_groups_not_in({str(invalid), 222}, plugins_dir=self.plugins, data_dir=self.data),
                [],
            )
        self.assertEqual(collect_push_group_ids(plugins_dir=self.plugins, data_dir=self.data), {"111", "222"})

    def test_damaged_subscription_collection_is_untouched(self):
        path = self.plugins / "bilibili_monitor" / "config.json"
        self._write(path, {"subscriptions": 4})
        self.assertIn("111", collect_push_group_ids(plugins_dir=self.plugins, data_dir=self.data))
        drop_push_target(111, plugins_dir=self.plugins, data_dir=self.data)
        self.assertEqual(self._read(path), {"subscriptions": 4})

    def test_live_list_drops_only_absent_groups(self):
        notes = drop_groups_not_in({"222"}, plugins_dir=self.plugins, data_dir=self.data)
        self.assertTrue(any(note.startswith("111") for note in notes))
        self.assertNotIn("111", collect_push_group_ids(plugins_dir=self.plugins, data_dir=self.data))
        self.assertIn("222", collect_push_group_ids(plugins_dir=self.plugins, data_dir=self.data))

    def test_push_group_label_marks_disabled_plugin_only(self):
        with patch("src.group_settings_access.is_plugin_disabled", return_value=True):
            self.assertEqual(push_group_label(20002, "bilibili_monitor"), "20002（本群已关）")
        with patch("src.group_settings_access.is_plugin_disabled", return_value=False):
            self.assertEqual(push_group_label("20003", "twitter_monitor"), "20003")
        self.assertEqual(push_group_label("（无群）", "bilibili_monitor"), "（无群）")
