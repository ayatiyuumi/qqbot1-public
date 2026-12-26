"""真实注册 memes，使用临时权限和模板配置，模拟头像下载与绘制。"""

import asyncio
import base64
from contextlib import chdir
from io import BytesIO
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, call, patch

import httpx
import nonebot
from nonebot.message import handle_event
from PIL import Image as DecodedImage
from nonebot.adapters.onebot.v11 import (
    Adapter, Bot, GroupMessageEvent, PokeNotifyEvent, PrivateMessageEvent,
)

from src import command_access, group_settings_access
from src.bot_core import avatar_meme as avatar


def setUpModule():
    # 上游构造模板管理器时会直接写文件，必须先切换工作目录，再加载插件。
    root = Path(unittest.enterModuleContext(tempfile.TemporaryDirectory()))
    unittest.enterModuleContext(chdir(root))
    try:
        nonebot.get_driver()
    except ValueError:
        nonebot.init(
            _env_file=None, driver="~fastapi+~httpx", command_start={"/"}, log_level="WARNING",
            localstore_use_cwd=True, memes_check_resources_on_startup=False,
            sqlalchemy_database_url="sqlite+aiosqlite:///:memory:",
        )
    try:
        nonebot.get_adapter(Adapter)
    except ValueError:
        nonebot.get_driver().register_adapter(Adapter)
    storage = nonebot.require("nonebot_plugin_localstore")
    for name in ("config", "cache", "data"):
        unittest.enterModuleContext(patch.object(storage, f"BASE_{name.upper()}_DIR", root / name))
    if not nonebot.get_plugin("memes"):
        nonebot.load_plugin("src.plugins.memes")
    if not all(nonebot.get_plugin(name) for name in ("memes", "nonebot_plugin_memes")):
        raise RuntimeError("本地 memes 或上游插件未成功注册")
    if not nonebot.get_plugin("poke_back") and not nonebot.load_plugin("src.plugins.poke_back"):
        raise RuntimeError("回戳插件未成功注册")


def event(group=202, uid=101, *, poke=False, account=11):
    args = dict(time=1, self_id=account, user_id=uid)
    if poke:
        return PokeNotifyEvent(**args, post_type="notice", notice_type="notify",
                               sub_type="poke", group_id=group, target_id=account)
    args.update(post_type="message", message_id=1, message="测试", original_message="测试",
                raw_message="测试", font=0, sender={})
    if group is None:
        return PrivateMessageEvent(**args, message_type="private", sub_type="friend")
    return GroupMessageEvent(**args, message_type="group", sub_type="normal", group_id=group)


class AvatarMemeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot = Bot(nonebot.get_adapter(Adapter), "11")
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.groups = self.root / "groups.json"
        self.whitelist = self.root / "whitelist.json"
        self.now = 100
        clock = SimpleNamespace(time=lambda: self.now, monotonic=lambda: self.now)
        for module, key, value in (
            (avatar, "_recent", {}), (avatar, "time", clock),
            (group_settings_access, "_SETTINGS_FILE", self.groups),
            (group_settings_access, "time", clock),
            (command_access, "_WHITELIST_CONFIG", self.whitelist),
            (command_access, "_PLUGINS_DIR", self.root),
        ):
            self.enterContext(patch.object(module, key, value))
        self.requests = []

        def route(request):
            self.requests.append(request.url)
            return httpx.Response(200, content=request.url.params["nk"].encode())

        def client(**kwargs):
            return httpx.AsyncClient(transport=httpx.MockTransport(route), trust_env=False, **kwargs)

        self.enterContext(patch.object(avatar, "httpx", SimpleNamespace(AsyncClient=client)))
        self.render = self.enterContext(patch.object(avatar, "run_blocking", return_value=b"result"))

    def manager(self):
        # 只在独立模板表上模拟 /禁用表情，不能改插件正在使用的表。
        from nonebot_plugin_memes import manager

        local = manager.MemeManager(self.root / "templates.yml")
        self.enterContext(patch.object(manager, "meme_manager", local))
        return local

    def group_settings(self, **values):
        self.groups.write_text(json.dumps({"groups": {"group_202": values}}), encoding="utf-8")

    async def make(self, key="roll", **kwargs):
        return await avatar.make_avatar_meme(self.bot, event(**kwargs), key=key)

    async def test_registered_templates_accept_avatars_without_text(self):
        from nonebot_plugin_memes.manager import meme_manager

        for key in avatar.AVATAR_TEMPLATES:
            with self.subTest(key=key):
                meme = meme_manager.get_meme(key)
                self.assertIsNotNone(meme)
                self.assertIn(meme.info.params.min_images, (1, 2))
                self.assertEqual(meme.info.params.min_texts, 0)
        self.assertEqual(await self.make(), b"result")
        self.assertEqual([str(url) for url in self.requests], ["https://q1.qlogo.cn/g?b=qq&nk=101&s=640"])
        self.render.assert_awaited_once()

    async def test_two_avatars_in_bot_then_user_order(self):
        import meme_generator

        with patch.object(meme_generator, "Image", side_effect=lambda name, data: data) as image:
            self.assertEqual(await self.make("rub", poke=True), b"result")
        self.assertEqual(image.call_args_list, [call("", b"11"), call("", b"101")])
        self.assertEqual(self.render.await_args.args[1:], ([b"11", b"101"], [], {}))

    @unittest.skipUnless((Path.home() / ".meme_generator/resources/images/petpet/0.png").is_file(),
                         "没有本地摸头素材，离线测试不下载")
    async def test_poke_dispatch_to_real_gif_in_memory(self):
        """模拟 1 像素测试头像，实际调用本机摸头模板，检查 OneBot 收到的 GIF。"""
        from src.bot_core.workload import run_blocking
        from src.plugins import poke_back

        sample = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
        )
        with (patch.object(avatar, "run_blocking", run_blocking),
              patch.object(avatar, "_avatars", AsyncMock(return_value=[sample])),
              patch.object(poke_back, "_last_poke", {}),
              patch.dict(avatar.AVATAR_TEMPLATES, {"petpet": "摸头"}, clear=True),
              patch.object(Adapter, "_call_api", AsyncMock(return_value={"message_id": 1})) as api):
            await handle_event(self.bot, event(poke=True))
        self.assertEqual([c.args[1] for c in api.await_args_list], ["send_poke", "send_group_msg"])
        message = api.await_args.kwargs["message"]
        raw = base64.b64decode(message[0].data["file"].removeprefix("base64://"))
        with DecodedImage.open(BytesIO(raw)) as image:
            self.assertEqual(image.format, "GIF")
            self.assertGreater(image.n_frames, 1)

    async def test_competing_requests_reserve_before_download_and_expire_at_30s(self):
        results = await asyncio.gather(*(self.make() for _ in range(5)))
        self.assertEqual(results.count(b"result"), 1)
        self.assertEqual(len(self.requests), 1)
        self.now += 29
        self.assertIsNone(await self.make("petpet"))
        self.now += 1
        self.assertEqual(await self.make(), b"result")
        self.assertEqual(len(self.requests), 2)

    async def test_cooldown_separates_account_user_group_private_and_trigger(self):
        for options in ({}, {"poke": True}, {"group": None}, {"group": None, "poke": True},
                        {"group": 303}, {"uid": 102}):
            self.assertEqual(await self.make(**options), b"result")
            self.assertIsNone(await self.make(**options))
        self.bot = Bot(nonebot.get_adapter(Adapter), "12")
        self.assertEqual(await self.make(account=12), b"result")

    async def test_missing_plugin_disabled_directory_and_whitelist_stop_before_download(self):
        with patch.object(avatar, "get_plugin", return_value=None):
            self.assertIsNone(await self.make())
        self.whitelist.write_text('{"memes": ["102"]}', encoding="utf-8")
        self.assertIsNone(await self.make(poke=True))
        self.assertIsNone(await self.make(group=None))
        self.whitelist.write_text("invalid", encoding="utf-8")
        self.assertIsNone(await self.make())
        self.whitelist.write_text("{}", encoding="utf-8")
        disabled = self.root / "_memes"
        disabled.mkdir()
        (disabled / "__init__.py").touch()
        self.assertIsNone(await self.make())
        self.assertFalse(self.requests)

    async def test_quiet_time_and_source_switches_are_group_local(self):
        self.group_settings(quiet_until=101)
        self.assertIsNone(await self.make())
        self.assertIsNone(await self.make(poke=True))
        self.assertEqual(await self.make(group=None), b"result")
        self.now = 101
        self.assertEqual(await self.make(), b"result")
        self.group_settings(disabled_plugins=["memes"])
        self.assertIsNone(await self.make(poke=True))
        self.assertIsNone(await self.make(uid=102))
        self.group_settings(disabled_plugins=["poke_back"])
        self.assertIsNone(await self.make(poke=True))
        self.assertEqual(await self.make(uid=102), b"result")
        self.group_settings(disabled_plugins=["ai_chat"])
        self.assertIsNone(await self.make(uid=103))
        self.assertEqual(await self.make(poke=True), b"result")

    async def test_poke_setting_does_not_disable_chat(self):
        config = nonebot.get_driver().config
        with patch.object(config, "memes_poke_enabled", "false", create=True):
            self.assertIsNone(await self.make(poke=True, group=None))
            self.assertEqual(await self.make(group=None), b"result")
        self.assertEqual(await self.make(poke=True, group=None), b"result")

    async def test_disabled_template_uses_upstream_group_and_private_ids(self):
        manager = self.manager()
        manager.block("QQClient_11_202", "roll")
        manager.block("QQClient_11_101", "petpet")
        self.assertIsNone(await self.make())
        self.assertIsNone(await self.make(uid=102, poke=True))
        self.assertIsNone(await self.make("petpet", group=None, poke=True))
        self.assertFalse(self.requests)
        self.assertEqual(await self.make(group=None), b"result")
        self.assertEqual(await self.make("petpet"), b"result")
        self.assertEqual(await self.make(group=303), b"result")

    async def test_random_selection_excludes_blocked_templates(self):
        manager = self.manager()
        manager.block("QQClient_11_202", "roll")
        with patch.dict(avatar.AVATAR_TEMPLATES, {"roll": "滚", "petpet": "摸"}, clear=True):
            self.assertEqual(await self.make(None, poke=True), b"result")
            self.assertEqual(self.render.await_args.args[0].__self__.key, "petpet")
            manager.block("QQClient_11_202", "petpet")
            self.assertIsNone(await self.make(None, uid=102))
        self.assertEqual(len(self.requests), 1)

    async def test_recheck_permissions_and_template_after_render(self):
        manager = self.manager()

        def block_template(*args):
            manager.block("QQClient_11_202", "roll")
            return b"hidden"

        def disable_group(*args):
            self.group_settings(disabled_plugins=["memes"])
            return b"hidden"

        self.render.side_effect = block_template
        self.assertIsNone(await self.make())
        self.render.side_effect = disable_group
        self.assertIsNone(await self.make("petpet", uid=102))
        self.assertEqual(self.render.await_count, 2)

    async def test_unknown_template_and_invalid_accounts_do_not_download(self):
        self.assertIsNone(await self.make("https://example.invalid"))
        self.assertIsNone(await self.make(uid=0))
        self.assertIsNone(await self.make(uid=11))
        self.bot = Bot(nonebot.get_adapter(Adapter), "not-an-account")
        self.assertIsNone(await self.make())
        self.assertFalse(self.requests)

    async def test_download_error_missing_avatar_and_render_error_are_silent(self):
        with patch.object(avatar, "_avatars", AsyncMock(side_effect=[TimeoutError(), [b"bot", None]])):
            self.assertIsNone(await self.make())
            self.assertIsNone(await self.make("rub", uid=102))
        self.render.assert_not_awaited()
        self.render.side_effect = [RuntimeError("render"), object()]
        self.assertIsNone(await self.make(uid=103))
        self.assertIsNone(await self.make(uid=104))
        self.assertEqual(self.render.await_count, 2)

    async def test_cancellation_is_not_treated_as_empty_result(self):
        self.render.side_effect = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await self.make()
