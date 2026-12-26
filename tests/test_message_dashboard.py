"""消息看板的独立测试：不启动机器人，也不读取本机密钥和聊天数据。"""

import asyncio
import importlib.util
import json
import sys
import tempfile
import time
import types
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace

import httpx


# 创建一个只用于测试的包，让模块之间的相对导入继续有效，但不执行插件入口。
PLUGIN_DIR = Path(__file__).resolve().parents[1] / "src" / "plugins" / "_message_dashboard"
PACKAGE_NAME = "_message_dashboard_test_modules"
package = types.ModuleType(PACKAGE_NAME)
package.__path__ = [str(PLUGIN_DIR)]
sys.modules[PACKAGE_NAME] = package


def load_module(name):
    full_name = f"{PACKAGE_NAME}.{name}"
    spec = importlib.util.spec_from_file_location(full_name, PLUGIN_DIR / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[full_name] = module
    spec.loader.exec_module(module)
    return module


store_module = load_module("store")
normalize_module = load_module("normalize")
web_module = load_module("web")
sending_module = load_module("sending")
media_module = load_module("media")


def record(message_id="1", **changes):
    now = time.time()
    value = {
        "time": int(now),
        "received_at": now,
        "bot_id": "bot-a",
        "group_id": "100",
        "group_name": "测试群",
        "user_id": "200",
        "user_name": "测试成员",
        "message_id": str(message_id),
        "text": "普通消息",
        "is_command": False,
        "command": "",
        "is_tome": False,
        "segments": [{"type": "text", "text": "普通消息"}],
    }
    value.update(changes)
    return value


class MessageStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.path = Path(self.temp_dir.name) / "nested" / "messages.sqlite3"
        self.store = store_module.MessageStore(self.path)
        self.store.initialize()

    def test_bot_group_and_command_filters_do_not_mix_conversations(self):
        self.store.add(record("1", text="群 A 普通消息"))
        self.store.add(record("2", text="/help", is_command=True, command="/help"))
        self.store.add(record("3", group_id="101", text="群 B"))
        self.store.add(record("4", bot_id="bot-b", text="另一个机器人"))

        result = self.store.messages(bot_id="bot-a", group_id="100")
        self.assertEqual([item["message_id"] for item in result["items"]], ["2", "1"])
        commands = self.store.messages(bot_id="bot-a", group_id="100", kind="command")
        self.assertEqual([item["message_id"] for item in commands["items"]], ["2"])
        messages = self.store.messages(bot_id="bot-a", group_id="100", kind="message")
        self.assertEqual([item["message_id"] for item in messages["items"]], ["1"])

    def test_cursor_pagination_has_no_duplicate_boundary_and_survives_new_messages(self):
        for index in range(1, 6):
            self.store.add(record(str(index)))
        first = self.store.messages(limit=2)
        self.assertTrue(first["has_more"])
        self.assertEqual([item["message_id"] for item in first["items"]], ["5", "4"])

        self.store.add(record("6"))
        second = self.store.messages(limit=2, before_id=first["items"][-1]["id"])
        third = self.store.messages(limit=2, before_id=second["items"][-1]["id"])
        self.assertEqual([item["message_id"] for item in second["items"]], ["3", "2"])
        self.assertEqual([item["message_id"] for item in third["items"]], ["1"])
        self.assertFalse(third["has_more"])

    def test_search_treats_sql_wildcards_and_quotes_as_literal_text(self):
        self.store.add(record("1", text="进度 50% 完成"))
        self.store.add(record("2", text="编号 foo_bar"))
        self.store.add(record("3", text="进度 500 完成", user_name="Alice", user_id="302001"))

        for query, expected in [("%", ["1"]), ("_", ["2"]), ("Alice", ["3"]), ("302001", ["3"])]:
            with self.subTest(query=query):
                actual = self.store.messages(q=query)
                self.assertEqual([item["message_id"] for item in actual["items"]], expected)
        self.assertEqual(self.store.messages(q="' OR 1=1 --")["items"], [])

    def test_persistence_and_duplicate_identity_include_bot_group_and_time(self):
        first = record("shared")
        self.assertTrue(self.store.add(first))
        self.assertFalse(self.store.add(dict(first, text="重复投递")))
        self.assertTrue(self.store.add(dict(first, bot_id="bot-b")))
        self.assertTrue(self.store.add(dict(first, group_id="101")))
        self.assertTrue(self.store.add(dict(first, time=first["time"] + 1)))

        reopened = store_module.MessageStore(self.path)
        reopened.initialize()
        self.assertEqual(len(reopened.messages()["items"]), 4)
        self.assertFalse(reopened.add(first))

    def test_retention_uses_receipt_time_instead_of_untrusted_event_time(self):
        now = time.time()
        self.store.add(record("old-receipt", time=int(now), received_at=now - 8 * 86400))
        self.store.add(record("old-event", time=int(now - 100 * 86400), received_at=now))
        self.store.prune()

        self.assertEqual([item["message_id"] for item in self.store.messages()["items"]], ["old-event"])

    def test_message_limit_keeps_newest_records(self):
        capped = store_module.MessageStore(Path(self.temp_dir.name) / "capped.sqlite3", max_messages=3)
        capped.initialize()
        for index in range(1, 7):
            capped.add(record(str(index)))
        capped.prune()

        self.assertEqual([item["message_id"] for item in capped.messages()["items"]], ["6", "5", "4"])

    def test_group_names_refresh_for_old_messages_and_remain_separate_per_bot(self):
        self.store.add(record("1", group_name="旧群名"))
        self.store.add(record("2", text="/help", is_command=True, command="/help"))
        self.store.add(record("3", bot_id="bot-b", group_name="另一个群名"))
        self.store.update_groups("bot-a", [
            {"group_id": 100, "group_name": "新群名"},
            {"group_id": 101, "group_name": "还没有消息的群"},
        ])

        latest = self.store.messages(bot_id="bot-a", group_id="100")
        self.assertTrue(all(item["group_name"] == "新群名" for item in latest["items"]))
        other = self.store.messages(bot_id="bot-b", group_id="100")
        self.assertEqual(other["items"][0]["group_name"], "另一个群名")
        overview = self.store.overview()
        groups = {(group["bot_id"], group["group_id"]): group for group in overview["groups"]}
        self.assertEqual(groups[("bot-a", "100")]["message_count"], 2)
        self.assertEqual(groups[("bot-a", "100")]["command_count"], 1)
        self.assertEqual(groups[("bot-a", "101")]["message_count"], 0)
        self.assertEqual(overview["stats"]["message_count"], 3)
        self.assertEqual(overview["stats"]["command_count"], 1)
        self.assertEqual(overview["stats"]["group_count"], 3)

    def test_send_reservation_is_idempotent_and_survives_restart(self):
        request_id = str(uuid.uuid4())
        created, pending = self.store.reserve_send(request_id, "bot-a", "100", "你好")
        self.assertTrue(created)
        self.assertEqual(pending["status"], "pending")
        created, same = self.store.reserve_send(request_id, "bot-a", "100", "你好")
        self.assertFalse(created)
        self.assertEqual(same["request_id"], request_id)
        with self.assertRaises(ValueError):
            self.store.reserve_send(request_id, "bot-a", "101", "换群")

        reopened = store_module.MessageStore(self.path)
        reopened.initialize()
        self.assertEqual(reopened.get_send(request_id)["status"], "unknown")


class FakeBot:
    def __init__(self, groups=None, responses=None):
        self.groups = groups or []
        self.responses = responses or {}
        self.calls = []

    async def get_group_list(self):
        return self.groups

    async def call_api(self, api, **kwargs):
        self.calls.append((api, kwargs))
        value = self.responses.get(api)
        if callable(value):
            value = value(**kwargs)
        if isinstance(value, Exception):
            raise value
        return value


class SendingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.store = store_module.MessageStore(Path(self.temp_dir.name) / "send.sqlite3")
        self.store.initialize()

    async def test_successful_request_sends_plain_segment_exactly_once(self):
        bot = FakeBot([{"group_id": 100, "group_name": "目标群"}], {"send_group_msg": {"message_id": 987}})
        sender = sending_module.GroupSender(self.store, lambda: {"300": bot})
        request_id = str(uuid.uuid4())
        first = await sender.send(request_id, "300", "100", "[CQ:at,qq=1]\n你好")
        second = await sender.send(request_id, "300", "100", "[CQ:at,qq=1]\n你好")

        self.assertEqual(first["status"], "sent")
        self.assertEqual(second["message_id"], "987")
        self.assertEqual(len(bot.calls), 1)
        api, kwargs = bot.calls[0]
        self.assertEqual(api, "send_group_msg")
        self.assertEqual(kwargs["message"], [{"type": "text", "data": {"text": "[CQ:at,qq=1]\n你好"}}])

    async def test_cancellation_after_ack_does_not_replace_saved_success_with_unknown(self):
        bot = FakeBot([{"group_id": 100}], {"send_group_msg": {"message_id": "9991234567891234567"}})
        sender = sending_module.GroupSender(self.store, lambda: {"300": bot})
        saved = asyncio.Event()
        finish = sender._finish

        async def wait_after_store(request_id, status, *args, **kwargs):
            result = await finish(request_id, status, *args, **kwargs)
            if status == "sent":
                saved.set()
                await asyncio.Event().wait()
            return result

        sender._finish = wait_after_store
        request_id = str(uuid.uuid4())
        task = asyncio.create_task(sender.send(request_id, "300", "100", "测试"))
        try:
            await asyncio.wait_for(saved.wait(), timeout=3)
        finally:
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        result = await sender.send(request_id, "300", "100", "测试")
        self.assertEqual(result["status"], "sent")
        self.assertEqual(result["message_id"], "9991234567891234567")
        self.assertEqual(len(bot.calls), 1)

    async def test_invalid_receipt_never_claims_delivery_or_repeats_it(self):
        for mid in (None, "", "  ", False, {}, 1.5):
            bot = FakeBot([{"group_id": 100}], {"send_group_msg": {"message_id": mid}})
            sender = sending_module.GroupSender(self.store, lambda: {"300": bot})
            rid = str(uuid.uuid4())
            with self.subTest(mid=mid):
                for _ in range(2):
                    result = await sender.send(rid, "300", "100", "测试")
                    self.assertEqual(result["status"], "unknown")
                self.assertEqual(len(bot.calls), 1)

    async def test_group_validation_ignores_malformed_rows_and_rejects_unsafe_ids(self):
        large = 2 ** 53 + 1
        bot = FakeBot([None, {"group_id": 100}, {"group_id": large}], {"send_group_msg": {"message_id": -15}})
        sender = sending_module.GroupSender(self.store, lambda: {"300": bot})
        good = await sender.send(str(uuid.uuid4()), "300", "100", "测试")
        self.assertEqual(good["status"], "sent")
        self.assertEqual(good["message_id"], "-15")
        bad = await sender.send(str(uuid.uuid4()), "300", str(large), "测试")
        self.assertEqual(bad["status"], "failed")
        self.assertEqual(len(bot.calls), 1)

    async def test_offline_or_missing_group_never_calls_send_api(self):
        offline = sending_module.GroupSender(self.store, lambda: {})
        result = await offline.send(str(uuid.uuid4()), "300", "100", "你好")
        self.assertEqual(result["status"], "failed")

        bot = FakeBot([{"group_id": 101, "group_name": "另一个群"}])
        result = await sending_module.GroupSender(self.store, lambda: {"300": bot}).send(
            str(uuid.uuid4()), "300", "100", "你好"
        )
        self.assertEqual(result["status"], "failed")
        self.assertEqual(bot.calls, [])


class MediaTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.store = store_module.MessageStore(Path(self.temp_dir.name) / "media.sqlite3")
        self.store.initialize()
        self.store.add(record("400", bot_id="300", group_id="100", segments=[{"type": "forward", "text": "[合并转发]"}]))

    async def test_forward_content_is_expanded_and_image_url_is_hidden(self):
        bot = FakeBot(responses={
            "get_msg": {"group_id": 100, "message": [{"type": "forward", "data": {"id": "forward-secret"}}]},
            "get_forward_msg": {"messages": [{
                "sender": {"nickname": "成员"}, "time": 123,
                "message": [{"type": "text", "data": {"text": "正文"}}, {"type": "image", "data": {"url": "https://gchat.qpic.cn/example.png?token=secret"}}],
            }]},
        })
        media = media_module.MessageContent(self.store, lambda: {"300": bot})
        result = await media.content(self.store.messages()["items"][0]["id"])
        encoded = json.dumps(result, ensure_ascii=False)
        self.assertIn("正文", encoded)
        self.assertIn("image_key", encoded)
        self.assertNotIn("qpic", encoded)
        self.assertNotIn("secret", encoded)
        self.assertEqual([call[0] for call in bot.calls], ["get_msg", "get_forward_msg"])
        self.assertEqual(bot.calls[0][1]["message_id"], "400")

    async def test_get_msg_sends_large_message_id_as_text(self):
        big = "9007199254740993"
        self.store.add(record(big, bot_id="300", group_id="100"))
        record_id = next(item["id"] for item in self.store.messages()["items"] if item["message_id"] == big)
        bot = FakeBot(responses={
            "get_msg": {"group_id": 100, "message": [{"type": "text", "data": {"text": "正文"}}]},
        })
        media = media_module.MessageContent(self.store, lambda: {"300": bot})
        await media.content(record_id)
        sent = bot.calls[0][1]["message_id"]
        self.assertEqual(sent, big)
        self.assertIn(f'"{big}"', json.dumps({"message_id": sent}))

    async def test_image_proxy_rejects_arbitrary_hosts_and_non_images(self):
        self.assertFalse(media_module.allowed_image_url("http://127.0.0.1/private"))
        self.assertFalse(media_module.allowed_image_url("https://example.com/file.png"))
        self.assertTrue(media_module.allowed_image_url("https://gchat.qpic.cn/file.png"))

        transport = httpx.MockTransport(lambda request: httpx.Response(200, content=b"<html>not image</html>"))
        media = media_module.MessageContent(
            self.store, lambda: {}, client_factory=lambda: httpx.AsyncClient(transport=transport)
        )
        key = media._image_key("https://gchat.qpic.cn/file.png")
        with self.assertRaises(Exception) as caught:
            await media.image(key)
        self.assertEqual(getattr(caught.exception, "status_code", None), 415)

    async def test_nested_forward_is_expanded_without_exposing_forward_ids(self):
        def forward_response(id):
            return {
                "outer": {"messages": [{
                    "sender": {"nickname": "外层成员"}, "time": 123,
                    "message": [
                        {"type": "text", "data": {"text": "外层文字"}},
                        {"type": "forward", "data": {"id": "inner-secret"}},
                    ],
                }]},
                "inner-secret": {"messages": [{
                    "sender": {"nickname": "内层成员"}, "time": 124,
                    "message": [
                        {"type": "text", "data": {"text": "内层具体内容"}},
                        {"type": "image", "data": {"url": "https://gchat.qpic.cn/nested.png?token=secret"}},
                    ],
                }]},
            }[id]

        bot = FakeBot(responses={
            "get_msg": {"group_id": 100, "message": [{"type": "forward", "data": {"id": "outer"}}]},
            "get_forward_msg": forward_response,
        })
        media = media_module.MessageContent(self.store, lambda: {"300": bot})
        result = await media.content(self.store.messages()["items"][0]["id"])
        nested = result["nodes"][0]["segments"][1]
        encoded = json.dumps(result, ensure_ascii=False)

        self.assertEqual(nested["type"], "forward")
        self.assertEqual(nested["nodes"][0]["segments"][0]["text"], "内层具体内容")
        self.assertEqual(nested["nodes"][0]["segments"][1]["type"], "image")
        self.assertNotIn("inner-secret", encoded)
        self.assertNotIn("qpic", encoded)
        self.assertNotIn("secret", encoded)
        self.assertEqual([call[1].get("id") for call in bot.calls if call[0] == "get_forward_msg"], ["outer", "inner-secret"])

    async def test_cyclic_nested_forward_stops_with_a_safe_notice(self):
        bot = FakeBot(responses={
            "get_msg": {"group_id": 100, "message": [{"type": "forward", "data": {"id": "cycle"}}]},
            "get_forward_msg": {"messages": [{
                "sender": {"nickname": "成员"}, "time": 123,
                "message": [{"type": "forward", "data": {"id": "cycle"}}],
            }]},
        })
        media = media_module.MessageContent(self.store, lambda: {"300": bot})
        result = await media.content(self.store.messages()["items"][0]["id"])
        nested = result["nodes"][0]["segments"][0]

        self.assertEqual(nested["type"], "forward")
        self.assertIn("循环", nested["notice"])
        self.assertEqual([call[0] for call in bot.calls], ["get_msg", "get_forward_msg"])


class FakeMessage(list):
    def extract_plain_text(self):
        return "".join(segment.data.get("text", "") for segment in self if segment.type == "text")


def segment(kind, **data):
    return SimpleNamespace(type=kind, data=data)


def event(message, **changes):
    value = SimpleNamespace(
        time=int(time.time()),
        group_id=100,
        user_id=200,
        self_id=300,
        message_id=400,
        message=FakeMessage(message),
        sender=SimpleNamespace(card="群名片", nickname="昵称"),
        to_me=False,
        message_type="group",
    )
    value.get_message = lambda: value.message
    value.get_plaintext = lambda: value.message.extract_plain_text()
    value.get_type = lambda: "message"
    value.is_tome = lambda: value.to_me
    for key, item in changes.items():
        setattr(value, key, item)
    return value


class NormalizeEventTests(unittest.TestCase):
    def normalize(self, value):
        return normalize_module.normalize_event(value, bot_id="300", command_starts={"/", "!"})

    def test_rss_credentials_do_not_depend_on_preprocessor_order(self):
        for command in ("/add_cookies", "!添加cookies", "/添加Cookies"):
            value = event([segment("at", qq="300"), segment("text", text=f" {command} demo session=synthetic")])
            self.assertIsNone(self.normalize(value))
        self.assertIsNotNone(self.normalize(event([segment("text", text="讨论 /add_cookies 的用法")])))

    def test_original_message_preserves_command_after_framework_processing(self):
        value = event([segment("text", text="参数")])
        value.original_message = FakeMessage([segment("text", text="/help 参数")])

        result = self.normalize(value)

        self.assertEqual(result["text"], "/help 参数")
        self.assertTrue(result["is_command"])
        self.assertIn("help", result["command"])
        self.assertEqual(result["user_name"], "群名片")
        self.assertEqual(result["bot_id"], "300")

    def test_sender_fallback_and_alternative_command_prefix(self):
        value = event([segment("text", text="!help")], sender=SimpleNamespace(card="", nickname="昵称"))
        self.assertEqual(self.normalize(value)["user_name"], "昵称")
        self.assertTrue(self.normalize(value)["is_command"])
        value.sender = SimpleNamespace(card="", nickname="")
        self.assertEqual(self.normalize(value)["user_name"], "200")

    def test_private_events_are_ignored(self):
        value = event([segment("text", text="私聊")], message_type="private")
        del value.group_id
        self.assertIsNone(self.normalize(value))

    def test_bot_own_messages_are_ignored(self):
        value = event([segment("text", text="机器人自己的回复")], user_id=300)
        self.assertIsNone(self.normalize(value))

    def test_original_mentions_are_visible_and_do_not_hide_command(self):
        value = event([segment("text", text=" /help")], to_me=True)
        value.original_message = FakeMessage([
            segment("at", qq="300"), segment("text", text=" /help"),
        ])
        result = self.normalize(value)
        self.assertIn("300", result["text"])
        self.assertTrue(result["is_command"])
        self.assertTrue(result["is_tome"])

    def test_media_becomes_placeholder_without_download_urls_or_raw_payload(self):
        value = event([
            segment("text", text="看图片"),
            segment("image", url="https://private.example/image?token=secret", file="credential-value"),
            segment("record", url="https://private.example/voice?token=voice-secret"),
            segment("json", data='{"token":"raw-payload-secret"}'),
        ])

        result = self.normalize(value)
        encoded = json.dumps(result, ensure_ascii=False)

        self.assertIn("看图片", result["text"])
        self.assertGreater(len(result["text"]), len("看图片"))
        for secret in ("private.example", "credential-value", "voice-secret", "raw-payload-secret"):
            self.assertNotIn(secret, encoded)
        self.assertTrue(all(set(item) <= {"type", "text"} for item in result["segments"]))

    def test_long_content_is_bounded(self):
        result = self.normalize(event([segment("text", text="长" * 30000)]))
        self.assertLessEqual(len(result["text"]), 16000)
        self.assertLessEqual(sum(len(item["text"]) for item in result["segments"]), 16000)


class DashboardWebTests(unittest.IsolatedAsyncioTestCase):
    async def test_health_uses_same_auth_and_never_calls_provider_without_auth(self):
        calls = []
        def provider():
            calls.append(True)
            return {"items": [{"name": "steam_monitor", "loaded": True,
                               "stages": {"fetch": {"consecutive_failures": 2, "error_type": "TimeoutError"}},
                               "gauges": {"pending": 3}}]}
        app = web_module.create_dashboard_app(self.store, token="test-secret", health_provider=provider)
        transport = httpx.ASGITransport(app=app, client=("192.0.2.8", 12345))
        async with httpx.AsyncClient(transport=transport, base_url="http://bot.example") as client:
            denied = await client.get("/api/health")
            self.assertEqual(denied.status_code, 401)
            self.assertEqual(calls, [])
            allowed = await client.get("/api/health", headers={"Authorization": "Bearer test-secret"})
            self.assertEqual(allowed.status_code, 200)
            self.assertEqual(allowed.json()["items"][0]["gauges"]["pending"], 3)
            self.assertEqual(allowed.headers["cache-control"], "no-store")
            cross = await client.get("/api/health", headers={"Authorization": "Bearer test-secret", "Origin": "http://evil.example"})
            self.assertEqual(cross.status_code, 403)
            self.assertEqual(len(calls), 1)

    async def asyncSetUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.store = store_module.MessageStore(Path(self.temp_dir.name) / "web.sqlite3")
        self.store.initialize()
        self.store.add(record("1", text="只允许授权用户看到的群消息"))

    async def request(self, path, *, token="", client="127.0.0.1", host="localhost", headers=None):
        app = web_module.create_dashboard_app(self.store, token=token)
        transport = httpx.ASGITransport(app=app, client=(client, 12345))
        async with httpx.AsyncClient(transport=transport, base_url=f"http://{host}") as connection:
            return await connection.get(path, headers=headers or {})

    async def test_default_local_access_returns_messages_with_no_store_header(self):
        response = await self.request("/api/messages")
        self.assertEqual(response.status_code, 200)
        self.assertIn("只允许授权用户看到的群消息", response.text)
        self.assertEqual(response.headers.get("cache-control"), "no-store")
        overview = await self.request("/api/overview")
        self.assertEqual(overview.status_code, 200)
        self.assertIn("groups", overview.json())
        self.assertIn("stats", overview.json())
        self.assertEqual(overview.headers.get("cache-control"), "no-store")

    async def test_token_is_required_even_for_local_client_when_configured(self):
        for path in ("/api/messages", "/api/overview"):
            for headers in ({}, {"Authorization": "Bearer wrong"}):
                with self.subTest(path=path, headers=headers):
                    response = await self.request(path, token="test-secret", headers=headers)
                    self.assertEqual(response.status_code, 401)
                    self.assertNotIn("只允许授权用户看到的群消息", response.text)
                    self.assertEqual(response.headers.get("cache-control"), "no-store")
        response = await self.request(
            "/api/messages", token="test-secret", client="192.0.2.8", host="bot.example",
            headers={"Authorization": "Bearer test-secret"},
        )
        self.assertEqual(response.status_code, 200)

    async def test_token_in_url_does_not_authorize_requests(self):
        response = await self.request("/api/messages?token=test-secret", token="test-secret")
        self.assertEqual(response.status_code, 401)

    async def test_ipv6_loopback_and_ipv4_mapped_loopback_are_supported(self):
        for client in ("::1", "::ffff:127.0.0.1"):
            with self.subTest(client=client):
                response = await self.request("/api/messages", client=client, host="[::1]")
                self.assertEqual(response.status_code, 200)

    async def test_default_access_rejects_remote_clients_untrusted_hosts_and_proxies(self):
        cases = [
            {"client": "192.0.2.8"},
            {"host": "attacker.example"},
            {"headers": {"X-Forwarded-For": "127.0.0.1"}},
            {"headers": {"Forwarded": "for=127.0.0.1"}},
        ]
        for options in cases:
            with self.subTest(options=options):
                response = await self.request("/api/messages", **options)
                self.assertIn(response.status_code, (401, 403))
                self.assertNotIn("只允许授权用户看到的群消息", response.text)

    async def test_cross_origin_is_rejected_even_with_valid_token(self):
        response = await self.request(
            "/api/messages", token="test-secret",
            headers={"Authorization": "Bearer test-secret", "Origin": "http://attacker.example"},
        )
        self.assertEqual(response.status_code, 403)
        self.assertNotIn("只允许授权用户看到的群消息", response.text)
        same_origin = await self.request("/api/messages", headers={"Origin": "http://localhost"})
        self.assertEqual(same_origin.status_code, 200)

    async def test_invalid_query_parameters_are_rejected(self):
        for query in ("limit=0", "limit=201", "before_id=0", "kind=unknown", "q=" + "x" * 201):
            with self.subTest(query=query):
                response = await self.request("/api/messages?" + query)
                self.assertEqual(response.status_code, 422)

    async def test_database_errors_return_503_without_exposing_exception_details(self):
        def unavailable(**kwargs):
            raise RuntimeError("private database path /secret/member-chat.sqlite3")

        self.store.messages = unavailable
        response = await self.request("/api/messages")
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("member-chat", response.text)
        self.assertEqual(response.headers.get("cache-control"), "no-store")

    async def test_invalid_group_id_is_rejected_before_query_switch_or_send(self):
        app = web_module.create_dashboard_app(self.store)
        transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 12345))
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost",
                                     headers={"X-Dashboard-Request": "1"}) as connection:
            for gid in ("00", "10²", "１２３", str(2 ** 53 + 1)):
                with self.subTest(group=gid):
                    query = await connection.get("/api/plugins", params={"group_id": gid})
                    self.assertEqual(query.status_code, 422)
                    change = await connection.post("/api/plugins/groups/" + gid,
                                                   json={"plugin_name": "invalid_fixture_name", "enabled": True})
                    self.assertEqual(change.status_code, 422)
                    send = await connection.post("/api/send", json={
                        "request_id": str(uuid.uuid4()), "bot_id": "300", "group_id": gid, "text": "测试",
                    })
                    self.assertEqual(send.status_code, 422)

    async def test_send_endpoint_requires_json_custom_header_and_valid_payload(self):
        class Sender:
            def __init__(self): self.calls = []
            async def send(self, *args):
                self.calls.append(args)
                return {"request_id": args[0], "status": "sent", "message_id": "9"}

        sender = Sender()
        app = web_module.create_dashboard_app(self.store, message_sender=sender)
        transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 12345))
        payload = {"request_id": str(uuid.uuid4()), "bot_id": "300", "group_id": "100", "text": "你好"}
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as connection:
            missing_header = await connection.post("/api/send", json=payload)
            bad_type = await connection.post("/api/send", content="text", headers={"X-Dashboard-Request": "1"})
            invalid = await connection.post("/api/send", json=dict(payload, text="  "), headers={"X-Dashboard-Request": "1"})
            valid = await connection.post("/api/send", json=payload, headers={"X-Dashboard-Request": "1"})
        self.assertEqual(missing_header.status_code, 403)
        self.assertEqual(bad_type.status_code, 415)
        self.assertEqual(invalid.status_code, 422)
        self.assertEqual(valid.status_code, 200)
        self.assertEqual(len(sender.calls), 1)


if __name__ == "__main__":
    unittest.main()
