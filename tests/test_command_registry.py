# 集中命名配置回归：用受控配置数据检查菜单入口与个人清除入口的名称、别名和非法配置回退。
# 命令注册发生在导入期；本文件核对配置读取结果，不把改 JSON 误当成已经重建响应器。
import unittest
from unittest.mock import patch

from src.command_registry import command_spec


class CommandRegistryTests(unittest.TestCase):
    def test_configured_name_and_aliases_are_normalized(self) -> None:
        with patch(
            "src.command_registry._load_commands",
            return_value={
                "sample.command": {"name": "/newname", "aliases": ["/old", "other"]}
            },
        ):
            name, aliases = command_spec("sample.command", "default")

        self.assertEqual(name, "newname")
        self.assertEqual(aliases, {"old", "other"})

    def test_name_and_aliases_share_normalization_without_duplicate_main_name(self) -> None:
        commands = {"sample": {
            "name": "  //Demo  ",
            "aliases": ["Demo", "/Demo", " /other ", "//other", "two words", "/ cmd", None, 123],
        }}
        self.assertEqual(command_spec("sample", "fallback", commands=commands), ("Demo", {"other"}))

    def test_invalid_config_safely_uses_default(self) -> None:
        with patch(
            "src.command_registry._load_commands",
            return_value={"sample.command": {"name": "has space", "aliases": ["/"]}},
        ):
            name, aliases = command_spec("sample.command", "default", {"fallback"})

        self.assertEqual(name, "default")
        self.assertEqual(aliases, set())


if __name__ == "__main__":
    unittest.main()
