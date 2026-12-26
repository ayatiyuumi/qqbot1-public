"""用合成模型配置核对普通聊天、工具候选、续话和切换权限。"""

import base64
import tempfile
import unittest
from collections import OrderedDict
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import nonebot
from PIL import Image
from nonebot.adapters.onebot.v11 import Adapter, GroupMessageEvent, Message
from nonebot.exception import FinishedException


def setUpModule():
    global admin_console, config, handlers
    folder = unittest.enterModuleContext(tempfile.TemporaryDirectory())
    path = Path(folder) / "ai_chat.db"
    unittest.enterModuleContext(patch.dict("os.environ", {"AI_CHAT_DB": str(path)}))
    try:
        nonebot.get_driver()
    except ValueError:
        nonebot.init(_env_file=None)
        nonebot.get_driver().register_adapter(Adapter)
    from src.bot_core import interaction_text, sqlite_store
    unittest.enterModuleContext(patch.object(sqlite_store, "DEFAULT_DB", path))
    unittest.addModuleCleanup(sqlite_store.close_all)
    unittest.enterModuleContext(patch.object(interaction_text, "fill_self_name", return_value="测试"))
    from src import admin_console
    # 导入插件会注册动态命令，本模块不需要读取磁盘上的模型配置。
    exists = Path.exists
    with patch.object(Path, "exists", lambda p: p.name != "models.json" and exists(p)):
        from src.plugins.ai_chat import config, handlers


def model(command):
    return {
        "command": command, "base_url": "https://fixture.invalid/v1",
        "model": f"internal-{command}", "api_key": "fixture-key",
    }


class ModelRoutingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.main, self.backup, self.last, self.manual = map(model, ("grok", "fast", "last", "Demo"))
        self.models = [
            dict(self.main, api_key="  "), self.last, self.manual, self.backup,
            self.main, dict(self.main, model="later-duplicate"),
        ]
        self.enterContext(patch.multiple(
            config, _MODELS=self.models, DEFAULT_MODEL="grok",
            DEFAULT_MODEL_FALLBACKS=("fast", "missing", "fast", "grok", "last"),
        ))
        self.load = self.enterContext(patch.object(config, "load_chat_model", return_value=None))
        self.save = self.enterContext(patch.object(config, "save_chat_model"))
        self.allowed = self.enterContext(patch.object(admin_console, "has_admin_role", return_value=True))
        self.event = GroupMessageEvent(
            time=0, self_id=999, post_type="message", sub_type="normal",
            user_id=101, message_type="group", group_id=200, message_id=1,
            message=Message("再说说"), original_message=Message("再说说"),
            raw_message="再说说", font=0, sender={"user_id": 101},
        )

    async def query(self, args="列表"):
        matcher = SimpleNamespace(finish=AsyncMock(side_effect=FinishedException))
        with self.assertRaises(FinishedException):
            await handlers.handle_chat_model(matcher, Message(args))
        matcher.finish.assert_awaited_once()
        return str(matcher.finish.await_args.args[0])

    async def switch(self, command):
        matcher = SimpleNamespace(finish=AsyncMock(side_effect=FinishedException))
        self.allowed.reset_mock()
        with self.assertRaises(FinishedException):
            await admin_console.dispatch_admin_command("聊天模型", self.event, matcher, f"切换 {command}")
        self.allowed.assert_called_once_with(101, "ai_memory")
        matcher.finish.assert_awaited_once()
        return str(matcher.finish.await_args.args[0])

    def test_default_order_skips_invalid_and_repeated_candidates(self):
        self.assertEqual(handlers._natural_chat_models(None), [self.main, self.backup, self.last])
        self.assertIs(handlers._get_default_model(), self.main)
        self.assertEqual(handlers._fallback_models(self.main), [self.backup, self.last])
        self.assertEqual(handlers._fallback_models(self.manual), [])
        self.assertEqual(handlers._fallback_models(None), [])

    def test_config_loader_rejects_bad_types_without_logging_fields(self):
        missing_key = model("unset")
        missing_key.pop("api_key")
        invalid = [
            None, dict(self.main, command="  "), dict(self.main, model=123),
            dict(self.main, base_url="\t"), dict(self.main, api_key=["fixture-key"]),
        ]
        with (
            patch.object(Path, "exists", return_value=True),
            patch.object(config, "load_json", return_value=[*invalid, self.main, missing_key]),
            patch.object(config.logger, "warning") as warning,
        ):
            self.assertEqual(config.load_models(), [self.main, missing_key])
        self.assertEqual(warning.call_count, len(invalid))
        self.assertNotIn("fixture-key", str(warning.call_args_list))

    async def test_empty_and_structured_vision_output(self):
        from src.plugins.ai_chat import llm, vision

        async def run(content):
            response = SimpleNamespace(status_code=200, json=lambda: {"choices": [{"message": {"content": content}}]})
            client = SimpleNamespace(post=AsyncMock(return_value=response))
            with patch.object(llm, "borrow_http_client", return_value=(client, False)):
                return await vision._call_vision_once(self.main, b"test", "image/png")

        for value in ("  ", None, [{"type": "reasoning", "text": "private"}]):
            with self.subTest(value=value), self.assertRaises(ValueError):
                await run(value)
        blocks = [{"type": "reasoning", "text": "private"}, {"type": "text", "text": "蓝天"}]
        self.assertEqual(await run(blocks), "蓝天")

    async def test_bad_reference_never_reaches_visual_models(self):
        from src.plugins.ai_chat import vision

        bot = SimpleNamespace()
        seg = {"type": "image", "data": {"file": "expired-link"}}
        with patch.object(vision, "_get_image_bytes", return_value=b"<html>expired</html>"), \
                patch.object(vision, "_call_vision", return_value="unexpected") as call, \
                patch.object(vision, "_vision_cache", OrderedDict()):
            self.assertIsNone(await vision.prepare_image(bot, seg))
            self.assertIsNone(await vision.prepare_image_for_imagine(bot, seg))
            self.assertEqual(await vision.describe_image(bot, seg), "识别失败")
            self.assertFalse(vision._vision_cache)
            call.assert_not_awaited()

    async def test_valid_photo_rotation_and_transparency(self):
        from src.plugins.ai_chat import vision

        photo = BytesIO()
        exif = Image.Exif()
        exif[274] = 6
        Image.new("RGB", (7, 3)).save(photo, "JPEG", exif=exif)
        icon = BytesIO()
        Image.new("RGBA", (40, 5), (0, 0, 0, 64)).save(icon, "PNG")
        with patch.object(vision, "_get_image_bytes", side_effect=[photo.getvalue(), icon.getvalue()]), \
                patch.object(vision, "_IMAGINE_MAX_EDGE", 20):
            oriented, _ = await vision.prepare_image(None, {})
            resized, mime = await vision.prepare_image_for_imagine(None, {})
        with Image.open(BytesIO(oriented)) as result:
            self.assertEqual(result.size, (3, 7))
        self.assertEqual(mime, "image/png")
        with Image.open(BytesIO(resized)) as result:
            self.assertEqual(result.width, 20)
            self.assertEqual(result.getpixel((0, 0))[-1], 64)

    def test_image_cache_key_handles_malformed_and_reused_filenames(self):
        from src.plugins.ai_chat import vision

        self.assertFalse(vision._image_cache_key({"data": {"file": 12, "url": []}}))
        a = vision._image_cache_key({"data": {"file": "img.jpg", "url": "https://example.invalid/a"}})
        b = vision._image_cache_key({"data": {"file": "img.jpg", "url": "https://example.invalid/b"}})
        self.assertNotEqual(a, b)

    async def test_images_use_the_same_first_ready_entry_for_vision_generation_and_review(self):
        from src.plugins.ai_chat import cc_imagine, llm, vision

        self.models[-1].update(api_key="later-key", base_url="https://later.invalid/v1")
        with patch.multiple(config, VISION_COMMAND="grok", VISION_FALLBACK_COMMANDS=("grok", "fast")):
            self.assertEqual(vision._iter_vision_configs(), [self.main, self.backup])

        fixture = BytesIO()
        Image.new("RGB", (3, 2)).save(fixture, "PNG")
        encoded = base64.b64encode(fixture.getvalue()).decode("ascii")
        response = SimpleNamespace(status_code=200, json=lambda: {"data": [{"b64_json": encoded}]})
        with patch.object(llm, "_post_json", return_value=response) as post:
            data, _ = await llm.imagine_image("画一张测试图")
        self.assertEqual(data, fixture.getvalue())
        self.assertEqual(post.await_args.args[0], "https://fixture.invalid/v1/images/generations")
        self.assertEqual(post.await_args.args[2]["Authorization"], "Bearer fixture-key")

        reply = llm.ModelReply(content='{"matches":true,"observed":"合成图","issues":""}')
        with patch.object(llm, "call_model", return_value=reply) as call:
            await cc_imagine._review_image("测试", "画一张测试图", "fixture", [])
        self.assertIs(call.await_args.args[0], self.main)

    async def test_sticker_wording_uses_remaining_ready_backups(self):
        from src.plugins.ai_chat import contextual_sticker, llm

        self.models.insert(0, dict(self.backup, api_key=" "))
        with patch.object(llm, "call_model", return_value="好的") as call:
            await contextual_sticker._fit_wording(self.main, "好的", {})
        self.assertEqual(call.await_args.kwargs["fallbacks"], [self.backup, self.last])

    def test_promoted_backup_only_retries_remaining_models(self):
        self.models[:] = [self.last, dict(self.main, api_key=""), self.backup]
        self.assertIs(handlers._get_default_model(), self.backup)
        self.assertEqual(handlers._fallback_models(self.backup), [self.last])
        self.assertEqual(handlers._natural_chat_models("unavailable"), [self.backup, self.last])

    def test_web_tools_try_current_configuration_once_then_default_order(self):
        current = dict(self.backup, model="current-model")
        self.assertEqual(handlers._web_tool_models(current), [current, self.main, self.last])
        self.assertEqual(handlers._web_tool_models(self.manual), [self.manual, self.main, self.backup, self.last])

    async def test_explicit_default_name_keeps_followup_and_reply_on_that_model(self):
        # 手动选择恰好等于内置首选时，空备用列表也必须传到两个调用处。
        self.load.return_value = "grok"
        self.assertEqual(handlers._natural_chat_models("grok"), [self.main])
        collected = handlers.message_parser.CollectedChat("再说说")
        matcher = SimpleNamespace(finish=AsyncMock(side_effect=FinishedException))
        with (
            patch.object(handlers, "_loop_guard_allows", return_value=True),
            patch.object(handlers.message_parser, "collect_chat", return_value=collected),
            patch.object(handlers.group_context, "recent_chat_snapshot", return_value="前文"),
            patch.object(handlers.followup, "is_speaking_to_bot", return_value=True) as judge,
            patch.object(handlers, "_chat") as chat,
        ):
            await handlers.handle_followup_chat(object(), self.event, matcher)
        judge.assert_awaited_once_with(user_text="再说说", recent_chat="前文", model=self.main, fallbacks=[])
        chat.assert_awaited_once()
        self.assertIs(chat.await_args.args[3], self.main)
        self.assertEqual(chat.await_args.kwargs["model_fallbacks"], [])

    async def test_unavailable_saved_choice_reports_actual_order_without_rewriting(self):
        self.load.return_value = "retired"
        text = await self.query("当前")
        self.assertIn("普通聊天当前模型：/grok", text)
        self.assertIn("已保存的 /retired 配置不可用", text)
        self.assertIn("备用顺序：/fast → /last", text)
        choices = next(line for line in text.splitlines() if line.startswith("可选模型："))
        self.assertCountEqual(choices.removeprefix("可选模型：").split("、"), ["grok", "fast", "last", "Demo"])
        for private in ("fixture-key", "fixture.invalid", "internal-", "later-duplicate"):
            self.assertNotIn(private, text)
        self.save.assert_not_called()

    async def test_incomplete_or_blank_fields_never_appear_or_allow_selection(self):
        self.models.clear()
        for field in ("api_key", "base_url", "model"):
            missing = model(f"missing-{field}")
            missing.pop(field)
            self.models.extend([missing, dict(model(f"blank-{field}"), **{field: "  "})])
        self.assertEqual(handlers._natural_chat_models(None), [])
        self.assertIsNone(handlers._get_default_model())
        text = await self.query()
        self.assertIn("普通聊天当前模型：无可用模型", text)
        self.assertIn("可选模型：无", text)
        for entry in self.models:
            command = entry["command"]
            with self.subTest(command=command):
                self.assertEqual(handlers._natural_chat_models(command), [])
                self.assertIn("找不到可用的模型", await self.switch(command))
        self.save.assert_not_called()

    async def test_no_model_returns_actionable_public_messages_without_calling_a_model(self):
        self.models.clear()
        matcher = SimpleNamespace(finish=AsyncMock(side_effect=FinishedException))
        with self.assertRaises(FinishedException):
            await handlers._require_default_model(matcher)
        self.assertIn("默认模型 /grok 和备用模型都不可用", matcher.finish.await_args.args[0])
        matcher.finish.reset_mock()
        with (
            patch.object(handlers, "_loop_guard_allows", return_value=True),
            patch.object(config, "CHAT_COALESCE_SECONDS", 0),
            patch.object(handlers.message_parser, "collect_chat", return_value=SimpleNamespace(text="你好", images=[])),
            patch.object(handlers, "_chat") as chat,
            self.assertRaises(FinishedException),
        ):
            await handlers.handle_chat(object(), self.event, matcher)
        chat.assert_not_awaited()
        matcher.finish.assert_awaited_once()
        self.assertIn("/聊天模型", matcher.finish.await_args.args[0])
        self.assertNotIn("models.json", matcher.finish.await_args.args[0])

    async def test_denial_bad_argument_and_write_failure_do_not_report_success(self):
        self.allowed.return_value = False
        self.assertIn("没有这条命令的管理权限", await self.switch("Demo"))
        self.allowed.return_value = True
        self.assertIn("用法", await self.switch(""))
        self.assertIn("找不到可用的模型", await self.switch("unknown"))
        self.save.assert_not_called()
        self.save.side_effect = OSError("synthetic-private-detail")
        text = await self.switch("/Demo")
        self.save.assert_called_once_with("Demo")
        self.assertIn("保存聊天模型失败", text)
        self.assertNotIn("synthetic-private-detail", text)
        self.assertNotIn("已全局切换", text)
