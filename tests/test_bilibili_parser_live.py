"""B 站直播间解析：验证链接识别和房间信息卡片。"""

import json
import unittest
from unittest.mock import AsyncMock, Mock, patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, Message, MessageSegment


# 初始化 driver 只为导入插件；不会启动机器人或发送 QQ 消息。
try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.bilibili_parser import parser  # noqa: E402


class BilibiliLiveLinkTests(unittest.TestCase):
    def test_text_and_card_links_find_live_room(self) -> None:
        text = Message(MessageSegment.text("来看直播 https://m.live.bilibili.com/12345?foo=1"))
        self.assertEqual(parser._find_message_refs(text), [("live", "12345")])

        card = {"meta": {"detail_1": {"qqdocurl": "https://live.bilibili.com/blanc/67890"}}}
        message = Message(MessageSegment.json(json.dumps(card)))
        self.assertEqual(
            parser._find_message_refs(message),
            [("url", "https://live.bilibili.com/blanc/67890"), ("live", "67890")],
        )

    def test_unrelated_live_path_falls_back_to_generic_page(self) -> None:
        # 不是房间号，但仍然是 B 站页面，交给通用解析。
        self.assertEqual(
            parser._find_refs("https://live.bilibili.com/p/eden"),
            [("url", "https://live.bilibili.com/p/eden")],
        )
        self.assertIsNone(parser._classify_url("https://live.bilibili.com/p/eden"))


class BilibiliLiveFetchTests(unittest.IsolatedAsyncioTestCase):
    async def test_live_room_uses_canonical_id_and_status(self) -> None:
        room_resp = Mock(status_code=200)
        room_resp.json.return_value = {
            "code": 0,
            "data": {
                "room_id": 98765,
                "title": "一起打游戏",
                "live_status": 1,
                "live_time": "2026-09-24 20:00:00",
                "parent_area_name": "网游",
                "area_name": "其他游戏",
                "keyframe": "//i0.hdslb.com/live.jpg",
            },
        }
        anchor_resp = Mock(status_code=200)
        anchor_resp.json.return_value = {"code": 0, "data": {"info": {"uname": "测试主播"}}}
        client = AsyncMock()
        client.__aenter__.return_value = client
        client.get.side_effect = [room_resp, anchor_resp]

        with patch.object(parser.httpx, "AsyncClient", return_value=client):
            result = await parser._fetch_live("123")

        self.assertEqual(result["link"], "https://live.bilibili.com/98765")
        self.assertEqual(result["author"], "测试主播")
        self.assertEqual(result["cover"], "https://i0.hdslb.com/live.jpg")
        self.assertIn("状态：直播中", result["lines"])
        self.assertIn("开播：2026-09-24 20:00:00", result["lines"])
        self.assertIn("主播：测试主播", parser._result_to_text(result))

    async def test_anchor_failure_does_not_hide_room_info(self) -> None:
        room_resp = Mock(status_code=200)
        room_resp.json.return_value = {
            "code": 0,
            "data": {
                "room_id": 123,
                "title": "已下播",
                "live_status": 0,
                "live_time": "0000-00-00 00:00:00",
                "user_cover": "https://i0.hdslb.com/cover.jpg",
            },
        }
        client = AsyncMock()
        client.__aenter__.return_value = client
        client.get.side_effect = [room_resp, parser.httpx.TimeoutException("timeout")]

        with patch.object(parser.httpx, "AsyncClient", return_value=client):
            result = await parser._fetch_live("123")

        self.assertEqual(result["author"], "未知")
        self.assertEqual(result["lines"], ["状态：未开播"])
        self.assertEqual(result["cover"], "https://i0.hdslb.com/cover.jpg")
