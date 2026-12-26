"""开黑通知里的游戏名保持文字，@ 只指向成员。不初始化 NoneBot。"""

import importlib.util
import unittest
from pathlib import Path


def _load_notice():
    path = Path(__file__).resolve().parents[1] / "src/plugins/_game_party/notice.py"
    spec = importlib.util.spec_from_file_location("game_party_notice_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


notice = _load_notice()


class PartyNoticeTests(unittest.TestCase):
    def test_game_name_cq_stays_text_and_all_is_not_mentioned(self):
        message = notice.party_message(
            "「[CQ:at,qq=all]」组队\n队长：",
            notice.At("12345"),
            suffix="小提示",
        )
        self.assertTrue(any(
            seg.type == "at" and str(seg.data.get("qq")) == "12345" for seg in message
        ))
        self.assertFalse(any(
            seg.type == "at" and str(seg.data.get("qq")) == "all" for seg in message
        ))
        self.assertTrue(any(
            seg.type == "text" and "[CQ:at,qq=all]" in seg.data.get("text", "") for seg in message
        ))
        self.assertTrue(any(seg.type == "text" and seg.data.get("text") == "\n小提示" for seg in message))

    def test_blank_at_is_skipped(self):
        message = notice.party_message(notice.At("all"), "满员")
        self.assertTrue(all(seg.type == "text" for seg in message))
        self.assertEqual(message[0].data["text"], "满员")


if __name__ == "__main__":
    unittest.main()
