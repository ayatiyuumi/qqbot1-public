"""热评报告分段：不抓 B 站，也不调用分析模型。"""

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import nonebot

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init(_env_file=None)

from src.plugins.comment_analysis import client, handlers
from src.plugins.comment_analysis.client import Samples
from src.plugins.comment_analysis.handlers import cloud_message, report_text, text_messages


class CommentReportSplitTests(unittest.TestCase):
    def test_long_hot_comment_splits_and_keeps_cq_as_text(self):
        samples = Samples(
            bvid="BV1xx411c7mD",
            title="标题",
            page=1,
            comments=["有评论"],
            hot=[{
                "author": "甲",
                "likes": 3,
                "text": "注意 [CQ:at,qq=all] " + ("评" * 3000),
            }],
        )
        text = report_text(samples, False)
        messages = text_messages(text)
        joined = "".join(segment.data["text"] for message in messages for segment in message)
        self.assertGreater(len(messages), 1)
        self.assertEqual(joined, text)
        self.assertIn("[CQ:at,qq=all]", joined)
        self.assertTrue(all(segment.type == "text" for message in messages for segment in message))

    def test_wordcloud_is_a_separate_message(self):
        message = cloud_message("评论词云", b"png")
        self.assertEqual([segment.type for segment in message], ["text", "image"])
        self.assertEqual(message[0].data["text"], "评论词云：\n")

    def test_pinned_comment_children_and_invalid_optional_fields(self):
        pinned = {"rpid": 1, "content": {"message": "置顶"}, "like": "错", "member": ["缺失"],
                  "replies": [{"rpid": 2, "content": {"message": "回复"}, "like": 999}]}
        other = {"rpid": 3, "like": "12", "content": {"message": "热门"}}
        samples = Samples("BV1xx411c7mD", "标题", 1)
        client.add_replies(
            {"upper": {"top": pinned}, "hots": [pinned, None, {"content": 5}, other], "replies": 1},
            samples.comments, samples.hot, set(),
        )
        self.assertEqual(samples.comments, ["置顶", "回复", "热门"])
        self.assertEqual([v["likes"] for v in samples.hot], [0, 12])
        self.assertEqual(samples.hot[0]["author"], "匿名")

    def test_stage_merge_does_not_modify_shared_comment_dictionaries(self):
        src = Samples("BV1xx411c7mD", "标题", 1, hot=[{"text": "初始"}])
        target = Samples("BV1xx411c7mD", "标题", 2)
        client._merge_stage(target, "comments", src)
        target.hot[0]["text"] = "本次修改"
        self.assertEqual(src.hot[0]["text"], "初始")
        self.assertEqual(target.page, 2)


class ReportDeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_split_after_appending_wordcloud_notice(self):
        sample = Samples("BV1xx411c7mD", "标题", 1, comments=["文本"])
        matcher = SimpleNamespace(send=AsyncMock())
        text = "热" * 2200
        with (
            patch.object(handlers, "report_text", return_value=text),
            patch.object(handlers, "render_result", return_value=SimpleNamespace(image=None, reason="no_words")),
        ):
            await handlers._send_report(matcher, sample, True)
        parts = [str(call.args[0]) for call in matcher.send.await_args_list]
        self.assertEqual("".join(parts), text + "\n评论词云没有可绘制词语。")
        self.assertTrue(all(len(part) <= 2200 for part in parts))

    async def test_first_cloud_failure_does_not_hide_the_other(self):
        sample = Samples("BV1xx411c7mD", "标题", 1, comments=["评论"], danmakus=["弹幕"])
        matcher = SimpleNamespace(send=AsyncMock(side_effect=[None, TimeoutError, None, None]))
        with patch.object(handlers, "render_result", return_value=SimpleNamespace(image=b"png")):
            await handlers._send_report(matcher, sample, True)
        calls = [call.args[0] for call in matcher.send.await_args_list]
        self.assertEqual(len(calls), 4)
        self.assertIn("弹幕词云已生成", str(calls[2]))
        self.assertEqual([seg.type for seg in calls[3]], ["text", "image"])
