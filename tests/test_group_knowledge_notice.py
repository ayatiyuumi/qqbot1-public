"""群知识翻页列表发给 QQ 时，正文里的 CQ 码保持为文字。

直接按文件加载 notice.py，不导入插件入口，也不初始化 NoneBot。
"""

import importlib.util
import unittest
from pathlib import Path


def _load_notice():
    path = Path(__file__).resolve().parents[1] / "src/plugins/group_knowledge/notice.py"
    spec = importlib.util.spec_from_file_location("group_knowledge_notice_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


build_knowledge_page = _load_notice().build_knowledge_page


class KnowledgePageNoticeTests(unittest.TestCase):
    def test_stored_cq_stays_text_and_only_author_is_mentioned(self):
        messages = build_knowledge_page(
            [{
                "id": 3,
                "content": "地址 [CQ:at,qq=all]",
                "tags": ["服务器"],
                "created_by": "12345",
                "created_text": "2026-11-06 12:00",
            }],
            page=1,
            total_pages=1,
            suffix="小提示",
        )
        self.assertEqual(len(messages), 1)
        message = messages[0]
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

    def test_entry_without_tags_has_no_at(self):
        messages = build_knowledge_page(
            [{"id": 1, "content": "[CQ:image,file=https://example.invalid/a.png]", "tags": []}],
            page=1,
            total_pages=2,
            suffix="",
        )
        self.assertEqual(len(messages), 1)
        message = messages[0]
        self.assertTrue(all(seg.type == "text" for seg in message))
        self.assertTrue(any("[CQ:image," in seg.data.get("text", "") for seg in message))
        self.assertTrue(any("发送 /群记忆 2 翻页" in seg.data.get("text", "") for seg in message))

    def test_long_entry_splits_without_dropping_author_at(self):
        messages = build_knowledge_page(
            [{
                "id": 9,
                "content": "地址 [CQ:at,qq=all]\n" + ("记" * 3000),
                "tags": ["服务器"],
                "created_by": "12345",
                "created_text": "2026-11-06 12:00",
            }],
            page=1,
            total_pages=1,
            suffix="小提示",
        )
        self.assertGreater(len(messages), 1)
        text = "".join(
            seg.data.get("text", "")
            for message in messages
            for seg in message
            if seg.type == "text"
        )
        ats = [
            seg for message in messages for seg in message
            if seg.type == "at"
        ]
        self.assertEqual([str(seg.data.get("qq")) for seg in ats], ["12345"])
        self.assertIn("[CQ:at,qq=all]", text)
        self.assertIn("记" * 3000, text)
        self.assertIn("小提示", text)
        self.assertTrue(all(
            sum(len(seg.data.get("text", "")) for seg in message if seg.type == "text") <= 2200
            for message in messages
        ))


if __name__ == "__main__":
    unittest.main()
