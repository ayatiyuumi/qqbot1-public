"""真实 Pillow 渲染和当前群状态格式化；头像、昵称都是离线样例。"""
import importlib
import sys
import types
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch
from PIL import Image

package = types.ModuleType("_steam_features_test")
package.__path__ = [str(Path(__file__).resolve().parents[1] / "src/plugins/steam_monitor")]
sys.modules[package.__name__] = package
cfg = types.ModuleType(package.__name__ + ".config")
cfg._cfg = lambda name, default="": default
api = types.ModuleType(package.__name__ + ".api")
api._get_profile_equipped_cached = AsyncMock(return_value={})
api._download_image = AsyncMock(return_value=None)
sys.modules[cfg.__name__], sys.modules[api.__name__] = cfg, api
card = importlib.import_module(package.__name__ + ".card")
animation = importlib.import_module(package.__name__ + ".animation")
group = importlib.import_module(package.__name__ + ".group_status")


def gif_data(count=2, size=(64, 64)):
    frames = [Image.new("RGB", size, (i % 255, 255 - i % 255, 50)) for i in range(count)]
    stream = BytesIO()
    frames[0].save(stream, format="GIF", save_all=True, append_images=frames[1:],
                   duration=[40 + 10 * (i % 3) for i in range(count)], loop=0)
    return stream.getvalue()


class ProfileCardTests(unittest.IsolatedAsyncioTestCase):
    async def test_badges_keep_downloaded_bytes_out_of_cached_records(self):
        data = {"10": {"icon_urls": ["a", "b"]}, "20": {"icon_urls": ["c"]}}
        with patch.object(api, "_get_profile_game_achievements_cached", AsyncMock(return_value=data), create=True), \
             patch.object(api, "_download_image", AsyncMock(side_effect=[b"A", None, b"C"])):
            view = await card._profile_badges("42", [{"appid": 10}, {"appid": 20}])
        self.assertEqual(data, {"10": {"icon_urls": ["a", "b"]}, "20": {"icon_urls": ["c"]}})
        self.assertEqual(view["10"]["icon_bytes"], [b"A"])
        self.assertEqual(view["10"]["icon_count"], 2)
        self.assertEqual(view["20"]["icon_bytes"], [b"C"])


class GifTests(unittest.TestCase):
    def test_dimensions_animation_and_duration_are_preserved(self):
        result = animation.render_gif(gif_data(), "离线演示", "正在玩", "Counter-Strike 2")
        with Image.open(BytesIO(result)) as image:
            self.assertEqual(image.size, (354, 88))
            self.assertEqual(image.n_frames, 2)
            durations = []
            for i in range(image.n_frames):
                image.seek(i)
                durations.append(image.info["duration"])
            self.assertEqual(durations, [40, 50])

    def test_frame_sampling_keeps_total_duration(self):
        result = animation.render_gif(gif_data(150), "Sample", "正在玩", "Game")
        with Image.open(BytesIO(result)) as image:
            self.assertLessEqual(image.n_frames, 60)
            total = 0
            for i in range(image.n_frames):
                image.seek(i)
                total += image.info["duration"]
            self.assertEqual(total, sum(40 + 10 * (i % 3) for i in range(150)))

    def test_excessive_frames_and_dimensions_are_rejected(self):
        for data in [gif_data(181), gif_data(2, (600, 600))]:
            with self.assertRaises(ValueError):
                animation.render_gif(data, "Test", "正在玩", "Game")


class AnimationFallbackTests(unittest.IsolatedAsyncioTestCase):
    async def test_render_failure_falls_back_to_static(self):
        with patch.object(api, "_get_profile_equipped_cached", AsyncMock(return_value={"animated_avatar_url": "gif"})), \
             patch.object(api, "_download_image", AsyncMock(return_value=b"invalid")), \
             patch.object(card, "_render_notify_card", Mock(return_value=b"png")):
            result = await animation.build_notification("sid", "static", "Nick", "Status", "Game")
        self.assertEqual(result, b"png")

    async def test_disabled_animation_skips_profile_item_request(self):
        with patch.object(cfg, "_cfg", return_value="false"), \
             patch.object(api, "_get_profile_equipped_cached", AsyncMock()) as fetch, \
             patch.object(api, "_download_image", AsyncMock(return_value=None)), \
             patch.object(card, "_render_notify_card", Mock(return_value=b"png")):
            self.assertEqual(await animation.build_notification("sid", "", "Nick", "Status", "Game"), b"png")
            fetch.assert_not_awaited()


class GroupStatusTests(unittest.TestCase):
    def test_other_groups_and_private_bindings_are_excluded(self):
        accounts = group.group_bindings({"1": {"steamid": "a", "group_id": 10},
            "2": {"steamid": "a", "group_id": "10"}, "3": {"steamid": "b", "group_id": 11},
            "4": {"steamid": "c", "group_id": None}}, 10)
        self.assertEqual(accounts, {"a": ["1", "2"]})

    def test_missing_players_are_unknown_and_observed_duration_is_explicit(self):
        rows = group.format_status({"a": ["1"], "b": ["2"]},
            {"a": {"gameid": "730", "gameextrainfo": "CS2", "personaname": "Nick"}},
            {"a": {"gameid": "730", "started_at": 100}}, {"1": "群友"}, now=220)
        self.assertIn("1/2", rows[0])
        self.assertTrue(rows[1].endswith("已观测 2 分钟"))
        self.assertIn("状态未知", rows[2])

    def test_old_game_duration_is_not_reused_for_new_game(self):
        rows = group.format_status({"a": ["1"]}, {"a": {"gameid": "570"}},
                                  {"a": {"gameid": "730", "started_at": 100}}, now=220)
        self.assertNotIn("已观测", rows[1])
