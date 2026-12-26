"""聊天记录识别只保留「昵称：话」，不请求视觉模型。"""
import unittest
from unittest.mock import patch

import nonebot

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init(_env_file=None, driver="~fastapi+~httpx", command_start={"/"}, superusers=set())

from src.plugins.image_store import config, ocr


class ChatOcrFormatTests(unittest.IsolatedAsyncioTestCase):
    def test_vision_fields_separate_plain_text_from_broken_object(self):
        self.assertIsNone(ocr.vision_fields("普通标题"))
        self.assertEqual(ocr.vision_fields("来自截图 {bad}"), {})
        text = '开头 {忽略} ```json\n{"title": "猫"}\n```'
        self.assertEqual(ocr.vision_fields(text), {"title": "猫"})
        with patch.object(ocr.json, "loads", side_effect=RecursionError):
            self.assertEqual(ocr.vision_fields('{"title": "猫"}'), {})

    async def test_vision_retries_with_next_model_after_an_error(self):
        from unittest.mock import AsyncMock
        import httpx

        models = [
            {"base_url": "https://vision.invalid", "model": name, "api_key": "fixture"}
            for name in ("grok", "wbflash", "deepseek")
        ]
        client = AsyncMock()
        client.__aenter__.return_value = client
        client.post.side_effect = [
            httpx.Response(502),
            httpx.Response(200, json={"choices": [{"message": {"content": "小明：你好"}}]}),
        ]
        with patch.object(config, "iter_ocr_configs", return_value=iter(models)), \
             patch.object(ocr.httpx, "AsyncClient", return_value=client):
            self.assertEqual(await ocr._ocr_via_model(b"png", "image/png"), "小明：你好")
        self.assertEqual([call.kwargs["json"]["model"] for call in client.post.await_args_list], ["grok", "wbflash"])

    def test_ocr_selects_grok_and_keeps_credentials_on_their_configured_endpoint(self):
        grok = {"command": "grok", "base_url": "http://127.0.0.1:18787/v1/", "model": "test-grok", "api_key": "grok-test"}
        old = {"command": "deepseek", "base_url": "https://api.deepseek.com", "model": "test-other", "api_key": "other-test"}
        cases = [
            ({}, {"base_url": grok["base_url"].rstrip("/"), "model": "test-grok", "api_key": "grok-test"}),
            ({"OCR_BASE_URL": old["base_url"]}, {"base_url": old["base_url"], "model": "test-other", "api_key": "other-test"}),
            ({"OCR_BASE_URL": "https://custom.invalid/v1", "OCR_MODEL": "custom"},
             {"base_url": "https://custom.invalid/v1", "model": "custom", "api_key": ""}),
        ]
        for overrides, expected in cases:
            with self.subTest(overrides=overrides), \
                 patch.object(config, "load_models", return_value=[old, grok]), \
                 patch.object(config, "_ocr_config_cache", None), \
                 patch.object(config, "_cfg", side_effect=lambda name: overrides.get(name, "")):
                self.assertEqual(config._get_ocr_config(), expected)

    def test_prompt_asks_for_speaker_lines(self):
        self.assertIn("昵称：这句话", config.OCR_PROMPT)
        self.assertIn("LV88", config.OCR_PROMPT)

    def test_keeps_only_speaker_lines(self):
        raw = "\n".join([
            "群聊的聊天记录",
            "02:58",
            "LV88",
            "小明：我草了",
            "这两个小时的跑图",
            "小红：现在好了",
            "小明：[图片]",
            "系统：小红撤回了一条消息",
            "NO.01137",
        ])
        self.assertEqual(
            ocr.format_chat_ocr(raw),
            "小明：我草了这两个小时的跑图\n小红：现在好了",
        )

    def test_halfwidth_colon_and_nickname_on_its_own_line(self):
        raw = "```\n纸鸢:\n不想听\n```"
        self.assertEqual(ocr.format_chat_ocr(raw), "纸鸢：不想听")

    def test_clock_and_url_are_not_speakers(self):
        raw = "02:58\nhttps://example.com/a\n小明：看这个 https://example.com/a"
        self.assertEqual(ocr.format_chat_ocr(raw), "小明：看这个 https://example.com/a")
        self.assertEqual(ocr.format_chat_ocr("小明：下午见"), "小明：下午见")

    def test_blank_model_output_stays_blank(self):
        self.assertEqual(ocr.format_chat_ocr("   \n"), "")

    async def test_model_response_is_formatted_without_a_network_call(self):
        class Response:
            status_code = 200

            def json(self):
                return {"choices": [{"message": {"content": "群聊的聊天记录\n小明：你好"}}]}

        seen = {}

        class Client:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

            async def post(self, *_args, **kwargs):
                seen["payload"] = kwargs.get("json") or {}
                return Response()

        with patch.object(ocr.config, "_get_ocr_config", return_value={
            "base_url": "https://api.deepseek.com",
            "api_key": "test",
            "model": "test",
        }), patch.object(ocr.httpx, "AsyncClient", return_value=Client()):
            text = await ocr._ocr_via_model(b"png", "image/png")
        self.assertEqual(text, "小明：你好")
        self.assertEqual(seen["payload"].get("thinking"), {"type": "disabled"})
