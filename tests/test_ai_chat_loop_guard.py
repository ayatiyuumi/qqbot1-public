# bot 互聊防循环、延迟思考提示、模型网络重试的回归测试；全部离线。
import asyncio
import base64
from io import BytesIO
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from PIL import Image
import nonebot
from nonebot.adapters.onebot.v11 import Adapter

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.ai_chat import config, handlers, llm, loop_guard


class LoopGuardTests(unittest.TestCase):
    def setUp(self):
        loop_guard.reset()
        self.env = patch.dict("os.environ", {"AI_CHAT_BOT_IDS": "222,333"}, clear=False)
        self.env.start()

    def tearDown(self):
        self.env.stop()
        loop_guard.reset()

    def ask(self, uid, now, **kw):
        return loop_guard.should_reply(group_id=1, user_id=uid, self_id=999, now=now, **kw)

    def test_never_reply_to_self(self):
        self.assertFalse(loop_guard.should_reply(group_id=None, user_id=999, self_id=999))
        self.assertFalse(self.ask(999, 0))

    def test_known_bot_limited_then_human_resets(self):
        self.assertTrue(self.ask(222, 0))
        self.assertTrue(self.ask(222, 30))
        self.assertFalse(self.ask(222, 60))
        self.assertFalse(self.ask(222, 90))
        loop_guard.observe_group_message(group_id=1, user_id=100, self_id=999, now=100)
        self.assertTrue(self.ask(222, 120))

    def test_window_expiry_resets(self):
        self.assertTrue(self.ask(333, 0))
        self.assertTrue(self.ask(333, 1))
        self.assertFalse(self.ask(333, 2))
        self.assertTrue(self.ask(333, 700))

    def test_bot_messages_do_not_reset(self):
        self.ask(222, 0); self.ask(222, 1); self.ask(222, 2)
        loop_guard.observe_group_message(group_id=1, user_id=222, self_id=999, now=3)
        self.assertFalse(self.ask(222, 4))

    def test_name_heuristic(self):
        self.assertTrue(loop_guard.looks_like_bot(5, card="红莉栖Bot"))
        self.assertFalse(loop_guard.looks_like_bot(5, card="小明"))

    def test_rapid_mentions_do_not_mark_human_as_bot(self):
        for t in (0, 5, 10):
            self.assertTrue(self.ask(444, t))
        self.assertFalse(loop_guard.looks_like_bot(444, group_id=1, card="小明"))
        loop_guard.note_user_reply(1, 444, now=11)
        loop_guard.note_user_reply(1, 444, now=12)
        self.assertFalse(self.ask(444, 13))
        self.assertTrue(self.ask(100, 14))
        self.assertTrue(self.ask(444, 40))

    def test_humans_unlimited_and_switch_off(self):
        for t in range(0, 600, 60):
            self.assertTrue(self.ask(100, t))
        with patch.dict("os.environ", {"AI_CHAT_BOT_LOOP_GUARD": "0"}):
            for t in range(5):
                self.assertTrue(self.ask(222, t))


class _Rec:
    def __init__(self):
        self.calls = []

    async def send(self, message, **kw):
        self.calls.append(message)

    async def finish(self, *a, **kw):
        return None


class ThinkingHintTests(unittest.IsolatedAsyncioTestCase):
    async def test_hint_sent_only_when_slow(self):
        m = _Rec()
        with patch.object(config, "thinking_hint_delay", return_value=0.05):
            task = handlers._start_thinking_hint(object(), object(), m)
            await asyncio.sleep(0.15)
        self.assertEqual(m.calls, [config.THINKING_MESSAGE])

        m2 = _Rec()
        with patch.object(config, "thinking_hint_delay", return_value=0.2):
            task = handlers._start_thinking_hint(object(), object(), m2)
            handlers._stop_thinking_hint(task)
            await asyncio.sleep(0.3)
        self.assertEqual(m2.calls, [])

    async def test_zero_disables(self):
        with patch.object(config, "thinking_hint_delay", return_value=0):
            self.assertIsNone(handlers._start_thinking_hint(object(), object(), _Rec()))

    async def test_enabled_false_skips(self):
        with patch.object(config, "thinking_hint_delay", return_value=0.05):
            self.assertIsNone(
                handlers._start_thinking_hint(object(), object(), _Rec(), enabled=False)
            )


class RetryTests(unittest.IsolatedAsyncioTestCase):
    MODEL = {"label": "DeepSeek", "api_key": "k", "base_url": "https://x.test", "model": "m"}

    def _client(self, handler):
        original = httpx.AsyncClient
        return patch.object(llm.httpx, "AsyncClient", side_effect=lambda **kw:
                            original(transport=httpx.MockTransport(handler), **kw))

    async def test_retries_then_succeeds(self):
        n = {"c": 0}

        def handler(req):
            n["c"] += 1
            if n["c"] < 3:
                raise httpx.ConnectError("All connection attempts failed")
            return httpx.Response(200, json={"choices": [{"message": {"content": "好"}}]})

        with self._client(handler), patch.object(config, "LLM_RETRY_BACKOFF", 0):
            reply = await llm.call_model(self.MODEL, [])
        self.assertEqual(reply.content, "好")
        self.assertEqual(n["c"], 3)

    async def test_gives_natural_message_after_retries(self):
        def handler(req):
            raise httpx.ConnectTimeout("timeout")

        with self._client(handler), patch.object(config, "LLM_RETRY_BACKOFF", 0):
            reply = await llm.call_model(self.MODEL, [])
        self.assertEqual(reply.content, config.LLM_NETWORK_FAIL_REPLY)
        self.assertNotIn("timeout", reply.content)

    async def test_non_200_hidden(self):
        with self._client(lambda req: httpx.Response(500, text="secret-body")):
            reply = await llm.call_model(self.MODEL, [])
        self.assertNotIn("secret-body", reply.content)

    async def test_read_timeout_is_not_retried(self):
        n = {"c": 0}

        def handler(req):
            n["c"] += 1
            raise httpx.ReadTimeout("read")

        with self._client(handler), patch.object(config, "LLM_RETRY_BACKOFF", 0):
            reply = await llm.call_model(self.MODEL, [])
        self.assertEqual(reply.content, config.LLM_NETWORK_FAIL_REPLY)
        self.assertEqual(n["c"], 1)


class ImagineTests(unittest.IsolatedAsyncioTestCase):
    def _client(self, handler):
        original = httpx.AsyncClient
        return patch.object(
            llm.httpx,
            "AsyncClient",
            side_effect=lambda **kw: original(transport=httpx.MockTransport(handler), **kw),
        )

    def test_wrong_mime_and_damaged_image_response(self):
        sample = BytesIO()
        Image.new("RGBA", (5, 4)).save(sample, "PNG")
        raw = sample.getvalue()
        valid = base64.b64encode(raw).decode("ascii")

        def decode(value):
            response = httpx.Response(200, json={"data": [{"b64_json": value, "mime_type": "image/jpeg"}]})
            return llm._decode_imagine(response, 0)

        self.assertEqual(decode(valid), (raw, "image/png"))
        self.assertEqual(decode("data:image/png;base64," + valid), (raw, "image/png"))
        for value in ("YWJj", [42], valid + "!", base64.b64encode(raw[:35]).decode("ascii")):
            with self.subTest(value=str(value)[:16]), self.assertRaises(llm.ImagineError):
                decode(value)

    async def test_decodes_b64_image(self):
        sample = BytesIO()
        Image.new("RGB", (4, 3)).save(sample, "JPEG")
        raw = sample.getvalue()
        b64 = base64.b64encode(raw).decode("ascii")

        def handler(req):
            self.assertTrue(str(req.url).endswith("/v1/images/generations"))
            body = req.read()
            self.assertIn("一只猫".encode("utf-8"), body)
            return httpx.Response(
                200,
                json={
                    "data": [{"b64_json": b64, "mime_type": "image/jpeg"}],
                    "usage": {"cost_in_usd_ticks": 1},
                },
            )

        models = [{"command": "grok", "api_key": "k", "base_url": "http://127.0.0.1:18787/v1"}]
        with patch.object(config, "_MODELS", models), self._client(handler):
            data, mime = await llm.imagine_image("一只猫")
        self.assertEqual(data, raw)
        self.assertEqual(mime, "image/jpeg")

    async def test_empty_prompt_errors(self):
        with self.assertRaises(llm.ImagineError):
            await llm.imagine_image("   ")

    async def test_upstream_error_is_plain(self):
        def handler(req):
            return httpx.Response(502, json={"error": {"message": "secret-upstream"}})

        models = [{"command": "grok", "api_key": "k", "base_url": "http://127.0.0.1:18787/v1"}]
        with patch.object(config, "_MODELS", models), self._client(handler):
            with self.assertRaises(llm.ImagineError) as ctx:
                await llm.imagine_image("一只猫")
        self.assertNotIn("secret-upstream", str(ctx.exception))



if __name__ == "__main__":
    unittest.main()
