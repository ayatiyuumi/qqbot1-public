"""只使用合成设置和模拟框架，覆盖空值、大小写和读取优先级。"""

import os
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from src.bot_core import runtime_settings as settings


class RuntimeSettingsTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.cfg = SimpleNamespace(test_key="file")
        self.driver = self.enterContext(patch.object(settings, "get_driver", return_value=SimpleNamespace(config=self.cfg)))

    def test_environment_wins_and_is_not_cached(self):
        os.environ["TEST_KEY"] = " env "
        self.assertEqual(settings.read_setting("test_key"), " env ")
        self.assertEqual(settings.stripped_setting("TEST_KEY", "default"), "env")
        self.driver.assert_not_called()
        os.environ["TEST_KEY"] = ""
        self.assertEqual(settings.read_setting("Test_Key"), "file")

    def test_case_and_false_values(self):
        for value in (0, False):
            self.cfg.test_key = value
            self.assertEqual(settings.read_setting("TEST_KEY", "default"), str(value))
            self.assertEqual(settings.stripped_setting("TEST_KEY", "default"), str(value))
        self.cfg.test_key = ""
        self.cfg.TEST_KEY = "upper"
        self.assertEqual(settings.read_setting("test_key"), "upper")
        self.assertEqual(settings.stripped_setting("TEST_KEY", "default"), "default")

    def test_unavailable_driver_leaves_default(self):
        self.driver.side_effect = ValueError("offline")
        self.assertEqual(settings.read_setting("TEST_KEY", "fallback"), "fallback")
        self.assertEqual(settings.stripped_setting("TEST_KEY", "fallback"), "fallback")
