"""表情包改标网页：列出画面/OCR/场景/标签，可改标、禁用或再标一次。

挂到机器人 FastAPI 的 /sticker-audit/。鉴权与 QQ 角色独立：配了
STICKER_AUDIT_TOKEN 时必须带 Bearer；没配则只允许本机直连。
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from nonebot import get_app, get_driver
from pydantic import BaseModel, ConfigDict, Field

from src.bot_core.private_web import PageAccess, private_api

from . import contextual_sticker as cs


_LOG = logging.getLogger(__name__)
_STATIC = Path(__file__).resolve().parent / "sticker_audit_static"
_mounted = False


class StickerPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, max_length=24)
    caption: str | None = Field(default=None, max_length=120)
    text: str | None = Field(default=None, max_length=120)
    scene: str | None = Field(default=None, max_length=120)
    tags: list[str] | None = None
    disabled: bool | None = None


class BackfillBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ids: list[str] | None = None
    limit: int | None = Field(default=None, ge=1, le=5)


def _token() -> str:
    env = os.getenv("STICKER_AUDIT_TOKEN", "").strip()
    if env:
        return env
    try:
        return str(getattr(get_driver().config, "sticker_audit_token", "") or "").strip()
    except Exception:
        return ""


_ACCESS = PageAccess(
    post_header="x-sticker-audit", token_setting="STICKER_AUDIT_TOKEN",
    origin_error="请从改标页自身访问接口。", cross_site_error="不允许跨站读取表情包。",
    json_error="只接受 JSON。", post_error="请通过改标页提交。",
    token_error="请输入正确的访问令牌。",
)


def create_audit_app(*, token: str = "") -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    api = private_api(app, _ACCESS, token=token)

    @app.get("/")
    async def index():
        page = _STATIC / "index.html"
        if not page.is_file():
            raise HTTPException(404, "改标页文件缺失。")
        return FileResponse(page, media_type="text/html; charset=utf-8")

    @api.get("/stickers")
    async def list_stickers():
        records = cs.list_sticker_records()
        return {"items": records, "stats": cs.sticker_audit_stats(records)}

    @api.post("/stickers/backfill-batch")
    async def backfill_batch(body: BackfillBatch):
        result = await cs.backfill_batch(ids=body.ids, limit=body.limit or cs.BACKFILL_BATCH_MAX)
        if result.get("busy"):
            raise HTTPException(429, "已有一批在补标，稍后再试。")
        return result

    @api.get("/stickers/{item_id}/image")
    async def sticker_image(item_id: str):
        cs._load_index()
        item = cs._find_by_id(item_id)
        if item is None:
            raise HTTPException(404, "没有这张表情包。")
        path = cs._image_path(item)
        if path is None:
            raise HTTPException(404, "图片文件不存在。")
        return FileResponse(path)

    @api.post("/stickers/{item_id}")
    async def patch_sticker(item_id: str, body: StickerPatch):
        fields: dict = {}
        data = body.model_dump(exclude_unset=True)
        if "disabled" in data:
            updated = cs.set_sticker_disabled(item_id, bool(data.pop("disabled")))
            if updated is None:
                raise HTTPException(404, "没有这张表情包。")
        if data:
            if "tags" in data and data["tags"] is not None:
                data["tags"] = [str(t).strip() for t in data["tags"] if str(t).strip()][:8]
            fields.update({k: v for k, v in data.items() if v is not None or k == "tags"})
        if fields:
            updated = cs.correct_sticker(item_id, fields)
            if updated is None:
                raise HTTPException(404, "没有这张表情包。")
        records = {row["id"]: row for row in cs.list_sticker_records()}
        row = records.get(item_id)
        if row is None:
            raise HTTPException(404, "没有这张表情包。")
        return row

    @api.post("/stickers/{item_id}/backfill")
    async def backfill_sticker(item_id: str):
        row = await cs.backfill_one(item_id)
        if row is None:
            raise HTTPException(404, "没有这张表情包。")
        return row

    app.include_router(api)
    if _STATIC.is_dir():
        app.mount("/static", StaticFiles(directory=_STATIC), name="sticker-audit-static")
    return app


def mount_sticker_audit() -> None:
    global _mounted
    if _mounted:
        return
    try:
        app = get_app()
    except Exception:
        return
    if not isinstance(app, FastAPI):
        return
    try:
        app.mount("/sticker-audit", create_audit_app(token=_token()))
    except Exception as exc:
        _LOG.warning("挂载表情包改标页失败：%s", type(exc).__name__)
        return
    _mounted = True
    _LOG.info("表情包改标页：/sticker-audit/")


try:
    get_driver().on_startup(mount_sticker_audit)
except Exception:
    pass
