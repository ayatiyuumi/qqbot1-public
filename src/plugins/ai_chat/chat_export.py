# -*- coding: utf-8 -*-
"""Hidden private export of chat history + images (owner / admin only).

Owner trigger (do NOT put in /help or /cmd):
  /_xport
  alias: 抽档

Private chat only. Examples:
  /_xport                     -> short session list
  /_xport group_20001     -> export that group session
  /_xport 20001           -> same (group id)
  /_xport g 20001 40      -> last 40 messages
  /_xport 10001          -> private peer session id
"""

from __future__ import annotations

import asyncio
import json
import re
import zipfile
from tempfile import TemporaryDirectory
from uuid import uuid4
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any

from nonebot import get_driver, on_command
from nonebot.adapters.onebot.v11 import Bot, Message, MessageEvent, PrivateMessageEvent
from nonebot.log import logger
from nonebot.matcher import Matcher
from nonebot.params import CommandArg
from nonebot.rule import Rule

from src.admin_console import has_admin_role
from src.bot_core.qq_ids import parse_qq_number

from . import config, db as _db

BEIJING = timezone(timedelta(hours=8))

# Obscure command name; keep out of public help menus.
_CMD = "_xport"
_ALIASES = {"抽档"}


def _is_export_admin(user_id: object) -> bool:
    if has_admin_role(user_id, "ai_memory"):
        return True
    try:
        supers = {str(x) for x in (get_driver().config.superusers or set())}
    except Exception:
        supers = set()
    return str(user_id) in supers


async def _private_only(event: MessageEvent) -> bool:
    return isinstance(event, PrivateMessageEvent)


def _export_args(raw: str) -> tuple[str, bool, int | None] | None:
    """先校验完整输入，避免把额外参数或无效编号当成要导出的会话。"""
    parts = (raw or "").strip().split()
    if not parts:
        return None
    group = parts[0].casefold() in {"g", "group", "群"}
    if group:
        parts = parts[1:]
    if len(parts) not in (1, 2):
        return None
    target = parts[0]
    if target.startswith("group_"):
        group = True
        target = target.removeprefix("group_")
    number = parse_qq_number(target)
    if number is None:
        return None
    limit = None
    if len(parts) == 2:
        if not (parts[1].isdecimal() and len(parts[1]) <= 16):
            return None
        limit = max(1, min(int(parts[1]), 500))
    return str(number), group, limit


def resolve_session_id(raw: str) -> str | None:
    """按完整会话号查询。未指定类型的数字仍优先匹配群，不依赖最近列表的页数。"""
    parsed = _export_args(raw)
    if not parsed:
        return None
    number, group, _ = parsed
    group_key = "group_" + number
    if group:
        return group_key
    rows = _db.query(_history_db_path(), "SELECT 1 FROM chat_sessions WHERE session_id = ? LIMIT 1",
                     (group_key,))
    return group_key if rows else number


def parse_limit(raw: str, default: int = 80) -> int:
    parsed = _export_args(raw)
    return parsed[2] if parsed and parsed[2] is not None else default


def _history_db_path() -> Path:
    # Shared ai_chat.db (respects AI_CHAT_DB in tests).
    return config._history_db()


def list_session_ids(*, limit: int = 30) -> list[str]:
    rows = _db.query(
        _history_db_path(),
        "SELECT session_id FROM chat_sessions ORDER BY updated DESC, pos DESC LIMIT ?",
        (int(limit),),
    )
    return [str(r["session_id"]) for r in rows]


def load_session_messages(session_id: str, *, limit: int = 80) -> list[dict[str, Any]]:
    """Newest-last list of messages for export."""
    rows = _db.query(
        _history_db_path(),
        "SELECT seq, role, content, user_id, message_id, message_ids "
        "FROM chat_messages WHERE session_id=? ORDER BY seq DESC LIMIT ?",
        (session_id, int(limit)),
    )
    out: list[dict[str, Any]] = []
    for row in reversed(list(rows)):
        ids_raw = row["message_ids"]
        extra_ids: list[str] = []
        if ids_raw:
            try:
                parsed = json.loads(ids_raw)
                if isinstance(parsed, list):
                    extra_ids = [str(x) for x in parsed if str(x).strip()]
            except Exception:
                extra_ids = []
        mid = row["message_id"]
        out.append(
            {
                "seq": int(row["seq"]),
                "role": str(row["role"] or ""),
                "content": str(row["content"] or ""),
                "user_id": None if row["user_id"] is None else str(row["user_id"]),
                "message_id": None if mid is None else str(mid),
                "message_ids": extra_ids,
            }
        )
    return out


def format_chat_text(session_id: str, messages: list[dict[str, Any]]) -> str:
    lines = [
        f"session={session_id}",
        f"exported_at={datetime.now(BEIJING).isoformat()}",
        f"count={len(messages)}",
        "",
    ]
    for m in messages:
        uid = m.get("user_id") or "-"
        mid = m.get("message_id") or "-"
        role = m.get("role") or "?"
        body = (m.get("content") or "").replace("\r\n", "\n")
        lines.append(f"[{m.get('seq')}] {role} uid={uid} mid={mid}")
        lines.append(body)
        lines.append("")
    return "\n".join(lines)


def _message_id_pool(messages: list[dict[str, Any]]) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for m in messages:
        ids = list(m.get("message_ids") or [])
        mid = m.get("message_id")
        if mid:
            ids = [str(mid)] + ids
        for item in ids:
            s = str(item).strip()
            if not s or s in seen:
                continue
            seen.add(s)
            ordered.append(s)
    return ordered


def _segments_from_get_msg(raw: Any) -> list[Any]:
    if raw is None:
        return []
    if isinstance(raw, Message):
        return list(raw)
    if isinstance(raw, list):
        return list(raw)
    if isinstance(raw, dict):
        # OneBot get_msg often: {message: [...]} or {message: "cq..."}
        msg = raw.get("message")
        if msg is None:
            return []
        return _segments_from_get_msg(msg)
    try:
        return list(Message(str(raw)))
    except Exception:
        return []


def _image_seg_data(seg: Any) -> dict | None:
    if isinstance(seg, dict):
        typ = seg.get("type")
        data = seg.get("data") or {}
        if typ == "image" and isinstance(data, dict):
            return data
        return None
    typ = getattr(seg, "type", None)
    data = getattr(seg, "data", None) or {}
    if typ == "image" and isinstance(data, dict):
        return dict(data)
    return None


async def _fetch_msg_payload(bot: Bot, message_id: str) -> Any | None:
    # Try antirecall in-memory cache first (no network).
    try:
        from src.plugins import antirecall as _ar  # type: ignore

        cache_get = getattr(_ar, "_cache_get", None)
        if callable(cache_get):
            try:
                cached = cache_get(int(message_id))
            except Exception:
                cached = None
            if isinstance(cached, dict) and cached.get("message") is not None:
                return cached.get("message")
    except Exception:
        pass

    try:
        resp = await asyncio.wait_for(
            bot.call_api("get_msg", message_id=int(message_id)),
            timeout=8.0,
        )
        return resp
    except Exception as exc:
        logger.debug(f"[xport] get_msg {message_id} failed: {exc!r}")
        return None


async def collect_images(
    bot: Bot,
    messages: list[dict[str, Any]],
    dest_dir: Path,
) -> list[dict[str, str]]:
    """Download images referenced by stored message ids. Returns manifest rows."""
    from . import vision

    dest_dir.mkdir(parents=True, exist_ok=True)
    manifest: list[dict[str, str]] = []
    index = 0
    for mid in _message_id_pool(messages):
        payload = await _fetch_msg_payload(bot, mid)
        if payload is None:
            continue
        segs = _segments_from_get_msg(payload)
        for seg in segs:
            data = _image_seg_data(seg)
            if not data:
                continue
            try:
                blob = await vision._get_image_bytes(bot, {"type": "image", "data": data})
            except Exception as exc:
                logger.debug(f"[xport] image download skip mid={mid}: {exc!r}")
                continue
            if not blob:
                continue
            index += 1
            # sniff extension
            ext = ".bin"
            if blob[:3] == b"\xff\xd8\xff":
                ext = ".jpg"
            elif blob[:8] == b"\x89PNG\r\n\x1a\n":
                ext = ".png"
            elif blob[:4] == b"GIF8":
                ext = ".gif"
            elif blob[:4] == b"RIFF" and blob[8:12] == b"WEBP":
                ext = ".webp"
            name = f"img_{index:03d}_{mid}{ext}"
            path = dest_dir / name
            path.write_bytes(blob)
            manifest.append(
                {
                    "message_id": mid,
                    "file": name,
                    "url": str(data.get("url") or ""),
                    "source_file": str(data.get("file") or "")[:200],
                }
            )
    return manifest


def export_dir() -> Path:
    path = Path.cwd() / "data" / "chat_export"
    path.mkdir(parents=True, exist_ok=True)
    return path


def build_zip(
    session_id: str,
    messages: list[dict[str, Any]],
    images_dir: Path,
    manifest: list[dict[str, str]],
) -> Path:
    stamp = datetime.now(BEIJING).strftime("%Y%m%d_%H%M%S")
    safe = re.sub(r"[^\w\-.]+", "_", session_id)[:80] or "session"
    zip_path = export_dir() / f"xport_{safe}_{stamp}_{uuid4().hex[:12]}.zip"
    chat_text = format_chat_text(session_id, messages)
    with zipfile.ZipFile(zip_path, "x", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("chat.txt", chat_text.encode("utf-8"))
        zf.writestr(
            "images.json",
            json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"),
        )
        for row in manifest:
            fname = row.get("file") or ""
            src = images_dir / fname
            if src.is_file():
                zf.write(src, arcname=f"images/{fname}")
    return zip_path


async def upload_private_zip(bot: Bot, user_id: object, zip_path: Path) -> None:
    await bot.call_api(
        "upload_private_file",
        user_id=int(user_id),
        file=zip_path.resolve().as_posix(),
        name=zip_path.name,
        _timeout=60,
    )


xport_cmd = on_command(
    _CMD,
    aliases=_ALIASES,
    rule=Rule(_private_only),
    priority=5,
    block=True,
)


@xport_cmd.handle()
async def handle_xport(
    event: MessageEvent,
    bot: Bot,
    matcher: Matcher,
    args: Message = CommandArg(),
) -> None:
    # Group events never reach here (private rule). Non-admin: short shrug.
    if not _is_export_admin(event.user_id):
        await matcher.finish("嗯")

    raw = args.extract_plain_text().strip()
    if not raw:
        ids = list_session_ids(limit=20)
        if not ids:
            await matcher.finish("空")
        # Keep it plain; no banner.
        await matcher.finish("\n".join(ids))

    session_id = resolve_session_id(raw)
    if not session_id:
        await matcher.finish("嗯")

    limit = parse_limit(raw)
    messages = load_session_messages(session_id, limit=limit)
    if not messages:
        await matcher.finish("空")

    # 每个请求分配独立临时目录，避免同一秒导出同一会话时互相覆盖图片或压缩包。
    try:
        with TemporaryDirectory(prefix="_tmp_", dir=export_dir(), ignore_cleanup_errors=True) as folder:
            images_dir = Path(folder) / "images"
            manifest = await collect_images(bot, messages, images_dir)
            zip_path = build_zip(session_id, messages, images_dir, manifest)
            await upload_private_zip(bot, event.user_id, zip_path)
    except Exception as exc:
        logger.warning(f"[xport] failed: {type(exc).__name__}")
        await matcher.finish("没成")
        return
    await matcher.finish("好")
