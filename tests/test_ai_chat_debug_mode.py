# 调试模式开关与 Imagine 失败文案，全部离线。
import unittest

import nonebot
from nonebot.adapters.onebot.v11 import Adapter

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)


from src.plugins.ai_chat.debug_mode import (
    clear_all,
    format_failure,
    is_enabled,
    parse_arg,
    set_enabled,
)
from src.plugins.ai_chat.imagine_errors import (
    PUBLIC_FAIL,
    PUBLIC_NO_IMAGE,
    ImagineError,
    inspect_imagine_response,
)


class DebugModeTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_all()

    def tearDown(self) -> None:
        clear_all()

    def test_parse_arg(self) -> None:
        self.assertEqual(parse_arg(""), "status")
        self.assertEqual(parse_arg("  "), "status")
        self.assertEqual(parse_arg("开"), "on")
        self.assertEqual(parse_arg("开启"), "on")
        self.assertEqual(parse_arg("ON"), "on")
        self.assertEqual(parse_arg("关"), "off")
        self.assertEqual(parse_arg("关闭"), "off")
        self.assertEqual(parse_arg("off"), "off")
        self.assertIsNone(parse_arg("maybe"))
        self.assertIsNone(parse_arg("debug"))

    def test_toggle_is_per_user(self) -> None:
        self.assertFalse(is_enabled(10001))
        set_enabled(10001, True)
        self.assertTrue(is_enabled("10001"))
        self.assertFalse(is_enabled(10002))
        set_enabled(10001, False)
        self.assertFalse(is_enabled(10001))

    def test_format_failure_hides_detail_by_default(self) -> None:
        text = format_failure(PUBLIC_FAIL, "内容审核未通过", user_id=10001)
        self.assertEqual(text, PUBLIC_FAIL)
        self.assertNotIn("审核", text)

    def test_format_failure_keeps_public_result_and_records_detail_separately(self) -> None:
        from src.bot_core import debug_trace
        set_enabled(10001, True)
        record = debug_trace.Trace("imagine", "10001")
        with debug_trace.bind(record):
            text = format_failure(PUBLIC_FAIL, "内容审核未通过（respect_moderation=false）", user_id=10001)
        self.assertEqual(text, PUBLIC_FAIL)
        self.assertIn("respect_moderation=false", debug_trace.render(debug_trace.snapshot(record)))
        # 其他人仍然只看到对外文案
        other = format_failure(PUBLIC_FAIL, "内容审核未通过", user_id=10002)
        self.assertEqual(other, PUBLIC_FAIL)


class ImagineErrorTests(unittest.TestCase):
    def test_str_is_public_only(self) -> None:
        exc = ImagineError(PUBLIC_FAIL, "status=400 policy")
        self.assertEqual(str(exc), PUBLIC_FAIL)
        self.assertEqual(exc.user_message(), PUBLIC_FAIL)
        self.assertEqual(
            exc.user_message(debug=True),
            f"{PUBLIC_FAIL}\n【调试】status=400 policy",
        )

    def test_http_error_stays_vague(self) -> None:
        with self.assertRaises(ImagineError) as ctx:
            inspect_imagine_response(400, {"error": {"message": "Content policy violation"}})
        exc = ctx.exception
        self.assertEqual(str(exc), PUBLIC_FAIL)
        self.assertIn("Content policy violation", exc.detail)
        self.assertIn("status=400", exc.detail)

    def test_moderation_false_is_failure_not_placeholder(self) -> None:
        with self.assertRaises(ImagineError) as ctx:
            inspect_imagine_response(
                200,
                {
                    "data": [
                        {
                            "b64_json": "aaaa",
                            "respect_moderation": False,
                        }
                    ]
                },
            )
        exc = ctx.exception
        self.assertEqual(str(exc), PUBLIC_FAIL)
        self.assertIn("respect_moderation=false", exc.detail)

    def test_success_passes_item(self) -> None:
        item = inspect_imagine_response(
            200,
            {"data": [{"b64_json": "aaaa", "respect_moderation": True}]},
        )
        self.assertEqual(item["b64_json"], "aaaa")

    def test_missing_data_is_no_image(self) -> None:
        with self.assertRaises(ImagineError) as ctx:
            inspect_imagine_response(200, {"data": []})
        self.assertEqual(str(ctx.exception), PUBLIC_NO_IMAGE)

    def test_respect_moderation_omitted_is_ok(self) -> None:
        item = inspect_imagine_response(200, {"data": [{"b64_json": "aaaa"}]})
        self.assertEqual(item["b64_json"], "aaaa")


if __name__ == "__main__":
    unittest.main()
