"""引用撤回与自动复读在群聊安静模式下的行为。"""

import copy
import time
import unittest
import nonebot
from nonebot.adapters.onebot.v11 import Adapter


try:
    nonebot.get_driver()
except ValueError:
    nonebot.init(_env_file=None)
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.group_settings import config as group_settings_config


class ShutUpQuietModeTests(unittest.TestCase):
    def setUp(self) -> None:
        self._original_data = copy.deepcopy(group_settings_config._data)
        group_settings_config._data = {
            "groups": {
                "group_100": {
                    "disabled_plugins": [],
                    "quiet_until": time.time() + 3600,
                    "quiet_hours": None,
                }
            }
        }

    def tearDown(self) -> None:
        group_settings_config._data = self._original_data

    def test_quiet_mode_does_not_block_explicit_shut_up_request(self) -> None:
        self.assertTrue(group_settings_config.is_quiet("100"))
        self.assertFalse(
            group_settings_config.is_quiet_blocking_plugin("100", "shut_up")
        )

    def test_quiet_mode_still_blocks_automatic_repeat(self) -> None:
        self.assertTrue(
            group_settings_config.is_quiet_blocking_plugin("100", "repeat_machine")
        )


if __name__ == "__main__":
    unittest.main()
