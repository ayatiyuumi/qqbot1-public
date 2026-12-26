"""B 站视频不可访问时，应给用户可理解的提示。"""

import unittest
from unittest.mock import AsyncMock, Mock, patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter


# 只初始化 driver 以导入插件；不会启动机器人或发送 QQ 消息。
try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.bilibili_parser import parser  # noqa: E402


class BilibiliVideoErrorTests(unittest.IsolatedAsyncioTestCase):
    async def test_code_62012_explains_possible_unavailable_reasons(self) -> None:
        response = Mock(status_code=200)
        response.json.return_value = {"code": 62012, "message": "62012", "data": None}
        client = AsyncMock()
        client.__aenter__.return_value = client
        client.get.return_value = response

        with patch.object(parser.httpx, "AsyncClient", return_value=client):
            with self.assertRaises(ValueError) as raised:
                await parser._fetch_video("bvid", "BV1xx411c7mD")

        message = str(raised.exception)
        for reason in ("已删除", "不可见", "审核中", "权限不足"):
            self.assertIn(reason, message)
        self.assertIn("可能", message)
        self.assertNotIn("获取信息失败：62012", message)

    async def test_malformed_payloads_do_not_return_broken_links_or_service_errors(self) -> None:
        response = Mock(status_code=200)
        client = AsyncMock()
        client.__aenter__.return_value = client
        client.get.return_value = response
        with patch.object(parser.httpx, "AsyncClient", return_value=client):
            for payload in (None, [], {}, {"code": 0, "data": None}, {"code": 0, "data": {}},
                            {"code": -503, "message": "private-test-error"},
                            {"code": 0, "data": {"item": []}}):
                response.json.return_value = payload
                for load, args in ((parser._fetch_dynamic, ("1",)), (parser._fetch_video, ("aid", "1"))):
                    with self.subTest(payload=payload, fn=load.__name__):
                        with self.assertRaises(ValueError) as raised:
                            await load(*args)
                        self.assertNotIn("private-test-error", str(raised.exception))
            response.json.side_effect = ValueError("private-test-error")
            with self.assertRaisesRegex(ValueError, "重试"):
                await parser._fetch_space("42")

    async def test_other_video_errors_keep_existing_message(self) -> None:
        response = Mock(status_code=200)
        response.json.return_value = {"code": -404, "message": "not found"}
        client = AsyncMock()
        client.__aenter__.return_value = client
        client.get.return_value = response

        with patch.object(parser.httpx, "AsyncClient", return_value=client):
            with self.assertRaisesRegex(ValueError, "not found.*code -404"):
                await parser._fetch_video("aid", "123")
