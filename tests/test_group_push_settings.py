"""后台群设置检查的时区、单次读取与损坏记录回归；不读取真实群配置。"""

import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from src import group_settings_access as settings


class GroupPushSettingsTests(unittest.TestCase):
    def test_push_reads_one_snapshot_for_quiet_and_disabled(self):
        # 第一份设置关闭 Steam；第二份已经开启。一次检查只能使用第一份快照，
        # 避免夜间判断与插件开关分别读文件而混用两次编辑的结果。
        with patch.object(settings, "load_json", side_effect=[
            {"groups": {"group_202": {"disabled_plugins": ["steam_monitor"]}}},
            {"groups": {"group_202": {}}},
        ]) as read:
            self.assertTrue(settings.should_skip_push(202, "steam_monitor"))
        read.assert_called_once()

    def test_night_hours_follow_beijing_time_including_boundaries(self):
        group = {"groups": {"group_202": {"quiet_hours": {"start": 23, "end": 7}}}}
        # UTC 15点对应北京时间23点，UTC 23点对应次日北京时间7点。
        # 固定绝对时间验证跨午夜边界，结果无需依赖测试机的本地时区。
        for utc_hour, quiet in ((14, False), (15, True), (22, True), (23, False)):
            timestamp = datetime(2026, 10, 7, utc_hour, tzinfo=timezone.utc).timestamp()
            with self.subTest(utc_hour=utc_hour), patch.object(settings, "load_json", return_value=group), \
                    patch.object(settings.time, "time", return_value=timestamp), \
                    patch("datetime.datetime", wraps=datetime) as host_clock:
                # 模拟部署机本地时钟采用 UTC；旧代码在函数内导入 datetime.now，
                # 会取错小时。无需修改机器时区，就能稳定验证两种部署得到一致结果。
                host_clock.now.return_value = datetime(2026, 10, 7, utc_hour)
                self.assertEqual(settings.is_quiet(202), quiet)
                self.assertEqual(settings.should_skip_push(202, "steam_monitor"), quiet)

    def test_daytime_hours_and_temporary_quiet(self):
        for entry, timestamp, quiet in (
            ({"quiet_hours": {"start": 10, "end": 12}}, datetime(2026, 10, 7, 2, tzinfo=timezone.utc).timestamp(), True),
            ({"quiet_hours": {"start": 10, "end": 12}}, datetime(2026, 10, 7, 4, tzinfo=timezone.utc).timestamp(), False),
            ({"quiet_until": 101}, 100, True),
            ({"quiet_until": 100}, 100, False),
        ):
            with self.subTest(entry=entry, timestamp=timestamp), \
                    patch.object(settings, "load_json", return_value={"groups": {"group_202": entry}}), \
                    patch.object(settings.time, "time", return_value=timestamp):
                self.assertEqual(settings.is_quiet(202), quiet)

    def test_invalid_group_record_does_not_break_background_poll(self):
        for entry in (None, [], ["broken"], "broken", 1):
            with self.subTest(entry=entry), patch.object(
                settings, "load_json", return_value={"groups": {"group_202": entry}},
            ):
                self.assertFalse(settings.is_quiet(202))
                self.assertFalse(settings.is_plugin_disabled(202, "steam_monitor"))
                self.assertFalse(settings.should_skip_push(202, "steam_monitor"))

    def test_invalid_durations_cannot_silence_a_group_forever(self):
        for value in (float("inf"), 10 ** 100, True, "300"):
            entry = {"quiet_until": value}
            with self.subTest(value=value), patch.object(settings, "load_json", return_value={"groups": {"group_202": entry}}), \
                    patch.object(settings.time, "time", return_value=200):
                self.assertFalse(settings.is_quiet(202))

    def test_protected_plugin_cannot_be_disabled_but_still_obeys_quiet(self):
        entry = {"disabled_plugins": ["group_settings"]}
        with patch.object(settings, "load_json", return_value={"groups": {"group_202": entry}}):
            self.assertFalse(settings.is_plugin_disabled(202, "group_settings"))
            self.assertFalse(settings.should_skip_push(202, "group_settings"))
            entry["quiet_until"] = 101
            with patch.object(settings.time, "time", return_value=100):
                self.assertTrue(settings.should_skip_push(202, "group_settings"))


if __name__ == "__main__":
    unittest.main()
