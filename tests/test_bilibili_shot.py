"""截图搜 B 站原视频的离线回归；识图、搜索和封面均为替身，不访问外网。"""

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, GroupMessageEvent, Message, MessageSegment
from nonebot.exception import FinishedException

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.bilibili_shot import clues, handlers, image, pipeline, search
from src.plugins.bilibili_shot.search import Hit


BV = "BV1xx411c7mD"


def group_event(*, with_image=True, reply_image=False):
    message = Message("/搜B站")
    if with_image:
        message += MessageSegment.image("https://example.invalid/shot.jpg")
    event = GroupMessageEvent(
        time=0, self_id=999, post_type="message", sub_type="normal",
        user_id=1, message_type="group", group_id=100, message_id=7,
        message=message, original_message=message.copy(), raw_message="/搜B站",
        font=0, sender={"user_id": 1}, to_me=True,
    )
    if reply_image:
        event.reply = SimpleNamespace(
            message=Message(MessageSegment.image("https://example.invalid/quoted.jpg")),
        )
    return event


def view_result(**overrides):
    data = {
        "title": "测试视频",
        "author": "测试UP",
        "link": f"https://www.bilibili.com/video/{BV}",
        "cover": "https://i0.hdslb.com/bfs/cover.jpg",
    }
    data.update(overrides)
    return data


def search_payload(*rows):
    return {"code": 0, "data": {"result": list(rows)}}


class ClueParseTests(unittest.TestCase):
    def test_json_inside_markdown_fence_is_accepted(self):
        raw = '```json\n{"bv":"BV1xx411c7mD","av":"","title":"标题","up":"UP主","danmaku":"好活","is_anime_frame":false}\n```'
        got = clues.parse_vision_json(raw)
        self.assertEqual(got.bv, BV)
        self.assertEqual(got.title, "标题")
        self.assertEqual(got.up, "UP主")
        self.assertEqual(got.danmaku, "好活")
        self.assertFalse(got.is_anime_frame)

    def test_invalid_bv_is_rescued_from_surrounding_text(self):
        got = clues.parse_vision_json(
            '{"bv":"不是编号","title":"看看 BV1xx411c7mD 这个","up":"","danmaku":"","is_anime_frame":false}'
        )
        self.assertEqual(got.bv, BV)

    def test_plain_ocr_text_still_extracts_bv_and_title(self):
        got = clues.parse_vision_json("播放中 BV1xx411c7mD\n很长的视频标题在这里")
        self.assertEqual(got.bv, BV)
        self.assertIn("视频标题", got.title)

    def test_search_queries_prefer_title_then_up_then_danmaku(self):
        got = clues.search_queries(clues.Clues(title="标题", up="UP主", danmaku="好活当赏"))
        self.assertEqual(got, ["标题", "标题 UP主", "UP主", "好活当赏"])

    def test_short_noise_is_not_used_as_a_query(self):
        self.assertEqual(clues.search_queries(clues.Clues(title="啊", up="", danmaku="")), [])


class SearchParseTests(unittest.TestCase):
    def test_html_tags_are_stripped_from_titles(self):
        self.assertEqual(search.strip_html("看<em class='keyword'>标题</em>啊"), "看标题啊")

    def test_hits_skip_invalid_or_duplicate_bvid(self):
        payload = search_payload(
            {"bvid": "not-a-bv", "title": "坏", "author": "A"},
            {"bvid": BV, "title": "第一<em>条</em>", "author": "UP", "pic": "//i0.hdslb.com/a.jpg"},
            {"bvid": BV, "title": "重复", "author": "UP"},
            {"bvid": "BV1xx411c7mE", "title": "第二条", "author": "乙"},
        )
        hits = search.hits_from_search_payload(payload, source="B站搜索", limit=3)
        self.assertEqual([hit.bvid for hit in hits], [BV, "BV1xx411c7mE"])
        self.assertEqual(hits[0].title, "第一条")
        self.assertEqual(hits[0].cover, "https://i0.hdslb.com/a.jpg")
        self.assertEqual(hits[0].url, f"https://www.bilibili.com/video/{BV}")

    def test_anime_titles_keep_native_name_episode_and_timestamp(self):
        titles, extra, similarity = search.anime_titles({
            "result": [{
                "similarity": 0.93,
                "episode": 3,
                "from": 125.4,
                "anilist": {
                    "title": {"native": "辉夜大小姐", "romaji": "Kaguya-sama", "english": ""},
                    "synonyms": ["辉夜"],
                },
            }],
        })
        self.assertEqual(titles[:2], ["辉夜大小姐", "Kaguya-sama"])
        self.assertIn("辉夜", titles)
        self.assertEqual(extra, "第3集 2:05")
        self.assertAlmostEqual(similarity, 0.93)


def _image_ref(seg) -> str:
    data = seg.data or {}
    return str(data.get("url") or data.get("file") or "")


class ImageSegmentTests(unittest.TestCase):
    def test_command_image_is_preferred_over_quoted_image(self):
        event = group_event(with_image=True, reply_image=True)
        seg = image.image_segment(event)
        self.assertIsNotNone(seg)
        self.assertEqual(_image_ref(seg), "https://example.invalid/shot.jpg")

    def test_quoted_image_is_used_when_command_has_none(self):
        event = group_event(with_image=False, reply_image=True)
        seg = image.image_segment(event)
        self.assertIsNotNone(seg)
        self.assertEqual(_image_ref(seg), "https://example.invalid/quoted.jpg")

    def test_missing_image_returns_none(self):
        self.assertIsNone(image.image_segment(group_event(with_image=False)))


class PipelineTests(unittest.IsolatedAsyncioTestCase):
    async def test_bv_fetch_skips_keyword_and_anime_search(self):
        clues_obj = clues.Clues(bv=BV, title="标题")
        with (
            patch.object(pipeline, "extract_clues", AsyncMock(return_value=clues_obj)),
            patch.object(pipeline, "_fetch_exact", AsyncMock(return_value=Hit(
                bvid=BV, title="测试视频", author="测试UP",
                url=f"https://www.bilibili.com/video/{BV}", source=f"画面里的 {BV}",
            ))) as fetch,
            patch.object(pipeline, "search_bilibili", AsyncMock()) as bili,
            patch.object(pipeline, "search_trace_moe", AsyncMock()) as moe,
        ):
            result = await pipeline.find_videos(b"img")
        fetch.assert_awaited_once()
        bili.assert_not_awaited()
        moe.assert_not_awaited()
        self.assertTrue(result.exact)
        self.assertEqual(result.hits[0].bvid, BV)
        text = pipeline.format_result(result)
        self.assertIn("视频编号", text)
        self.assertIn("测试视频", text)

    async def test_title_search_returns_top_hits(self):
        clues_obj = clues.Clues(title="测试标题", up="测试UP")
        hits = [
            Hit(bvid=BV, title="候选一", author="测试UP", url=f"https://www.bilibili.com/video/{BV}", source="B站搜索"),
            Hit(bvid="BV1xx411c7mE", title="候选二", author="乙", url="https://www.bilibili.com/video/BV1xx411c7mE", source="B站搜索"),
            Hit(bvid="BV1xx411c7mF", title="候选三", author="丙", url="https://www.bilibili.com/video/BV1xx411c7mF", source="B站搜索"),
        ]
        with (
            patch.object(pipeline, "extract_clues", AsyncMock(return_value=clues_obj)),
            patch.object(pipeline, "_fetch_exact", AsyncMock(return_value=None)),
            patch.object(pipeline, "search_bilibili", AsyncMock(return_value=hits)) as bili,
            patch.object(pipeline, "search_trace_moe", AsyncMock()) as moe,
        ):
            result = await pipeline.find_videos(b"img")
        self.assertEqual([call.args[0] for call in bili.await_args_list], ["测试标题"])
        moe.assert_not_awaited()
        self.assertEqual([hit.title for hit in result.hits], ["候选一", "候选二", "候选三"])
        self.assertIn("候选", pipeline.format_result(result))

    async def test_empty_title_falls_back_to_trace_moe_then_bilibili(self):
        clues_obj = clues.Clues(is_anime_frame=True)
        anime_hit = Hit(bvid=BV, title="番剧投稿", author="官方", url=f"https://www.bilibili.com/video/{BV}", source="番剧画面")
        with (
            patch.object(pipeline, "extract_clues", AsyncMock(return_value=clues_obj)),
            patch.object(pipeline, "_fetch_exact", AsyncMock(return_value=None)),
            patch.object(pipeline, "search_trace_moe", AsyncMock(return_value=(["辉夜大小姐"], "第3集 2:05", 0.93))),
            patch.object(pipeline, "search_bilibili", AsyncMock(return_value=[anime_hit])) as bili,
            patch.object(pipeline.image, "preprocess_jpeg", return_value=(b"jpeg", "image/jpeg")),
        ):
            result = await pipeline.find_videos(b"img")
        self.assertEqual(bili.await_args.args[0], "辉夜大小姐")
        self.assertEqual(result.anime, "辉夜大小姐")
        self.assertEqual(result.hits[0].extra, "第3集 2:05")

    async def test_low_similarity_anime_match_is_ignored(self):
        clues_obj = clues.Clues(is_anime_frame=True)
        with (
            patch.object(pipeline, "extract_clues", AsyncMock(return_value=clues_obj)),
            patch.object(pipeline, "_fetch_exact", AsyncMock(return_value=None)),
            patch.object(pipeline, "search_trace_moe", AsyncMock(return_value=(["辉夜大小姐"], "第1集", 0.4))),
            patch.object(pipeline, "search_bilibili", AsyncMock()) as bili,
            patch.object(pipeline.image, "preprocess_jpeg", return_value=(b"jpeg", "image/jpeg")),
        ):
            result = await pipeline.find_videos(b"img")
        bili.assert_not_awaited()
        self.assertEqual(result.hits, [])
        self.assertIn("没从截图里读到", result.note)

    async def test_known_title_without_hits_keeps_crop_hint(self):
        clues_obj = clues.Clues(title="一个很具体的标题")
        with (
            patch.object(pipeline, "extract_clues", AsyncMock(return_value=clues_obj)),
            patch.object(pipeline, "_fetch_exact", AsyncMock(return_value=None)),
            patch.object(pipeline, "search_bilibili", AsyncMock(return_value=[])),
            patch.object(pipeline, "search_trace_moe", AsyncMock(return_value=([], "", 0.0))),
            patch.object(pipeline.image, "preprocess_jpeg", return_value=(b"jpeg", "image/jpeg")),
        ):
            result = await pipeline.find_videos(b"img")
        self.assertIn("标题栏", result.note)
        self.assertIn("没找到对应稿件", pipeline.format_result(result))

    async def test_extract_clues_falls_back_to_ocr_when_vision_fails(self):
        with (
            patch.object(clues, "_vision_json", AsyncMock(side_effect=ValueError("no vision key"))),
            patch.object(clues.image_ocr, "_ocr_image", AsyncMock(return_value=(f"{BV} 测试标题", "rapidocr"))),
        ):
            got = await clues.extract_clues(b"img")
        self.assertEqual(got.bv, BV)
        self.assertIn("测试标题", got.title)


class HandlerTests(unittest.IsolatedAsyncioTestCase):
    async def run_handler(self, event, *, result=None, error=None, image_error=None, cover=b"cover"):
        matcher = SimpleNamespace(
            send=AsyncMock(),
            finish=AsyncMock(side_effect=FinishedException),
        )
        find = AsyncMock(return_value=result, side_effect=error)
        get_bytes = AsyncMock(return_value=b"img", side_effect=image_error)
        with (
            patch.object(handlers.image, "get_image_bytes", get_bytes),
            patch.object(handlers.pipeline, "find_videos", find),
            patch.object(handlers.bili_parser, "_download_cover", AsyncMock(return_value=cover)),
        ):
            with self.assertRaises(FinishedException):
                await handlers.handle_shot(Mock(), event, matcher)
        return matcher, find, get_bytes

    async def test_missing_image_explains_usage_and_does_not_search(self):
        matcher, find, get_bytes = await self.run_handler(group_event(with_image=False))
        matcher.send.assert_not_awaited()
        find.assert_not_awaited()
        get_bytes.assert_not_awaited()
        text = matcher.finish.await_args.args[0]
        self.assertIn("/搜B站", text)
        self.assertIn("不会自动搜", text)

    async def test_success_sends_waiting_then_cover_and_title(self):
        result = pipeline.ShotResult(hits=[Hit(
            bvid=BV, title="找到了", author="UP",
            url=f"https://www.bilibili.com/video/{BV}",
            cover="https://i0.hdslb.com/bfs/cover.jpg",
            source="B站搜索",
        )])
        matcher, find, _ = await self.run_handler(group_event(), result=result)
        self.assertEqual(matcher.send.await_count, 3)
        self.assertIn("找原视频", matcher.send.await_args_list[0].args[0])
        find.assert_awaited_once()
        msg = matcher.send.await_args_list[1].args[0]
        self.assertIn("找到了", str(msg))
        self.assertTrue(any(seg.type == "reply" for seg in msg))
        self.assertFalse(any(seg.type == "image" for seg in msg))
        self.assertEqual(matcher.send.await_args_list[2].args[0].type, "image")
        matcher.finish.assert_awaited_once_with()

    async def test_quoted_image_is_accepted(self):
        result = pipeline.ShotResult(hits=[Hit(bvid=BV, title="引用图", url=f"https://www.bilibili.com/video/{BV}")])
        matcher, find, get_bytes = await self.run_handler(
            group_event(with_image=False, reply_image=True), result=result, cover=None,
        )
        get_bytes.assert_awaited_once()
        find.assert_awaited_once()
        self.assertEqual(matcher.send.await_count, 2)
        self.assertIn("引用图", str(matcher.send.await_args_list[1].args[0]))
        matcher.finish.assert_awaited_once_with()


if __name__ == "__main__":
    unittest.main()
