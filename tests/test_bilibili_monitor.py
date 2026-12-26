# B站监控回归：合成动态结构、HTTP/发送替身用于检查内容提取、代理、转发及风控响应。
# 下面的 driver 初始化只为允许注册入口；测试直接调用受控函数，不启动周期轮询或真实 QQ。
import unittest
from unittest.mock import AsyncMock, Mock, patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter


# 只初始化 driver 以允许插件注册响应器；不会启动 driver、后台轮询或外部服务。
try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.bilibili_monitor import api, config, forward, handlers


class BilibiliMonitorTests(unittest.TestCase):
    def test_proxy_uses_shared_proxy_selector(self) -> None:
        """图片转发取代理时，必须通过已导入的统一选择函数。"""
        with patch.object(
            config, "first_available_proxy", return_value="http://127.0.0.1:7897"
        ) as select_proxy:
            proxy = config._proxy({"proxy": "http://legacy-proxy:7890"})

        self.assertEqual(proxy, "http://127.0.0.1:7897")
        select_proxy.assert_called_once_with("http://legacy-proxy:7890")

    def test_archive_dynamic_extracts_title_cover_and_video_link(self) -> None:
        item = {
            "id_str": "123",
            "modules": {
                "module_dynamic": {
                    "desc": None,
                    "major": {
                        "type": "MAJOR_TYPE_ARCHIVE",
                        "archive": {
                            "title": "测试视频",
                            "cover": "//example.com/cover.jpg",
                            "bvid": "BV1TEST",
                        },
                    },
                }
            },
        }

        text, images = api._extract_dynamic_content(item)

        self.assertEqual(text, "测试视频")
        self.assertEqual(images, ["https://example.com/cover.jpg"])
        self.assertEqual(api._dynamic_link(item), "https://www.bilibili.com/video/BV1TEST")

    def test_opus_dynamic_extracts_summary_and_pictures(self) -> None:
        """兼容当前 B站 OPUS 动态的 summary + pics 结构。"""
        item = {
            "modules": {
                "module_dynamic": {
                    "desc": None,
                    "major": {
                        "type": "MAJOR_TYPE_OPUS",
                        "opus": {
                            "summary": {"text": "翻译：航空"},
                            "pics": [
                                {"url": "http://i0.hdslb.com/example.png"},
                            ],
                        },
                    },
                }
            }
        }

        text, images = api._extract_dynamic_content(item)

        self.assertEqual(text, "翻译：航空")
        self.assertEqual(images, ["http://i0.hdslb.com/example.png"])

    def test_find_subscription_accepts_uid_and_case_insensitive_name(self) -> None:
        subscription = {"uid": "123456", "name": "ExampleUP", "groups": [1]}
        cfg = {"subscriptions": [subscription]}

        self.assertIs(config._find_sub(cfg, "123456"), subscription)
        self.assertIs(config._find_sub(cfg, "exampleup"), subscription)


class BilibiliMonitorForwardTests(unittest.IsolatedAsyncioTestCase):
    async def test_proxy_failure_falls_back_to_direct_download(self) -> None:
        with patch.object(
            forward,
            "_download_image_once",
            new=AsyncMock(side_effect=[None, b"image-bytes"]),
        ) as download_once:
            result = await forward._download_image(
                "http://i0.hdslb.com/example.png", "http://127.0.0.1:7897"
            )

        self.assertEqual(result, b"image-bytes")
        self.assertEqual(
            download_once.await_args_list[0].args,
            ("http://i0.hdslb.com/example.png", "http://127.0.0.1:7897"),
        )
        self.assertEqual(
            download_once.await_args_list[1].args,
            ("http://i0.hdslb.com/example.png", ""),
        )

    async def test_send_one_sends_text_then_image_forward(self) -> None:
        bot = AsyncMock()
        bot.self_id = "10001"
        item = {
            "text": "翻译：航空",
            "link": "https://t.bilibili.com/1000000000000000123",
            "author": "示例UP主",
            "images": ["http://i0.hdslb.com/example.png"],
        }
        sub = {"name": "示例UP主"}

        with (
            patch.object(forward, "_get_bot", return_value=bot),
            patch.object(forward, "_gs_skip_push", return_value=False),
            patch.object(forward.config, "_load_config", return_value={}),
            patch.object(forward.config, "_proxy", return_value=""),
            patch.object(forward, "_download_image", new=AsyncMock(return_value=b"png")),
        ):
            result = await forward._send_one(123456, sub, item)

        self.assertTrue(result)
        bot.send_group_msg.assert_awaited_once()
        bot.call_api.assert_awaited_once()
        call = bot.call_api.await_args
        self.assertEqual(call.args[0], "send_group_forward_msg")
        self.assertEqual(call.kwargs["group_id"], 123456)
        self.assertEqual(len(call.kwargs["messages"]), 1)

    async def test_long_text_stops_before_next_part_after_unsubscribe(self) -> None:
        bot = Mock(self_id="10001", send_group_msg=AsyncMock(), call_api=AsyncMock())
        acks = []
        with (
            patch.object(forward, "_get_bot", return_value=bot),
            patch.object(forward, "_text_parts", return_value=["一", "二", "三"]),
            self.assertRaises(forward.DeliverySkipped),
        ):
            await forward._deliver_one(1, {}, {}, 0, acks.append, lambda: not acks)
        self.assertEqual(acks, [forward._TEXT_PART_BASE + 1])
        bot.send_group_msg.assert_awaited_once()

    async def test_long_digest_acks_sent_parts_and_resume_skips_them(self) -> None:
        sent = []

        async def send_group_msg(**kwargs):
            sent.append(str(kwargs["message"]))
            if len(sent) == 2:
                raise RuntimeError("second part")

        bot = Mock(self_id="10001", send_group_msg=AsyncMock(side_effect=send_group_msg), call_api=AsyncMock())
        item = {"text": "字" * 5000, "digest_count": 3, "images": []}
        sub = {"name": "UP"}
        acks = []
        with (
            patch.object(forward, "_get_bot", return_value=bot),
            patch.object(forward.config, "_load_config", return_value={}),
            patch.object(forward.config, "_max_images", return_value=0),
        ):
            with self.assertRaises(RuntimeError):
                await forward._deliver_one(1, sub, item, 0, acks.append, lambda: True)
            self.assertEqual(acks, [forward._TEXT_PART_BASE + 1])
            first = sent[0]
            await forward._deliver_one(1, sub, item, acks[-1], acks.append, lambda: True)
        self.assertEqual(sent.count(first), 1)
        self.assertEqual(acks[-1], 1)
        bot.call_api.assert_not_awaited()

    async def test_legacy_text_cursor_skips_text_and_still_sends_images(self) -> None:
        bot = Mock(self_id="10001", send_group_msg=AsyncMock(), call_api=AsyncMock())
        item = {"text": "短动态", "images": ["https://img.example/a.jpg"], "author": "UP"}
        acks = []
        with (
            patch.object(forward, "_get_bot", return_value=bot),
            patch.object(forward.config, "_load_config", return_value={}),
            patch.object(forward.config, "_max_images", return_value=4),
            patch.object(forward.config, "_proxy", return_value=""),
            patch.object(forward, "_download_image", new=AsyncMock(return_value=b"png")),
        ):
            await forward._deliver_one(1, {"name": "UP"}, item, 1, acks.append, lambda: True)
            await forward._deliver_one(1, {"name": "UP"}, item, 2, acks.append, lambda: True)
        bot.send_group_msg.assert_not_awaited()
        bot.call_api.assert_awaited_once()
        self.assertEqual(acks, [2])


class DynamicPollingTests(unittest.IsolatedAsyncioTestCase):
    async def test_poll_rereads_progress_and_does_not_send_history(self):
        sub = {"uid": "10", "name": "测试"}
        latest = {"last_guid": {}, "events": [{"done": True}]}
        with (
            patch.object(config, "_load_config", return_value={"subscriptions": [sub]}),
            patch.object(config, "_load_state", side_effect=[{"last_guid": {}, "events": []}, latest]),
            patch.object(forward, "_get_bot", return_value=Mock()),
            patch.object(api, "_fetch_dynamics", AsyncMock(return_value=[{"guid": "9"}, {"guid": "8"}])),
            patch.object(handlers._queue, "enqueue") as enqueue,
            patch.object(config, "_save_state") as save,
        ):
            await handlers._fetch_once()
        save.assert_called_once_with({"last_guid": {"10": "9"}, "events": [{"done": True}]})
        enqueue.assert_not_called()

    def test_legacy_name_cursor_and_bounded_catchup(self):
        sub = {"uid": "10", "name": "测试"}
        items = [{"guid": str(i)} for i in range(15, 0, -1)]
        for previous, expected in (("1", range(2, 16)), ("missing", range(6, 16)), ("15", [])):
            state = {"last_guid": {"测试": previous}}
            with (
                self.subTest(previous=previous),
                patch.object(config, "_load_state", return_value=state),
                patch.object(handlers._queue, "enqueue") as enqueue,
                patch.object(config, "_save_state") as save,
            ):
                handlers._record_dynamics(sub, "10", "测试", items)
                self.assertEqual(state["last_guid"]["10"], "15")
                save.assert_called_once_with(state)
                if expected:
                    enqueue.assert_called_once_with(state, sub, [{"guid": str(i)} for i in expected])
                else:
                    enqueue.assert_not_called()

    async def test_corrupt_journal_prevents_network_and_writes(self):
        with (
            patch.object(config, "_load_config", return_value={"subscriptions": [{"uid": "10"}]}),
            patch.object(config, "_load_state", side_effect=ValueError("InvalidDeliveryJournal")),
            patch.object(forward, "_get_bot", return_value=Mock()),
            patch.object(api, "_fetch_dynamics", AsyncMock()) as fetch,
            patch.object(config, "_save_state") as save,
        ):
            with self.assertRaisesRegex(ValueError, "InvalidDeliveryJournal"):
                await handlers._fetch_once()
        fetch.assert_not_awaited()
        save.assert_not_called()


class BilibiliMonitorRiskControlTests(unittest.IsolatedAsyncioTestCase):
    async def test_expired_cookie_is_reported_when_feed_returns_minus_352(self) -> None:
        client = AsyncMock()
        client.__aenter__.return_value = client
        feed_response = Mock(status_code=200)
        feed_response.json.return_value = {"code": -352, "message": "-352"}
        nav_response = Mock(status_code=200)
        nav_response.json.return_value = {
            "code": -101,
            "message": "账号未登录",
            "data": {"isLogin": False},
        }
        client.get.side_effect = [feed_response, nav_response]

        with (
            patch.object(api, "_get_cookie", return_value="SESSDATA=expired"),
            patch.object(api.httpx, "AsyncClient", return_value=client),
        ):
            with self.assertRaisesRegex(
                api.BilibiliRiskControlError, "Cookie 登录态已失效"
            ):
                await api._fetch_dynamics("123456")

        self.assertEqual(client.get.await_count, 2)

    async def test_risk_control_stops_remaining_subscriptions(self) -> None:
        cfg = {
            "subscriptions": [
                {"uid": "11111", "name": "甲"},
                {"uid": "22222", "name": "乙"},
            ]
        }
        fetch = AsyncMock(
            side_effect=api.BilibiliRiskControlError("B站触发风控（code -352）")
        )

        with (
            patch.object(config, "_load_config", return_value=cfg),
            patch.object(config, "_load_state", return_value={"last_guid": {}}),
            patch.object(forward, "_get_bot", return_value=Mock()),
            patch.object(api, "_fetch_dynamics", new=fetch),
        ):
            with self.assertRaises(api.BilibiliRiskControlError):
                await handlers._poll_once()

        fetch.assert_awaited_once_with("11111")


if __name__ == "__main__":
    unittest.main()
