"""提醒发给 QQ 时，正文里的 CQ 码保持为文字，不会变成 @全体或图片。

直接按文件加载 notice.py，不导入插件入口，也不初始化 NoneBot。
"""

import importlib.util
import unittest
from pathlib import Path


def _load_notice():
    path = Path(__file__).resolve().parents[1] / "src/plugins/reminders/notice.py"
    spec = importlib.util.spec_from_file_location("reminder_notice_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_notice = _load_notice()
build_reminder_notice = _notice.build_reminder_notice
clip_notice_text = _notice.clip_notice_text


class ReminderNoticeTests(unittest.TestCase):
    def test_group_notice_mentions_only_owner_and_keeps_cq_text(self):
        message = build_reminder_notice(
            "内容：[CQ:at,qq=all] 开会", user_id=123, group=True,
        )
        self.assertEqual(message[0].type, "at")
        self.assertEqual(str(message[0].data["qq"]), "123")
        self.assertEqual(message[1].type, "text")
        self.assertIn("[CQ:at,qq=all]", message[1].data["text"])
        self.assertFalse(any(
            seg.type == "at" and str(seg.data.get("qq")) == "all" for seg in message
        ))

    def test_private_notice_keeps_cq_text(self):
        message = build_reminder_notice(
            "[CQ:image,file=https://example.invalid/a.png]", user_id=123, group=False,
        )
        self.assertEqual(len(message), 1)
        self.assertEqual(message[0].type, "text")
        self.assertIn("[CQ:image,", message[0].data["text"])

    def test_long_notice_keeps_opening_cq_and_stays_sendable(self):
        body = "[CQ:at,qq=all]" + ("开会" * 2000)
        clipped = clip_notice_text(body)
        self.assertLessEqual(len(clipped), _notice.NOTICE_TEXT_MAX)
        self.assertTrue(clipped.startswith("[CQ:at,qq=all]"))
        self.assertTrue(clipped.endswith("…"))
        self.assertEqual(clip_notice_text("短提醒"), "短提醒")
        message = build_reminder_notice(clipped, user_id=123, group=True)
        self.assertEqual(message[1].type, "text")
        self.assertIn("[CQ:at,qq=all]", message[1].data["text"])
        self.assertTrue(message[1].data["text"].endswith("…"))
        self.assertLessEqual(len(message[1].data["text"]), _notice.NOTICE_TEXT_MAX + 1)


if __name__ == "__main__":
    unittest.main()
