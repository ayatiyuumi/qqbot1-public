"""真实异步处理器的去重：并发、不同群、失败与已发内容确认。"""
import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch, AsyncMock
from nonebot.adapters.onebot.v11 import Message, MessageSegment
from nonebot.exception import FinishedException
from src.bot_core import parsed_share as shared


def event(url, group=10):
    return SimpleNamespace(self_id=1, group_id=group, user_id=20, reply=None,
        get_message=lambda: Message(url), get_plaintext=lambda: url)


class IdentityTests(unittest.TestCase):
    def test_identity_requires_the_actual_domain_and_a_complete_identifier(self):
        for host, path in (("douyin.com", "video/100"), ("xiaohongshu.com", "explore/12a"),
                           ("acfun.cn", "v/ac100"), ("goofish.com", "item?id=500"),
                           ("pixiv.net", "artworks/110"), ("xiaoheihe.cn", "bbs?link_id=123")):
            with self.subTest(host=host):
                self.assertNotEqual(shared.canonical_url(f"https://{host}/{path}"),
                                    shared.canonical_url(f"https://other{host}/{path}"))
        self.assertNotEqual(shared.canonical_url("https://www.acfun.cn/v/ac100"),
                            shared.canonical_url("https://www.acfun.cn/v/ac100junk"))

    def test_bare_video_and_trailing_punctuation_have_the_same_initial_identity(self):
        for platform, short, direct in (
            ("bilibili", "BV17x411w7KC", "https://www.bilibili.com/video/BV17x411w7KC"),
            ("bilibili", "av12345", "https://www.bilibili.com/video/av12345"),
            ("youtube", "https://youtu.be/abcdefghijk.", "https://www.youtube.com/watch?v=abcdefghijk"),
            ("github", "https://github.com/User/repo,", "https://github.com/User/repo"),
        ):
            with self.subTest(url=short):
                self.assertEqual(shared.seed_for(event(short), platform), shared.seed_for(event(direct), platform))

    def test_canonical_variants_and_distinct_works(self):
        cases = [("https://twitter.com/user/status/123?s=1", "https://x.com/other/status/123"),
                 ("https://youtu.be/abcdefghijk?si=x", "https://youtube.com/shorts/abcdefghijk"),
                 ("https://t.bilibili.com/123", "https://www.bilibili.com/opus/123"),
                 ("https://bbs.byr.cn/#!article/Food/1", "https://bbs.byr.cn/article/Food/1?p=2"),
                 ("https://github.com/User/Repo.git?utm_source=qq", "https://github.com/user/repo"),
                 ("https://www.goofish.com/item?id=1000000000123", "https://h5.m.goofish.com/item?itemId=1000000000123")]
        for left, right in cases:
            self.assertEqual(shared.canonical_url(left), shared.canonical_url(right))
        self.assertNotEqual(shared.canonical_url("https://www.zhihu.com/question/1"), shared.canonical_url("https://www.zhihu.com/question/1/answer/2"))

    def test_seed_uses_matching_platform_and_decodes_card(self):
        fake = event("https://github.com/a/b https://x.com/a/status/1")
        self.assertEqual(shared.seed_for(fake, "x"), "x:x:1")
        fake.get_message = lambda: Message(MessageSegment.json(json.dumps({"url": "https://x.com/a/status/1"}).replace("/", "\\/")))
        self.assertEqual(shared.seed_for(fake, "x"), "x:x:1")

    def test_bad_media_values_never_become_downloadable_video_or_block_the_preview(self):
        for duration in (0, False, -1, "nan", 10 ** 500):
            data = {"duration": duration, "images": 101, "video_url": "https://example.invalid/" + "x" * 4100}
            result = shared.ParsedShare.from_mapping("youtube", data, "https://youtu.be/abcdefghijk")
            self.assertIsNone(result.duration)
            self.assertEqual(result.images, ())
            self.assertFalse(result.video_url)

    def test_result_limits_invalid_duration_and_cover(self):
        result = shared.ParsedShare.from_mapping("youtube", {"url": "https://youtu.be/abcdefghijk", "duration": "nan",
            "title": "x" * 1000, "images": [f"https://example.com/{i}" for i in range(20)], "cover": "https://example.com/cover"})
        self.assertIsNone(result.duration)
        self.assertEqual(len(result.images), 12)
        self.assertEqual(len(result.title), 500)

    def test_current_link_takes_priority_over_quoted_parse_intent(self):
        fake = event("解析 https://www.bilibili.com/video/BV1234567890")
        fake.reply = SimpleNamespace(message=Message("https://www.bilibili.com/video/BV0987654321"))
        self.assertEqual(shared.seed_for(fake, "bilibili"), "bilibili:bilibili:BV1234567890")

    def test_bili_video_without_playback_url_is_remembered_for_lazy_resolution(self):
        cache = shared.ShareCache()
        scope, owner = ("bot", "group", "1"), object()
        result = shared.ParsedShare.from_mapping("bilibili", {"link": "https://www.bilibili.com/video/BV1234567890"})
        cache.claim(scope, "video", owner)
        cache.finish(scope, owner, True, result)
        self.assertEqual(cache.video(scope), result)


class DedupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.now = [0]
        self.cache = shared.ShareCache(clock=lambda: self.now[0], capacity=3)
        replacement = patch.object(shared, "cache", self.cache)
        replacement.start()
        self.addCleanup(replacement.stop)
        self.calls = []

    async def test_success_is_group_scoped_and_expires(self):
        @shared.deduplicate("x")
        async def handler(event):
            self.calls.append(event.group_id)
            shared.prepare_result("x", {"url": "https://x.com/user/status/1"})
            shared.mark_delivered()
        await handler(event("https://twitter.com/a/status/1"))
        await handler(event("https://x.com/a/status/1"))
        await handler(event("https://x.com/a/status/1", 11))
        self.now[0] = 601
        await handler(event("https://x.com/a/status/1"))
        self.assertEqual(self.calls, [10, 11, 10])
        self.assertEqual(self.cache.active, {})

    async def test_failed_send_releases_claim_for_retry(self):
        @shared.deduplicate("x")
        async def handler(event):
            self.calls.append(1)
            shared.prepare_result("x", {"url": "https://x.com/a/status/1"})
            raise RuntimeError("send failed")
        for _ in range(2):
            with self.assertRaises(RuntimeError):
                await handler(event("https://x.com/a/status/1"))
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.cache.active, {})
        self.assertEqual(self.cache.done, {})

    async def test_concurrent_duplicates_do_not_run_twice(self):
        started, proceed = asyncio.Event(), asyncio.Event()
        @shared.deduplicate("x")
        async def handler(event):
            self.calls.append(1)
            started.set()
            await proceed.wait()
            shared.mark_delivered()
        worker = asyncio.create_task(handler(event("https://x.com/a/status/1")))
        await started.wait()
        await handler(event("https://x.com/a/status/1"))
        proceed.set()
        await worker
        self.assertEqual(len(self.calls), 1)

    async def test_finish_confirms_only_after_successful_send_and_video_is_scoped(self):
        async def finish():
            raise FinishedException()
        matcher = SimpleNamespace(send=AsyncMock(), finish=finish)
        @shared.deduplicate("douyin")
        async def handler(event):
            shared.prepare_result("douyin", {"url": "https://www.douyin.com/video/1", "video_url": "https://cdn.example/video"})
            await shared.finish_result(matcher, "content")
        with self.assertRaises(FinishedException):
            await handler(event("https://www.douyin.com/video/1"))
        await handler(event("https://www.douyin.com/video/1"))
        matcher.send.assert_awaited_once()
        self.assertIsNotNone(self.cache.video(shared.scope_for(event("", 10))))
        self.assertIsNone(self.cache.video(shared.scope_for(event("", 11))))
        self.now[0] = 1801
        self.assertIsNone(self.cache.video(shared.scope_for(event("", 10))))

    async def test_rejected_quote_falls_back_to_plain_text(self):
        async def finish():
            raise FinishedException()

        calls = []

        async def send(message, **kwargs):
            calls.append(message)
            if len(calls) == 1:
                failed = RuntimeError("send failed")
                failed.info = {"retcode": 1200, "wording": "EventChecker Failed"}
                raise failed

        matcher = SimpleNamespace(send=send, finish=finish)
        quoted = Message([
            MessageSegment.reply(9),
            MessageSegment.text("标题\nhttps://x.com/a/status/1"),
        ])

        @shared.deduplicate("x")
        async def handler(event):
            shared.prepare_result("x", {"url": "https://x.com/a/status/1", "title": "标题"})
            await shared.finish_result(matcher, quoted)

        with self.assertRaises(FinishedException):
            await handler(event("https://x.com/a/status/1"))
        await handler(event("https://x.com/a/status/1"))
        self.assertEqual(calls, [quoted, "标题\nhttps://x.com/a/status/1"])

    async def test_screenshot_failure_still_confirms_the_text(self):
        async def finish():
            raise FinishedException()

        calls = []

        async def send(message, **kwargs):
            calls.append(message)
            if len(calls) > 1:
                raise OSError("synthetic image failure")

        matcher = SimpleNamespace(send=send, finish=finish)

        @shared.deduplicate("github")
        async def handler(event):
            shared.prepare_result("github", {"url": "https://github.com/a/b", "title": "a/b"})
            await shared.finish_text_and_image(matcher, "说明", b"png-bytes")

        with self.assertRaises(FinishedException):
            await handler(event("https://github.com/a/b"))
        await handler(event("https://github.com/a/b"))
        self.assertEqual(calls[0], "说明")
        self.assertEqual(calls[1].type, "image")
        self.assertEqual(len(calls), 2)

    async def test_cancelled_parse_releases_claim(self):
        @shared.deduplicate("x")
        async def handler(event):
            raise asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await handler(event("https://x.com/a/status/1"))
        self.assertEqual(self.cache.active, {})
