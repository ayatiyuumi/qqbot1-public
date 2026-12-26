"""聊天图片只缓存取图引用，核对私聊隔离、群聊筛选和回溯时限。"""

import tempfile
import unittest
from collections import OrderedDict, deque
from pathlib import Path
from unittest.mock import patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, GroupMessageEvent, Message, MessageSegment, PrivateMessageEvent


def setUpModule():
    global context
    folder = unittest.enterModuleContext(tempfile.TemporaryDirectory())
    db = Path(folder) / "ai_chat.db"
    unittest.enterModuleContext(patch.dict("os.environ", {"AI_CHAT_DB": str(db)}))
    try:
        nonebot.get_driver()
    except ValueError:
        nonebot.init(_env_file=None)
        nonebot.get_driver().register_adapter(Adapter)
    from src.bot_core import sqlite_store
    unittest.enterModuleContext(patch.object(sqlite_store, "DEFAULT_DB", db))
    unittest.addModuleCleanup(sqlite_store.close_all)
    exists = Path.exists
    with (
        patch("src.command_registry._load_commands", return_value={}),
        patch.object(Path, "exists", lambda p: p.name not in {"models.json", "chat_history.json"} and exists(p)),
    ):
        from src.plugins.ai_chat import group_context as context


def private_event(*images, user=11, bot=99, mid=1):
    return PrivateMessageEvent.model_construct(
        user_id=user, self_id=bot, message_id=mid,
        message=Message([MessageSegment("image", data) for data in images]),
    )


def group_photo(mid, *refs, timestamp=100.0):
    return {
        "message_id": mid, "timestamp": timestamp, "name": "小李",
        "image": "图片", "image_refs": list(refs),
    }


class ContextImageTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.multiple(context, _private_images=OrderedDict(), _group_buffer={}))
        self.enterContext(patch.multiple(context.config, RECENT_IMAGE_LOOKBACK_SECONDS=60,
                                         GROUP_CONTEXT_MAX_AGE_SECONDS=3600))
        self.fold = self.enterContext(patch.object(context.group_diary, "fold_entries"))
        self.clock = self.enterContext(patch("time.time", return_value=100.0))

    def test_inline_image_data_is_not_a_reusable_file_or_url(self):
        url = "https://example.test/photo"
        for inline in ("base64://YWJj", "data:image/png;base64,YWJj"):
            with self.subTest(inline=inline):
                event = private_event(
                    {"file": inline, "url": url},
                    {"file": "photo.jpg", "url": inline},
                    {"url": inline},
                    {"file": inline},
                )
                refs = context.image_refs_of(event)
                self.assertEqual([(r["file"], r["url"]) for r in refs], [("", url), ("photo.jpg", "")])
                context.remember_private_image(event)
                self.assertNotIn(inline, str(context.private_image_targets(event)))

    def test_private_replacements_are_local_to_the_bot_and_peer(self):
        events = [
            private_event({"file": "a.jpg"}, user=11, bot=99, mid=1),
            private_event({"file": "b.jpg"}, user=11, bot=98, mid=2),
            private_event({"file": "c.jpg"}, user=12, bot=99, mid=3),
        ]
        for event in events:
            context.remember_private_image(event)
        context.remember_private_image(private_event({"file": "new.jpg"}, mid=4))
        context.remember_private_image(private_event({"url": "base64://YWJj"}, mid=5))
        context.remember_private_image(private_event({"file": "self.jpg"}, user=99, mid=6))
        self.assertEqual([context.private_image_targets(e)[0]["message_id"] for e in events], [4, 2, 3])
        self.assertEqual(context.private_image_targets(private_event(user=99)), [])

    def test_private_target_returns_copies_of_up_to_three_refs(self):
        event = private_event(*({"file": f"{n}.jpg"} for n in range(5)))
        context.remember_private_image(event)
        first = context.private_image_targets(event)[0]
        first["segs"][0]["data"]["file"] = "edited.jpg"
        first["segs"].pop()
        second = context.private_image_targets(event)[0]
        self.assertEqual([seg["data"]["file"] for seg in second["segs"]], ["0.jpg", "1.jpg", "2.jpg"])

    def test_private_capacity_keeps_a_recently_replaced_session(self):
        for user in range(1000, 1128):
            context.remember_private_image(private_event({"file": "old.jpg"}, user=user))
        context.remember_private_image(private_event({"file": "refreshed.jpg"}, user=1000, mid=2))
        context.remember_private_image(private_event({"file": "last.jpg"}, user=1128, mid=3))
        self.assertEqual(len(context._private_images), 128)
        self.assertEqual(context.private_image_targets(private_event(user=1001)), [])
        for user, mid in ((1000, 2), (1128, 3)):
            self.assertEqual(context.private_image_targets(private_event(user=user))[0]["message_id"], mid)

    def test_private_window_includes_boundary_then_expires_without_revival(self):
        event = private_event({"file": "a.jpg"})
        context.remember_private_image(event)
        self.assertTrue(context.private_image_targets(event, now=160.0))
        self.assertEqual(context.private_image_targets(event, now=160.01), [])
        self.assertEqual(context.private_image_targets(event, now=160.0), [])
        with patch.object(context.config, "RECENT_IMAGE_LOOKBACK_SECONDS", 0):
            context.remember_private_image(event)
        self.assertEqual(context.private_image_targets(event), [])

    def test_group_honors_explicit_clock_for_pruning_and_image_lookback(self):
        # 服务器时钟已过去一小时，显式传入的查询时间仍落在图片回溯窗口内。
        self.clock.return_value = 8000.0
        context._group_buffer[7] = deque([group_photo(1, {"file": "photo.jpg"})])
        self.assertTrue(context.recent_image_targets(7, now=160.0))
        self.assertEqual(context.recent_image_targets(7, now=160.01), [])
        self.fold.assert_not_called()
        self.assertEqual(context.recent_image_targets(7, now=3700.01), [])
        self.fold.assert_called_once()

    def test_group_filters_stickers_within_one_message_and_skips_sticker_only_tail(self):
        url = "https://example.test/second"
        context._group_buffer[7] = deque([
            group_photo(1, {"file": "old.jpg"}),
            group_photo(2, {"file": "first.jpg"}, {"file": "face.jpg", "asface": "yes"},
                        {"file": "face2.jpg", "sub_type": "1"}, {"url": url}),
            group_photo(3, {"file": "face3.jpg", "asface": "true"}),
        ])
        targets = context.recent_image_targets(7)
        self.assertEqual([t["message_id"] for t in targets], [2])
        self.assertEqual([s["data"] for s in targets[0]["segs"]],
                         [{"file": "first.jpg", "url": ""}, {"file": "", "url": url}])

    def test_description_updates_only_the_matching_group_and_message(self):
        for gid in (7, 8):
            context._group_buffer[gid] = deque([
                group_photo(1, {"file": "old.jpg"}), group_photo(2, {"file": "new.jpg"}),
            ])
        context.update_image_description(private_event(mid=2), "私聊内容")
        context.remember_image_description(7, "2", "")
        self.assertEqual(context.recent_image_targets(7)[0]["message_id"], 2)
        event = GroupMessageEvent.model_construct(group_id=7, message_id=2)
        context.update_image_description(event, "小猫坐在窗边")
        self.assertEqual(context._group_buffer[7][-1]["image"], "小猫坐在窗边")
        self.assertEqual(context.recent_image_targets(7)[0]["message_id"], 1)
        self.assertEqual(context.recent_image_targets(8)[0]["message_id"], 2)
