"""私聊收藏使用实际 OneBot 消息事件分发，发送和媒体接口均替换为本地模拟。"""

from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import unittest
from unittest.mock import AsyncMock, patch
from types import SimpleNamespace

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, Bot, GroupMessageEvent, Message, MessageSegment, PrivateMessageEvent
from nonebot.matcher import matchers
from nonebot.message import handle_event
from PIL import Image

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init(_env_file=None, driver="~fastapi+~httpx", command_start={"/"})

nonebot.load_plugin("src.plugins.private_bookmarks")
from src.plugins import private_bookmarks as plugin
from src.plugins.private_bookmarks.store import BookmarkStore
from src.plugins.private_bookmarks.capture import CaptureError, capture


_OWNER = 101
_BOT = 9001


def event(text, *, index=1, user=_OWNER, quoted=None, group=False):
    message = Message(text)
    data = dict(time=0, self_id=_BOT, post_type="message", user_id=user, message_id=index,
                message=message, original_message=message, raw_message=str(message),
                font=0, sender={"user_id": user}, to_me=True)
    if quoted is not None:
        data["reply"] = dict(time=0, message_type="private", message_id=190, real_id=190,
                             sender={"user_id": user}, message=Message(quoted))
    if group:
        return GroupMessageEvent(message_type="group", sub_type="normal", group_id=777, **data)
    return PrivateMessageEvent(message_type="private", sub_type="friend", **data)


def png_bytes():
    buffer = BytesIO()
    Image.new("RGB", (4, 4), "#7ab17c").save(buffer, format="PNG")
    return buffer.getvalue()


class BookmarkDispatchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = BookmarkStore(self.root / "collection.sqlite3")
        self.forward_response = None
        self.image_path = None
        self.calls = []

        patched_owner = patch.object(plugin, "configured_owner", return_value=str(_OWNER))
        patched_store = patch.object(plugin, "_STORE", self.store)
        patched_api = patch.object(Adapter, "_call_api", side_effect=self._api)
        for patcher in (patched_owner, patched_store, patched_api):
            self.addCleanup(patcher.stop)
            patcher.start()

        old_matchers = dict(matchers)
        self.addCleanup(self._restore, old_matchers)
        matchers.clear()
        matchers[5] = [plugin.save_cmd, plugin.find_cmd]
        self.bot = Bot(Adapter(nonebot.get_driver()), str(_BOT))

    @staticmethod
    def _restore(previous):
        matchers.clear()
        matchers.update(previous)

    async def _api(self, bot, method, **kwargs):
        self.calls.append((method, kwargs))
        if method == "get_forward_msg":
            return self.forward_response
        if method == "get_image" and self.image_path:
            return {"file": str(self.image_path)}
        return {"message_id": len(self.calls)}

    def sent(self):
        return [kwargs["message"] for method, kwargs in self.calls if method == "send_msg"]

    async def test_quoted_text_search_returns_literal_original(self):
        note = MessageSegment.text("例子 [CQ:at,qq=777] https://example.org/article")
        await handle_event(self.bot, event("/收 饥荒", quoted=note))
        self.assertIn("已收藏 #1", str(self.sent()[-1]))
        await handle_event(self.bot, event("/找 饥荒 EXAMPLE.ORG", index=2))
        result = self.sent()[-1]
        self.assertIn("https://example.org/article", result.extract_plain_text())
        self.assertIn("[CQ:at,qq=777]", result.extract_plain_text())
        self.assertTrue(all(segment.type == "text" for segment in result))

    async def test_fullwidth_and_spaced_bookmark_numbers_work_without_guessing_other_ids(self):
        await handle_event(self.bot, event("/收 示例", quoted=MessageSegment.text("收藏正文")))
        for index, value in enumerate(("＃１", "# 1", "#１"), 2):
            with self.subTest(value=value):
                await handle_event(self.bot, event("/找 " + value, index=index))
                self.assertIn("收藏正文", self.sent()[-1].extract_plain_text())
        for index, value in enumerate(("#0", "＃1 2", "#9999999999999999999999"), 6):
            await handle_event(self.bot, event("/找 " + value, index=index))
            self.assertIn("/找 #12", self.sent()[-1].extract_plain_text())

    async def test_private_owner_gate_checks_group_and_wrong_sender(self):
        await handle_event(self.bot, event("/收 私密", user=200))
        await handle_event(self.bot, event("/收 群消息", group=True))
        await handle_event(self.bot, event("/找"))
        self.assertIn("还没有内容", str(self.sent()[-1]))
        self.assertEqual(len(self.sent()), 1)
        self.assertFalse(self.store.path.exists())

    async def test_image_stored_and_served_after_original_disappears(self):
        original = png_bytes()
        self.image_path = self.root / "qq-cache.png"
        self.image_path.write_bytes(original)
        quoted = MessageSegment.image("test-file-id")
        await handle_event(self.bot, event("/收藏 温蒂", quoted=quoted))
        self.assertIn("已收藏 #1", str(self.sent()[-1]))
        self.image_path.unlink()

        reloaded = BookmarkStore(self.store.path)
        restored = reloaded.get(str(_BOT), str(_OWNER), 1)
        self.assertEqual(restored.images, (original,))
        await handle_event(self.bot, event("/找 温蒂", index=2))
        self.assertEqual(self.sent()[-1][0].type, "image")
        self.assertEqual(self.sent()[-1][0].data["file"], MessageSegment.image(original).data["file"])

    async def test_attached_image_command_works_and_image_keyword_gets_it(self):
        message = Message("/收 ") + MessageSegment.image(png_bytes())
        await handle_event(self.bot, event(message))
        self.assertIn("已收藏 #1", str(self.sent()[-1]))
        await handle_event(self.bot, event("/找 图片", index=2))
        self.assertEqual(self.sent()[-1][0].type, "image")

    async def test_combined_forward_parses_text_and_share_card(self):
        card = {"meta": {"news": {"title": "资料标题", "jumpUrl": "https://example.org/study"}}}
        self.forward_response = {"messages": [
            {"message": [{"type": "text", "data": {"text": "第一条"}}]},
            {"content": [{"type": "json", "data": {"data": json.dumps(card)}}]},
        ]}
        await handle_event(self.bot, event("/收", quoted=MessageSegment("forward", {"id": "fwd-01"})))
        self.assertIn("已收藏 #1", str(self.sent()[-1]))
        matching = self.store.search(str(_BOT), str(_OWNER), "资料标题")
        self.assertEqual(len(matching), 1)
        self.assertIn("第一条", matching[0].text)
        self.assertIn("https://example.org/study", matching[0].text)

    async def test_duplicate_dispatch_and_multiple_results(self):
        await handle_event(self.bot, event("/收 攻略一", index=1))
        await handle_event(self.bot, event("/收 同消息重放", index=1))
        await handle_event(self.bot, event("/收 攻略二", index=2))
        await handle_event(self.bot, event("/找收藏 攻略", index=3))
        listing = self.sent()[-1].extract_plain_text()
        self.assertIn("#2  攻略二", listing)
        self.assertIn("#1  攻略一", listing)
        self.assertNotIn("同消息重放", listing)
        await handle_event(self.bot, event("/找 #1", index=4))
        self.assertIn("攻略一", self.sent()[-1].extract_plain_text())

    async def test_raw_image_path_is_not_read_as_qq_media(self):
        candidate = self.root / "local.png"
        candidate.write_bytes(png_bytes())
        invalid_image = MessageSegment("image", {"file": str(candidate)})
        await handle_event(self.bot, event("/收", quoted=invalid_image))
        self.assertFalse(self.store.path.exists())
        self.assertIn("读取失败", str(self.sent()[-1]))
        self.assertNotIn("get_image", [method for method, _ in self.calls])

    async def test_unauthorized_image_host_is_not_fetched(self):
        image = MessageSegment("image", {"url": "http://127.0.0.1/image.png"})
        with patch("src.plugins.private_bookmarks.capture.httpx.AsyncClient") as client:
            await handle_event(self.bot, event("/收", quoted=image))
        client.assert_not_called()
        self.assertFalse(self.store.path.exists())

    async def test_wrapped_forward_string_is_literal_and_does_not_fetch_media(self):
        sample = "[CQ:image,file=literal.png]"
        response = {"nodes": [{"type": "node", "data": {"content": sample}}]}
        bot = SimpleNamespace(get_forward_msg=AsyncMock(return_value=response), get_image=AsyncMock())
        note, images = await capture(bot, Message(MessageSegment.forward("example")))
        self.assertEqual((note, images), (sample, ()))
        bot.get_image.assert_not_awaited()

    async def test_only_adapter_file_field_can_name_a_local_path(self):
        bot = SimpleNamespace(get_image=AsyncMock(return_value={"url": "file:///not_an_image.png"}))
        with patch("src.plugins.private_bookmarks.capture._read_local_image") as local:
            with self.assertRaisesRegex(CaptureError, "图片读取失败"):
                await capture(bot, Message(MessageSegment.image("safe-id")))
            local.assert_not_called()
        bot.get_image.assert_awaited_once_with(file="safe-id")

    async def test_all_cards_and_counts_are_checked_before_downloading_any_image(self):
        bot = SimpleNamespace(get_image=AsyncMock(), get_forward_msg=AsyncMock())
        def card(records):
            return MessageSegment("forward", {"content": records})
        valid = card([{"message": "好"}])
        for invalid, reason in (
            (card([{"message": "a"}] * 21), "20 条"),
            (card([{"message": [valid]}]), "嵌套转发"),
            (Message([valid] * 4), "三条"),
            (Message([MessageSegment.image("id")] * 5), "5 张"),
            (card([{"message": [None]}]), "无法解析"),
        ):
            with self.subTest(reason=reason), self.assertRaisesRegex(CaptureError, reason):
                await capture(bot, Message(MessageSegment.image("safe-id")) + invalid)
        bot.get_image.assert_not_awaited()
        bot.get_forward_msg.assert_not_awaited()

    async def test_short_commands_do_not_take_other_prefixes(self):
        for text in ("/收听", "/找人", "/收藏夹"):
            await handle_event(self.bot, event(text))
        self.assertFalse(self.store.path.exists())
        self.assertEqual(self.sent(), [])


class BookmarkStoreTests(unittest.TestCase):
    def test_query_is_literal_and_scoped(self):
        with TemporaryDirectory() as folder:
            store = BookmarkStore(Path(folder) / "collection.sqlite3")
            entry_id = store.save("bot", "owner", "command", "％_样例", "C++ 教程", ())
            store.save("bot", "another", "command", "%_样例", "C++ 教程", ())
            self.assertEqual([entry.id for entry in store.search("bot", "owner", "%_样例 c++")], [entry_id])
            self.assertIsNone(store.get("bot", "another", entry_id))
            self.assertIsNone(store.get("other", "owner", entry_id))
