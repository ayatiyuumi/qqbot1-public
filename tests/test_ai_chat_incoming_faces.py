# -*- coding: utf-8 -*-
"""入站表情 / 表情卡片应变成可读中文，而不是 [json] 或裸 JSON。"""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, Message, MessageSegment


try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.bot_core import qq_mentions
from src.plugins.ai_chat import qq_faces


class IncomingFaceDescribeTests(unittest.TestCase):
    def test_system_face_id_maps_to_chinese(self) -> None:
        self.assertEqual(qq_faces.describe_face_id("182"), "[表情：笑哭]")
        self.assertEqual(qq_faces.describe_face_segment({"id": "264"}), "[表情：捂脸]")
        self.assertEqual(qq_faces.describe_face_id("99999"), "[表情：表情#99999]")

    def test_mface_uses_summary(self) -> None:
        self.assertEqual(
            qq_faces.describe_mface_segment({"summary": "[开机]"}),
            "[表情：开机]",
        )

    def test_emoji_json_card_becomes_face_label_not_json(self) -> None:
        payload = {
            "app": "com.tencent.qq.emoji",
            "meta": {"detail_1": {"desc": "[笑哭]", "title": "表情"}},
        }
        text = qq_faces.describe_json_segment({"data": json.dumps(payload, ensure_ascii=False)})
        self.assertEqual(text, "[表情：笑哭]")
        self.assertNotIn("json", text.lower())
        self.assertNotIn("{", text)

    def test_share_json_card_is_not_treated_as_chat_emoji(self) -> None:
        payload = {
            "app": "com.tencent.structmsg",
            "meta": {"detail_1": {"desc": "一篇文章", "title": "分享标题", "qqdocurl": "https://example.com"}},
        }
        data = {"data": json.dumps(payload, ensure_ascii=False)}
        self.assertFalse(qq_faces.is_emoji_content_segment("json", data))
        self.assertEqual(qq_faces.describe_json_segment(data), "[卡片消息：一篇文章]")

    def test_face_and_mface_are_chat_content(self) -> None:
        self.assertTrue(qq_faces.is_emoji_content_segment("face", {"id": "21"}))
        self.assertTrue(qq_faces.is_emoji_content_segment("mface", {"summary": "摸摸"}))


class MentionRenderFaceTests(unittest.TestCase):
    def test_text_with_mentions_keeps_face_description(self) -> None:
        message = Message([
            MessageSegment.face(182),
            MessageSegment.text("哈哈"),
        ])
        text = qq_mentions.text_with_mentions(message)
        self.assertEqual(text, "[表情：笑哭]哈哈")


class MentionResolverFaceTests(unittest.IsolatedAsyncioTestCase):
    async def test_render_includes_face(self) -> None:
        resolver = qq_mentions.MentionResolver(SimpleNamespace(), group_id=None)
        text = await resolver.render(Message([MessageSegment.face(319), MessageSegment.text("好耶")]))
        self.assertEqual(text, "[表情：比心]好耶")


if __name__ == "__main__":
    unittest.main()
