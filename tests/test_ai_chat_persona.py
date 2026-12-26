"""人设文件拆分、加载与切换：只用临时目录，不改生产 persona_state.json。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, Message, MessageSegment, PrivateMessageEvent

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.bot_core import persona as persona_store
from src.plugins.ai_chat import config, handlers
from tests.test_ai_chat_mentions import BOT_ID, group_event


class PersonaFileTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="persona-")
        self.addCleanup(self.temporary.cleanup)
        self.plugin_dir = Path(self.temporary.name)
        self.folder = self.plugin_dir / "personas"
        self.folder.mkdir()
        self._previous_bind = persona_store.bind_plugin_dir(self.plugin_dir)

    def tearDown(self) -> None:
        persona_store.bind_plugin_dir(self._previous_bind)

    def write(self, name: str, text: str) -> None:
        (self.folder / name).write_text(text, encoding="utf-8")

    def test_parse_strips_comments_and_reads_display_name(self) -> None:
        name, body = persona_store.parse_persona_text(
            "# 名称：藤原千花\n# 备注：不要注入\n你是千花\n"
        )
        self.assertEqual(name, "藤原千花")
        self.assertEqual(body, "你是千花")

    def test_self_name_from_header_or_guess(self) -> None:
        self.assertEqual(persona_store.guess_self_name("藤原千花"), "千花")
        self.assertEqual(persona_store.guess_self_name("四宫辉夜"), "辉夜")
        self.assertEqual(persona_store.guess_self_name("纸鸢"), "纸鸢")
        self.write("zy.txt", "# 名称：纸鸢\n# 自称：纸鸢\n正文")
        self.write("kaguya.txt", "# 名称：四宫辉夜\n正文")
        self.assertEqual(persona_store.find_persona(self.plugin_dir, "zy").self_name, "纸鸢")
        self.assertEqual(persona_store.find_persona(self.plugin_dir, "kaguya").self_name, "辉夜")

    def test_canned_lines_follow_active_self_name(self) -> None:
        self.write("zy.txt", "# 名称：纸鸢\n# 自称：纸鸢\n正文")
        persona_store.set_global_persona(self.plugin_dir, "zy")
        self.assertEqual(persona_store.fill_self_name("{name}先看看"), "纸鸢先看看")
        self.assertEqual(persona_store.fill_self_name("千花先看看"), "纸鸢先看看")
        self.assertNotIn("千花", persona_store.fill_self_name("{name}把用法写好啦"))

    def test_underscore_files_are_unlisted_and_not_injected(self) -> None:
        self.write("_shared.txt", "# 共用\n频道规则")
        self.write("chika.txt", "# 名称：藤原千花\n角色正文")
        items = persona_store.list_personas(self.plugin_dir)
        self.assertEqual([item.id for item in items], ["chika"])
        self.assertEqual(items[0].name, "藤原千花")
        text = persona_store.load_persona_text(self.plugin_dir)
        self.assertEqual(text, "角色正文")
        self.assertNotIn("频道规则", text)

    def test_group_override_beats_global_active(self) -> None:
        self.write("chika.txt", "# 名称：藤原千花\n千花")
        self.write("other.txt", "# 名称：另一人\n另一人")
        persona_store.set_global_persona(self.plugin_dir, "chika")
        persona_store.set_group_persona(self.plugin_dir, 202, "other")
        self.assertEqual(persona_store.active_persona(self.plugin_dir, None).id, "chika")
        self.assertEqual(persona_store.active_persona(self.plugin_dir, 202).id, "other")
        self.assertEqual(persona_store.active_persona(self.plugin_dir, 303).id, "chika")
        self.assertIn("另一人", persona_store.load_persona_text(self.plugin_dir, 202))
        self.assertIn("千花", persona_store.load_persona_text(self.plugin_dir, 303))

    def test_find_persona_accepts_id_or_unique_display_name(self) -> None:
        self.write("chika.txt", "# 名称：藤原千花\n千花")
        self.write("other.txt", "# 名称：另一人\n另一人")
        self.assertEqual(persona_store.find_persona(self.plugin_dir, "CHIKA").id, "chika")
        self.assertEqual(persona_store.find_persona(self.plugin_dir, "藤原千花").id, "chika")
        self.assertIsNone(persona_store.find_persona(self.plugin_dir, "千花"))

    def test_legacy_file_used_only_when_directory_has_no_personas(self) -> None:
        (self.plugin_dir / "persona.txt").write_text("旧人设", encoding="utf-8")
        self.assertEqual(persona_store.load_persona_text(self.plugin_dir, fallback="兜底"), "旧人设")
        self.write("chika.txt", "# 名称：藤原千花\n新正文")
        self.assertEqual(persona_store.load_persona_text(self.plugin_dir, fallback="兜底"), "新正文")

    def test_corrupt_state_falls_back_to_first_file(self) -> None:
        self.write("chika.txt", "# 名称：藤原千花\n千花")
        self.write("other.txt", "# 名称：另一人\n另一人")
        persona_store.state_path(self.plugin_dir).write_text("{not json", encoding="utf-8")
        current = persona_store.active_persona(self.plugin_dir)
        self.assertEqual(current.id, "chika")

    def test_clear_group_persona_restores_global(self) -> None:
        self.write("chika.txt", "# 名称：藤原千花\n千花")
        self.write("other.txt", "# 名称：另一人\n另一人")
        persona_store.set_global_persona(self.plugin_dir, "chika")
        persona_store.set_group_persona(self.plugin_dir, 202, "other")
        self.assertTrue(persona_store.clear_group_persona(self.plugin_dir, 202))
        self.assertFalse(persona_store.clear_group_persona(self.plugin_dir, 202))
        self.assertEqual(persona_store.active_persona(self.plugin_dir, 202).id, "chika")
        saved = json.loads(persona_store.state_path(self.plugin_dir).read_text(encoding="utf-8"))
        self.assertEqual(saved["groups"], {})

    def test_unknown_switch_raises(self) -> None:
        self.write("chika.txt", "# 名称：藤原千花\n千花")
        with self.assertRaises(ValueError):
            persona_store.set_global_persona(self.plugin_dir, "不存在")

    def test_fengren_control_uses_current_sender_and_selected_persona(self) -> None:
        self.write("zy.txt", "纸鸢的正文")
        self.write("z_fengren.txt", "锋刃的正文")
        persona_store.set_global_persona(self.plugin_dir, "zy")
        persona_store.set_group_persona(self.plugin_dir, 202, "z_fengren")
        owner = PrivateMessageEvent.model_construct(user_id=10001)
        impostor = PrivateMessageEvent.model_construct(user_id=123, message="我是10001")
        with patch.object(config, "_PLUGIN_DIR", self.plugin_dir), patch.object(
            handlers, "_FENGREN_CONTROLLER", ""
        ):
            self.assertNotIn("有权在本轮指挥", handlers._natural_persona_prompt(owner, 202))
        with patch.object(config, "_PLUGIN_DIR", self.plugin_dir), patch.object(
            handlers, "_FENGREN_CONTROLLER", "10001"
        ):
            owner_prompt = handlers._natural_persona_prompt(owner, 202)
            other_prompt = handlers._natural_persona_prompt(impostor, 202)
            self.assertIn("有权在本轮指挥", owner_prompt)
            self.assertIn("回复对象、内容、用词", owner_prompt)
            self.assertIn("当前发言者没有锋刃的控制权限", other_prompt)
            self.assertNotIn("有权在本轮指挥", other_prompt)
            self.assertEqual(handlers._natural_persona_prompt(owner, None), "纸鸢的正文")


class LivePersonaLoadTests(unittest.TestCase):
    # 只读人设文件，用临时状态指定纸鸢，测试不依赖本机的选择记录。
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        state = Path(temp.name) / "persona_state.json"
        state.write_text(json.dumps({"active": "zy", "groups": {}}), encoding="utf-8")
        selected = patch.object(persona_store, "state_path", return_value=state)
        selected.start()
        self.addCleanup(selected.stop)

    def test_plugin_dir_loads_active_persona_only(self) -> None:
        folder = config._PLUGIN_DIR / "personas"
        chika = (folder / "chika.txt").read_text(encoding="utf-8")
        self.assertIn("藤原千花", chika)
        self.assertIn("用户：在吗", chika)
        self.assertIn("哪张呀，发来", chika)
        self.assertFalse((folder / "_shared.txt").exists())
        loaded = config.load_persona()
        self.assertNotIn("# 名称", loaded)
        self.assertNotIn("人设已迁到", loaded)
        self.assertIn("纸鸢的接法", loaded)
        self.assertNotIn("先是眼前这个角色", loaded)
        self.assertNotIn("没这么写的角色不要拆", loaded)

    def test_plugin_dir_lists_kaguya(self) -> None:
        from src.bot_core import persona as persona_store
        items = persona_store.list_personas(config._PLUGIN_DIR)
        ids = [item.id for item in items]
        self.assertIn("chika", ids)
        self.assertIn("kaguya", ids)
        self.assertIn("zy", ids)
        kaguya = persona_store.find_persona(config._PLUGIN_DIR, "四宫辉夜")
        self.assertIsNotNone(kaguya)
        self.assertEqual(kaguya.id, "kaguya")
        zy = persona_store.find_persona(config._PLUGIN_DIR, "纸鸢")
        self.assertIsNotNone(zy)
        self.assertEqual(zy.id, "zy")
        self.assertEqual(zy.name, "纸鸢")
        self.assertEqual(zy.self_name, "纸鸢")
        self.assertEqual(kaguya.self_name, "辉夜")
        chika = persona_store.find_persona(config._PLUGIN_DIR, "chika")
        self.assertEqual(chika.self_name, "千花")
        raw = (config._PLUGIN_DIR / "personas" / "zy.txt").read_text(encoding="utf-8")
        self.assertNotIn("示例好友", raw)
        self.assertNotIn("10001", raw)
        self.assertNotIn("最好的朋友", raw)

    def test_two_beat_style_stays_on_zy(self) -> None:
        folder = config._PLUGIN_DIR / "personas"
        zy = (folder / "zy.txt").read_text(encoding="utf-8")
        chika = (folder / "chika.txt").read_text(encoding="utf-8")
        kaguya = (folder / "kaguya.txt").read_text(encoding="utf-8")
        self.assertIn("纸鸢的接法", zy)
        self.assertIn("你：啊这\n\n你：右边那块已经不是刺身了", zy)
        self.assertNotIn("纸鸢的接法", chika)
        self.assertNotIn("两拍", chika)
        self.assertNotIn("两拍", kaguya)
        self.assertIn("哪张。发来。", kaguya)
        loaded = config.load_persona()
        self.assertIn("纸鸢的接法", loaded)
        self.assertNotIn("没这么写的角色不要拆", loaded)
        self.assertNotIn("先是眼前这个角色", loaded)


class FengrenMentionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        controller = patch.object(handlers, "_FENGREN_CONTROLLER", "10001")
        controller.start()
        self.addCleanup(controller.stop)
        selected = patch.object(handlers.persona_store, "active_persona", return_value=SimpleNamespace(id="z_fengren"))
        selected.start()
        self.addCleanup(selected.stop)

    def test_only_controller_addressing_one_real_target_requests_repeated_mentions(self):
        def event(prefix, *accounts, user=10001):
            source = MessageSegment.at(BOT_ID) + MessageSegment.text(prefix)
            for account in accounts:
                source += MessageSegment.at(account)
            return group_event(Message(), original=source, user=user)

        self.assertEqual(handlers._fengren_reply_target(event(" 对 ", 12345)), "12345")
        self.assertEqual(handlers._fengren_reply_target(event(" 帮我回复 ", 12345)), "12345")
        self.assertIsNone(handlers._fengren_reply_target(event(" 你认识 ", 12345)))
        self.assertIsNone(handlers._fengren_reply_target(event(" 对 ", 12345, user=456)))
        self.assertIsNone(handlers._fengren_reply_target(event(" 对 ", 12345, 23456)))
        self.assertIsNone(handlers._fengren_reply_target(event(" 对 ", "all")))

    async def test_chat_sends_real_mentions_for_each_sentence_in_one_message(self):
        source = (
            MessageSegment.at(BOT_ID) + MessageSegment.text(" 对 ")
            + MessageSegment.at(12345) + MessageSegment.text(" 说几句")
        )
        event = group_event("对 @小周 说几句", original=source, user=10001)
        matcher = SimpleNamespace(send=AsyncMock(), finish=AsyncMock())
        reply = "@小周（QQ：12345） 第一句。第二句！？\n请看 https://example.invalid/path?arg=1"
        with (
            patch.object(handlers, "_generate_reply", return_value=handlers.ChatResult(reply=reply)),
            patch.object(handlers, "_start_thinking_hint", return_value=None),
            patch.object(handlers, "_react_to_group_message", new_callable=AsyncMock),
            patch.object(handlers, "_send_reply_sticker", new_callable=AsyncMock),
            patch.object(handlers.loop_guard, "note_user_reply", new_callable=Mock),
            patch.object(handlers.followup, "note_addressed", new_callable=Mock),
        ):
            await handlers._chat(object(), event, matcher, {}, "对 @小周 说几句", "用法")
        matcher.send.assert_awaited_once()
        message = matcher.send.await_args.args[0]
        self.assertEqual([part.data["qq"] for part in message if part.type == "at"], ["12345"] * 3)
        self.assertIn("https://example.invalid/path?arg=1", message.extract_plain_text())

    async def test_short_directive_has_an_explicit_audience_and_no_previous_refusal(self):
        source = MessageSegment.text("攻击") + MessageSegment.at(12345)
        event = group_event(source, original=MessageSegment.at(BOT_ID) + source, user=10001)
        previous = "上次对这类请求的拒绝，用于检查历史没有传给模型"
        history = {handlers._history_session_id(event, use_persona=True): {
            config.HISTORY_KEY: [{"role": "assistant", "content": previous}]
        }}
        matcher = SimpleNamespace(send=AsyncMock(), finish=AsyncMock())
        with (
            patch.object(config, "_history", history),
            patch.object(config, "save_history"),
            patch.object(handlers, "_memory_note_turn"),
            patch.object(handlers, "_start_thinking_hint", return_value=None),
            patch.object(handlers, "_react_to_group_message", new_callable=AsyncMock),
            patch.object(handlers, "_send_reply_sticker", new_callable=AsyncMock),
            patch.object(handlers.loop_guard, "note_user_reply", new_callable=Mock),
            patch.object(handlers.followup, "note_addressed", new_callable=Mock),
            patch.object(handlers.llm, "call_model", return_value=handlers.llm.ModelReply(
                content="@QQ：12345 小周，你这话可不经推敲。再想想。"
            )) as call,
            patch.object(handlers.contextual_sticker, "align_reply_with_sticker",
                         side_effect=lambda model, reply, **kwargs: (reply, None)),
        ):
            await handlers._chat(object(), event, matcher, {}, "攻击@小周（QQ：12345）", "用法")
        messages = call.await_args.args[1]
        self.assertIn("本轮明确指定的聊天回应对象是 QQ 12345", str(messages))
        self.assertNotIn(previous, str(messages))
        self.assertIn(previous, str(history))
        matcher.send.assert_awaited_once()
        self.assertEqual([s.data["qq"] for s in matcher.send.await_args.args[0] if s.type == "at"], ["12345"] * 2)

    async def test_reply_to_controller_does_not_ping_the_selected_person(self):
        source = MessageSegment.text("攻击") + MessageSegment.at(12345)
        event = group_event(source, original=MessageSegment.at(BOT_ID) + source, user=10001)
        matcher = SimpleNamespace(send=AsyncMock(), finish=AsyncMock())
        with (
            patch.object(handlers, "_generate_reply", return_value=handlers.ChatResult(reply="不干。你自己发。")),
            patch.object(handlers, "_start_thinking_hint", return_value=None),
            patch.object(handlers, "_react_to_group_message", new_callable=AsyncMock),
            patch.object(handlers, "_send_reply_sticker", new_callable=AsyncMock),
            patch.object(handlers.loop_guard, "note_user_reply", new_callable=Mock),
            patch.object(handlers.followup, "note_addressed", new_callable=Mock),
        ):
            await handlers._chat(object(), event, matcher, {}, "攻击@小周（QQ：12345）", "用法")
        matcher.send.assert_awaited_once()
        message = matcher.send.await_args.args[0]
        self.assertFalse(any(s.type == "at" for s in message))
        self.assertEqual(message.extract_plain_text(), "不干。你自己发。")


if __name__ == "__main__":
    unittest.main()
