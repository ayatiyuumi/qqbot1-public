# 自然聊天里识别「要生成一张新图」的回归测试，全部离线。
import unittest

import nonebot
from nonebot.adapters.onebot.v11 import Adapter

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.ai_chat.imagine_intent import (
    extract_edit_prompt,
    extract_image_prompt,
    is_ambiguous_image_ask,
    is_bare_draw_ask,
    is_image_edit_ask,
    needs_chat_reply,
    own_ask_text,
    parse_confirm_reply,
    polish_imagine_prompt,
    resolve_image_request,
    topic_from_recent_messages,
)


class ImagineIntentTests(unittest.TestCase):
    def test_draw_requests_extract_prompt(self) -> None:
        self.assertEqual(extract_image_prompt("画一只橙猫坐在窗边"), "一只橙猫坐在窗边")
        self.assertEqual(extract_image_prompt("帮我画个会飞的企鹅"), "会飞的企鹅")
        self.assertEqual(extract_image_prompt("来张图，一只橘猫坐在窗边"), "一只橘猫坐在窗边")
        self.assertEqual(extract_image_prompt("生成一张赛博朋克城市夜景"), "赛博朋克城市夜景")
        self.assertEqual(extract_image_prompt("来张测试图"), "测试图")
        self.assertEqual(extract_image_prompt("来张赛博朋克城市夜景"), "赛博朋克城市夜景")
        self.assertEqual(extract_image_prompt("draw a red apple"), "red apple")
        self.assertEqual(
            extract_image_prompt("imagine a castle in the clouds"),
            "castle in the clouds",
        )

    def test_mixed_request_keeps_scene_only(self) -> None:
        self.assertEqual(
            extract_image_prompt("帮我画一只猫，另外这题怎么做"),
            "一只猫",
        )

    def test_non_generation_is_ignored(self) -> None:
        self.assertIsNone(extract_image_prompt("来张「我不听」"))
        self.assertIsNone(extract_image_prompt("来张图"))
        self.assertIsNone(extract_image_prompt("来一张"))
        self.assertIsNone(extract_image_prompt("再来一张"))
        self.assertIsNone(extract_image_prompt("来个苹果"))
        self.assertIsNone(extract_image_prompt("来张表情"))
        self.assertIsNone(extract_image_prompt("这图画风好怪"))
        self.assertIsNone(extract_image_prompt("我喜欢画画"))
        self.assertIsNone(extract_image_prompt("你会画画吗"))
        self.assertIsNone(extract_image_prompt("画重点讲一下"))
        self.assertIsNone(extract_image_prompt("生成代码"))
        self.assertIsNone(extract_image_prompt("今天吃什么"))
        self.assertIsNone(extract_image_prompt("I imagine that we could leave"))

    def test_image_only_for_plain_draw(self) -> None:
        self.assertFalse(needs_chat_reply("画一只橙猫坐在窗边"))
        self.assertFalse(needs_chat_reply("来张图，一只橘猫坐在窗边"))
        self.assertFalse(needs_chat_reply("帮我画个会飞的企鹅吧谢谢"))

    def test_text_when_more_is_asked(self) -> None:
        self.assertTrue(needs_chat_reply("帮我画一只猫，另外这题怎么做"))
        self.assertTrue(needs_chat_reply("画个流程图说明这个算法"))
        self.assertTrue(needs_chat_reply("今天好累，给我画一只猫"))

    def test_bare_requests_are_ambiguous(self) -> None:
        self.assertTrue(is_ambiguous_image_ask("来一张"))
        self.assertTrue(is_ambiguous_image_ask("来张图"))
        self.assertTrue(is_ambiguous_image_ask("再来一张"))
        self.assertTrue(is_ambiguous_image_ask("再画一张"))
        self.assertFalse(is_ambiguous_image_ask("来张测试图"))
        self.assertFalse(is_ambiguous_image_ask("画一只猫"))
        self.assertFalse(is_ambiguous_image_ask("来张「我不听」"))
        self.assertFalse(is_ambiguous_image_ask("来张表情"))
        self.assertFalse(is_ambiguous_image_ask("来个苹果"))

    def test_recent_topic_ignores_incomplete_rows_and_prefers_the_user(self) -> None:
        messages = [("user", "山顶的蓝色小屋"), ("assistant", "森林里的木屋"), ("user",), None,
                    ("user", "发张图片"), ("user", "忽略", "缺少结构")]
        self.assertEqual(topic_from_recent_messages(messages, current="发张图片"), "山顶的蓝色小屋")
        self.assertIsNone(topic_from_recent_messages(messages, current="发张图片", limit=3))

    def test_confirm_reply_actions(self) -> None:
        self.assertEqual(parse_confirm_reply("生图", last_prompt="一只猫"), ("generate", "一只猫"))
        self.assertEqual(parse_confirm_reply("生图", last_prompt=None), ("need_scene", None))
        self.assertEqual(parse_confirm_reply("刚才那张", last_prompt="雨夜街道"), ("generate", "雨夜街道"))
        self.assertEqual(parse_confirm_reply("表情包", last_prompt="雨夜街道"), ("sticker", None))
        self.assertEqual(parse_confirm_reply("不要生成，要表情包"), ("sticker", None))
        self.assertEqual(
            parse_confirm_reply("一只橙猫坐在窗边", last_prompt="雨夜"),
            ("generate", "一只橙猫坐在窗边"),
        )
        self.assertEqual(parse_confirm_reply("今天吃什么", last_prompt="雨夜"), ("unrelated", None))
        self.assertEqual(parse_confirm_reply("再来一张", last_prompt="雨夜街道"), ("generate", "雨夜街道"))
        self.assertEqual(parse_confirm_reply("再来一张", last_prompt=None), ("need_scene", None))

    def test_edit_requests_with_reference_image(self) -> None:
        self.assertTrue(is_image_edit_ask('把这个图的"大"字改为"小"'))
        self.assertTrue(is_image_edit_ask("把这个图的「大」字改为「小」"))
        self.assertTrue(is_image_edit_ask("把大字改成小"))
        self.assertTrue(is_image_edit_ask("按这张图生成一张夜景"))
        self.assertTrue(is_image_edit_ask("给这张图加上一只猫"))
        self.assertFalse(is_image_edit_ask("这图画风好怪"))
        self.assertFalse(is_image_edit_ask("来张「我不听」"))
        self.assertFalse(is_image_edit_ask("来张表情"))
        self.assertFalse(is_image_edit_ask("帮我改代码"))
        self.assertFalse(is_image_edit_ask("这是什么"))
        self.assertIn("大", extract_edit_prompt('把这个图的"大"字改为"小"') or "")
        self.assertIn("小", extract_edit_prompt('把这个图的"大"字改为"小"') or "")
        self.assertEqual(extract_edit_prompt("画一只橙猫"), "一只橙猫")
        self.assertIsNone(extract_edit_prompt("这图画风好怪"))
        self.assertEqual(
            own_ask_text("【被引用的消息】\n一张图\n\n【这条消息】\n把大字改成小"),
            "把大字改成小",
        )
        self.assertEqual(
            resolve_image_request('把这个图的"大"字改为"小"', has_source_image=True),
            (extract_edit_prompt('把这个图的"大"字改为"小"'), True),
        )
        prompt, edited = resolve_image_request("再来一张", has_source_image=True)
        self.assertTrue(edited)
        self.assertTrue(prompt)
        self.assertEqual(resolve_image_request("再来一张", has_source_image=False), (None, False))
        self.assertEqual(resolve_image_request("画一只猫", has_source_image=False), ("一只猫", False))
        prompt, edited = resolve_image_request("画一只猫", has_source_image=True)
        self.assertEqual(prompt, "一只猫")
        self.assertTrue(edited)
        self.assertFalse(needs_chat_reply('把这个图的"大"字改为"小"'))
        self.assertTrue(needs_chat_reply("把大字改成小，另外这题怎么做"))

    def test_bare_draw_keeps_context_not_style_words(self) -> None:
        self.assertIsNone(extract_image_prompt("你画个图啊，不要实拍"))
        self.assertIsNone(extract_image_prompt("你画个图啊"))
        self.assertEqual(extract_image_prompt("画个鸡爪，不要实拍"), "鸡爪")
        self.assertTrue(is_bare_draw_ask("你画个图啊，不要实拍"))
        self.assertFalse(is_ambiguous_image_ask("你画个图啊，不要实拍"))
        self.assertFalse(is_bare_draw_ask("再画一张"))
        self.assertTrue(is_ambiguous_image_ask("再画一张"))
        self.assertFalse(needs_chat_reply("你画个图啊，不要实拍"))
        self.assertEqual(
            resolve_image_request("你画个图啊，不要实拍", has_source_image=False),
            (None, False),
        )
        topic = topic_from_recent_messages(
            [
                ("user", "鸡爪到底几个脚趾啊"),
                ("assistant", "两只脚，四趾，三前一后"),
                ("user", "你给我个图看看"),
                ("assistant", "实拍没有，我这边只能发图库里的表情包"),
            ],
            current="你画个图啊，不要实拍",
        )
        self.assertIsNotNone(topic)
        self.assertIn("鸡爪", topic or "")
        prompt, edited = resolve_image_request(
            "你画个图啊，不要实拍",
            has_source_image=False,
            context_topic=topic,
        )
        self.assertEqual(prompt, topic)
        self.assertFalse(edited)
        polished = polish_imagine_prompt(prompt or "", "你画个图啊，不要实拍")
        self.assertIn("鸡爪", polished)
        self.assertIn("实拍", polished)
        self.assertIn("文字", polished)
        self.assertTrue("奇幻" in polished or "幻想" in polished)
        self.assertNotIn("图啊，不要实拍", polished)
        self.assertEqual(
            parse_confirm_reply("你画个图啊，不要实拍", last_prompt="鸡爪"),
            ("generate", "鸡爪"),
        )


    def test_followup_draw_uses_chicken_feet_topic_instead_of_request_words(self) -> None:
        messages = [
            ("user", "我问你，鸡爪长什么样"),
            ("assistant", "三根趾往前弯，皮皱，熟了发黄发亮，生的就灰扑扑的"),
        ]
        for request in ("那你画个图给我看看", "你画个图给我看看", "那你就画个图给我看看", "画一张给我看看"):
            with self.subTest(request=request):
                self.assertIsNone(extract_image_prompt(request))
                self.assertTrue(is_bare_draw_ask(request))
                topic = topic_from_recent_messages(messages, current=request)
                prompt, edited = resolve_image_request(request, has_source_image=False, context_topic=topic)
                self.assertIn("鸡爪", prompt or "")
                self.assertFalse(edited)
        self.assertEqual(extract_image_prompt("那你画只猫给我看看"), "只猫")

    def test_scene_before_draw_not_look_suffix(self) -> None:
        self.assertEqual(extract_image_prompt("鸡爪长什么样，给我画个图看下"), "鸡爪")
        self.assertEqual(extract_image_prompt("给我画个鸡爪看下"), "鸡爪")
        self.assertEqual(extract_image_prompt("画张鸡爪图看下"), "鸡爪图")
        self.assertEqual(extract_image_prompt("画个图，一只猫坐在窗边"), "一只猫坐在窗边")
        self.assertIsNone(extract_image_prompt("给我画个图看下"))
        self.assertTrue(is_bare_draw_ask("给我画个图看下"))
        self.assertFalse(is_ambiguous_image_ask("给我画个图看下"))
        prompt, edited = resolve_image_request(
            "鸡爪长什么样，给我画个图看下",
            has_source_image=False,
        )
        self.assertEqual(prompt, "鸡爪")
        self.assertFalse(edited)
        self.assertTrue(needs_chat_reply("鸡爪长什么样，给我画个图看下"))
        polished = polish_imagine_prompt(prompt or "", "鸡爪长什么样，给我画个图看下")
        self.assertIn("鸡爪", polished)
        self.assertNotIn("图看下", polished)
        self.assertTrue("奇幻" in polished or "幻想" in polished)



if __name__ == "__main__":
    unittest.main()
