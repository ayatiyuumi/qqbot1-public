# JSON 存储回归：使用临时文件核对读取、默认值和原子写入，避免测试覆盖机器人运行数据。
# 原子替换只能保证单次文件更新完整；它与多文件事务、跨进程业务锁是不同的保障。
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.bot_core.json_store import atomic_write_json, load_json


class JsonStoreTests(unittest.TestCase):
    def test_round_trip_keeps_unicode(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "nested" / "data.json"
            expected = {"消息": "你好", "items": [1, 2, 3]}

            atomic_write_json(path, expected)

            self.assertEqual(load_json(path), expected)
            self.assertIn("你好", path.read_text(encoding="utf-8"))

    def test_failed_replace_keeps_old_file_and_removes_temp_file(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "data.json"
            path.write_text(json.dumps({"old": True}), encoding="utf-8")

            with patch("src.bot_core.json_store.os.replace", side_effect=OSError("boom")):
                with self.assertRaises(OSError):
                    atomic_write_json(path, {"new": True})

            self.assertEqual(load_json(path), {"old": True})
            self.assertEqual(list(path.parent.glob(".data.json.*.tmp")), [])


if __name__ == "__main__":
    unittest.main()
