"""表情包改标页鉴权与改标接口；不挂真实 HTTP 端口。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import nonebot
from nonebot.adapters.onebot.v11 import Adapter

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.ai_chat import contextual_sticker as cs, sticker_audit


class StickerAuditTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        bank = Path(self.tmpdir.name) / "bank"
        cs.reset_for_tests(bank_dir=bank)
        cs._IMAGES_DIR.mkdir(parents=True, exist_ok=True)
        path = cs._IMAGES_DIR / "abc.png"
        path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
        cs._index["items"] = [{
            "id": "abc",
            "hash": "abc",
            "filename": "abc.png",
            "name": "旧名",
            "caption": "画面",
            "text": "图上",
            "scene": "场景",
            "tags": ["标签"],
        }]
        cs._index_loaded = True
        cs._save_index()

    async def asyncTearDown(self) -> None:
        cs.reset_for_tests(bank_dir=Path(self.tmpdir.name) / "gone")
        self.tmpdir.cleanup()

    async def _get(self, path, *, token="", client="127.0.0.1", host="localhost", headers=None):
        app = sticker_audit.create_audit_app(token=token)
        transport = httpx.ASGITransport(app=app, client=(client, 12345))
        async with httpx.AsyncClient(transport=transport, base_url=f"http://{host}") as connection:
            return await connection.get(path, headers=headers or {})

    async def _post(self, path, *, json=None, token=""):
        app = sticker_audit.create_audit_app(token=token)
        transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 12345))
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as connection:
            return await connection.post(
                path,
                headers={"content-type": "application/json", "x-sticker-audit": "1"},
                json=json if json is not None else {},
            )

    async def test_local_list_and_patch(self) -> None:
        listed = await self._get("/api/stickers")
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(listed.json()["items"][0]["id"], "abc")
        app = sticker_audit.create_audit_app(token="")
        transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 12345))
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as connection:
            resp = await connection.post(
                "/api/stickers/abc",
                headers={"content-type": "application/json", "x-sticker-audit": "1"},
                json={"name": "新名", "disabled": True},
            )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["name"], "新名")
        self.assertTrue(resp.json()["disabled"])

    async def test_token_required_when_configured(self) -> None:
        denied = await self._get("/api/stickers", token="secret")
        self.assertEqual(denied.status_code, 401)
        allowed = await self._get(
            "/api/stickers", token="secret",
            headers={"Authorization": "Bearer secret"},
        )
        self.assertEqual(allowed.status_code, 200)

    async def test_list_includes_stats_and_incomplete(self) -> None:
        cs._items().append({
            "id": "blank",
            "hash": "blank",
            "filename": "missing.png",
            "caption": "",
            "text": "",
            "scene": "聊天表情",
            "tags": [],
        })
        cs._save_index()
        listed = await self._get("/api/stickers")
        self.assertEqual(listed.status_code, 200)
        body = listed.json()
        self.assertEqual(body["stats"], {"total": 2, "incomplete": 1, "disabled": 0})
        by_id = {row["id"]: row for row in body["items"]}
        self.assertFalse(by_id["abc"]["incomplete"])
        self.assertTrue(by_id["blank"]["incomplete"])

    async def test_backfill_one_and_endpoint(self) -> None:
        annotated = ("橘猫捂耳", ["拒绝"], "橘猫双手捂耳", "我不听")
        with patch.object(cs, "_annotate_bytes", new_callable=AsyncMock, return_value=annotated):
            row = await cs.backfill_one("abc")
            self.assertIsNotNone(row)
            self.assertEqual(row["caption"], "橘猫双手捂耳")
            self.assertEqual(row["text"], "我不听")
            self.assertFalse(row["incomplete"])
            self.assertEqual(row["annotate_tries"], 0)
            resp = await self._post("/api/stickers/abc/backfill")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["caption"], "橘猫双手捂耳")
        missing = await cs.backfill_one("nope")
        self.assertIsNone(missing)
        not_found = await self._post("/api/stickers/nope/backfill")
        self.assertEqual(not_found.status_code, 404)

    async def test_backfill_one_counts_failed_tries(self) -> None:
        blank = ("聊天表情", [], "", "")
        with patch.object(cs, "_annotate_bytes", new_callable=AsyncMock, return_value=blank):
            row = await cs.backfill_one("abc")
        self.assertTrue(row["incomplete"])
        self.assertEqual(row["annotate_tries"], 1)
        self.assertEqual(row["caption"], "聊天表情")

    def _add_blank(self, item_id: str, *, disabled: bool = False, with_image: bool = True) -> None:
        if with_image:
            path = cs._IMAGES_DIR / f"{item_id}.png"
            path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
        cs._items().append({
            "id": item_id,
            "hash": item_id,
            "filename": f"{item_id}.png",
            "caption": "聊天表情",
            "text": "",
            "scene": "聊天表情",
            "tags": [],
            "disabled": disabled,
        })
        cs._save_index()

    async def test_backfill_batch_picks_incomplete_and_caps(self) -> None:
        self._add_blank("b1")
        self._add_blank("b2")
        self._add_blank("b3")
        self._add_blank("off", disabled=True)
        self._add_blank("ghost", with_image=False)
        annotated = ("橘猫捂耳", ["拒绝"], "橘猫双手捂耳", "我不听")
        with patch.object(cs, "_annotate_bytes", new_callable=AsyncMock, return_value=annotated) as mocked:
            picked = cs._backfill_candidates(ids=None, limit=2)
            self.assertEqual(picked, ["b1", "b2"])
            result = await cs.backfill_batch(limit=2)
        self.assertFalse(result["busy"])
        self.assertEqual([row["id"] for row in result["items"]], ["b1", "b2"])
        self.assertEqual(result["remaining"], 1)
        self.assertEqual(mocked.await_count, 2)
        self.assertFalse(result["items"][0]["incomplete"])
        empty = await cs.backfill_batch(ids=[], limit=5)
        self.assertEqual(empty["items"], [])
        specified = cs._backfill_candidates(ids=["b3", "nope", "b3", "abc"], limit=5)
        self.assertEqual(specified, ["b3", "nope", "abc"])

    async def test_backfill_batch_endpoint_and_busy(self) -> None:
        self._add_blank("b1")
        annotated = ("橘猫捂耳", ["拒绝"], "橘猫双手捂耳", "我不听")
        with patch.object(cs, "_annotate_bytes", new_callable=AsyncMock, return_value=annotated):
            resp = await self._post("/api/stickers/backfill-batch", json={"ids": ["b1", "nope"]})
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual([row["id"] for row in body["items"]], ["b1"])
        self.assertEqual(body["skipped"], ["nope"])
        self.assertFalse(body["busy"])
        auto = await self._post("/api/stickers/backfill-batch", json={})
        self.assertEqual(auto.status_code, 200)
        self.assertEqual(auto.json()["items"], [])
        cs._batch_busy = True
        busy = await self._post("/api/stickers/backfill-batch", json={"ids": ["abc"]})
        self.assertEqual(busy.status_code, 429)
        cs._batch_busy = False
