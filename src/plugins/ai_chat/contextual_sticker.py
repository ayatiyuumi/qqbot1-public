# -*- coding: utf-8 -*-
"""应景图片表情：群/私聊偷图入库 + 视觉写场景 + 模型标记后单独发图。

与 qq_faces 的 set_msg_emoji_like（消息底下小黄脸）无关；这里发的是本地图片消息。
普通图库和本地头像模板分别处理。头像表情无需先向图库添加图片，也不写入图库。

本模块保留旁听注册、图库状态、并发控制和对外入口。判定与标注见 sticker_annotation，
目录和排序见 sticker_catalog、sticker_search，配文与发送见 sticker_wording、sticker_messages。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import random
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from nonebot import on_message
from nonebot.adapters.onebot.v11 import Bot, GroupMessageEvent, MessageEvent, MessageSegment, PrivateMessageEvent
from nonebot.log import logger

from src.bot_core import avatar_meme
from src.bot_core.runtime_settings import stripped_setting

from . import config, sticker_catalog, sticker_messages, sticker_search, sticker_storage, vision
from . import db as _db
from .sticker_annotation import (
    _annotate_bytes, _annotation_blank, _apply_annotation, _judge_sticker, _needs_rich_annotation,
    _needs_stance_rewrite, _not_sticker_style_reason, _tag_list, annotation_state, is_incomplete,
)
from .sticker_catalog import _clip, _derive_short_name, _sticker_doc
from .sticker_messages import _image_segs_from_event, _message_is_sticker_candidate, _scope_key, _sniff_ext
from .sticker_search import _bare_query
from .sticker_wording import (
    STICKER_INSTRUCTION, _COMMANDISH_RE, _fit_wording, infer_sticker_query, looks_like_claimed_send,
    looks_like_image_request, wording_needs_fit,
)

# 其他插件和管理命令仍可从原入口导入这些函数。
from .sticker_annotation import (
    _parse_annotation as _parse_annotation, _sticker_verdict as _sticker_verdict,
    parse_sticker_correction as parse_sticker_correction, stance_is_legacy as stance_is_legacy,
)
from .sticker_catalog import (
    _semantic_doc as _semantic_doc, _unique_names as _unique_names,
    format_sticker_annotation as format_sticker_annotation,
    sticker_fit_brief as sticker_fit_brief,
)
from .sticker_search import (
    _bm25_scores as _bm25_scores, quoted_span as quoted_span, tokenize as tokenize,
)
from .sticker_wording import (
    STICKER_FIT_INSTRUCTION as STICKER_FIT_INSTRUCTION, _GENERIC_STICKER_QUERY as _GENERIC_STICKER_QUERY,
    accept_fitted_reply as accept_fitted_reply,
    scrub_sticker_markers as scrub_sticker_markers, split_sticker_marker as split_sticker_marker,
)

# 路径与内存状态

_BANK_DIR = Path.cwd() / "data" / "contextual_stickers"
_IMAGES_DIR = _BANK_DIR / "images"
_INDEX_FILE = _BANK_DIR / "index.json"  # 旧 JSON 索引，仅用于一次性迁移到 SQLite
_DB_FILE = _db.DEFAULT_DB

_index: dict[str, Any] = {"items": []}
_index_loaded = False
_index_lock = asyncio.Lock()

# 最近用过的 sticker id，避免连发同一张
_recent_ids: list[str] = []
_RECENT_MAX = 12
# 每个群/私聊最近发出的一张，改标时可省略引用
_last_sent_by_scope: dict[str, str] = {}

# 标注并发：偷图后异步写场景，避免堵旁听
_annotate_sem = asyncio.Semaphore(1)

_backfill_task: asyncio.Task[None] | None = None
_stance_rewrite_started = False


def _ensure_dirs() -> None:
    _IMAGES_DIR.mkdir(parents=True, exist_ok=True)


def _load_index() -> bool:
    """完整读入 SQLite 后才能写回。失败时保留未加载状态，下一次访问可重试。"""
    global _index, _index_loaded
    if _index_loaded:
        return True
    _ensure_dirs()
    try:
        _index = {"items": sticker_storage.load_items(_DB_FILE, _INDEX_FILE)}
    except Exception as exc:
        logger.warning(f"[ai-chat/sticker] 读取图库失败，暂停写入：{exc}")
        return False
    _index_loaded = True
    return True


def _save_index() -> None:
    if not _index_loaded:
        return
    _ensure_dirs()
    try:
        sticker_storage.save_items(_DB_FILE, _index["items"])
    except Exception as exc:
        logger.warning(f"[ai-chat/sticker] 写图库数据库失败：{exc}")


def _record_usage(sticker_id: str, scope: str, when: str) -> None:
    sticker_storage.record_usage(_DB_FILE, sticker_id, scope, when)


def sticker_usage_stats() -> dict[str, dict]:
    return sticker_storage.usage_stats(_DB_FILE)


def _enabled(flag: str, default: bool = True) -> bool:
    # NoneBot 会把环境文件里的 false 和 0 解析成布尔值或数字，显式关闭时要保留。
    raw = stripped_setting(flag, "")
    if not raw:
        return bool(getattr(config, flag, default))
    return raw.strip().lower() not in {"0", "false", "no", "off"}


def _float_cfg(name: str, default: float) -> float:
    raw = config._env_setting(name, "")
    if raw:
        try:
            return float(raw)
        except ValueError:
            pass
    return float(getattr(config, name, default))


def _int_cfg(name: str, default: int) -> int:
    raw = config._env_setting(name, "")
    if raw:
        try:
            return int(float(raw))
        except (ValueError, OverflowError):
            pass
    return int(getattr(config, name, default))


# 图库读写

def _items() -> list[dict]:
    return _index["items"] if _load_index() else []


def _find_by_hash(digest: str) -> dict | None:
    for item in _items():
        if isinstance(item, dict) and item.get("hash") == digest:
            return item
    return None


def _image_path(item: dict) -> Path | None:
    name = item.get("filename")
    if not isinstance(name, str) or not name:
        return None
    path = _IMAGES_DIR / name
    return path if path.is_file() else None


def _find_by_id(item_id: str) -> dict | None:
    for item in _items():
        if isinstance(item, dict) and str(item.get("id") or "") == str(item_id):
            return item
    return None


def _gate_path() -> Path:
    return _BANK_DIR / "sticker_gate.json"


def _load_verdicts() -> dict[str, bool]:
    path = _gate_path()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    raw = data.get("verdicts") if isinstance(data, dict) else None
    if not isinstance(raw, dict):
        return {}
    out: dict[str, bool] = {}
    for key, value in raw.items():
        if isinstance(value, bool):
            out[str(key)] = value
    return out


def _remember_verdict(item_id: str, accepted: bool) -> None:
    """记下模型判定。机器人若用内存里的旧列表写回数据库，启动时仍按这份记录清。"""
    verdicts = _load_verdicts()
    verdicts[str(item_id)] = bool(accepted)
    path = _gate_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(
        json.dumps({"verdicts": verdicts}, ensure_ascii=False),
        encoding="utf-8",
    )
    tmp.replace(path)


def format_sticker_usage_report(*, top: int = 5, bottom: int = 5) -> str:
    """列出使用次数最多和最少的表情，同时标明启用状态。"""
    _load_index()
    usage = sticker_usage_stats()
    rows = []
    for it in _items():
        if not isinstance(it, dict) or not it.get("id"):
            continue
        sid = str(it["id"])
        u = usage.get(sid) or {}
        rows.append(
            {
                "id": sid,
                "scene": str(it.get("scene") or it.get("caption") or "")[:20],
                "use_count": int(u.get("use_count") or 0),
                "disabled": bool(it.get("disabled")),
            }
        )
    rows.sort(key=lambda r: (r["use_count"], r["id"]))
    lines = ["【表情包使用】"]
    cold = rows[:bottom]
    hot = list(reversed(rows[-top:])) if rows else []
    lines.append(f"最少用（{len(cold)}）：")
    for r in cold:
        flag = "禁用" if r["disabled"] else "可用"
        lines.append(f"- {r['use_count']}x [{flag}] {r['id'][:8]} {r['scene']}")
    lines.append(f"最常用（{len(hot)}）：")
    for r in hot:
        flag = "禁用" if r["disabled"] else "可用"
        lines.append(f"- {r['use_count']}x [{flag}] {r['id'][:8]} {r['scene']}")
    return "\n".join(lines)


async def _cap_library() -> None:
    """超上限时软禁用冷门图：优先保留近期用过、使用次数高的；不删磁盘文件。"""
    max_n = _int_cfg("STICKER_BANK_MAX", 200)
    items = [i for i in _items() if isinstance(i, dict) and not i.get("disabled") and not i.get("pending")]
    if len(items) <= max_n:
        return
    recent = set(_recent_ids)
    usage = sticker_usage_stats()

    def sort_key(it: dict):
        sid = str(it.get("id") or "")
        u = usage.get(sid) or {}
        # 先停用近期没发、使用次数少且更早收录的图。
        return (
            1 if sid in recent else 0,
            int(u.get("use_count") or 0),
            str(it.get("last_used_at") or it.get("created_at") or ""),
        )

    ranked = sorted(items, key=sort_key)
    overflow = len(ranked) - max_n
    for victim in ranked[:overflow]:
        victim["disabled"] = True
        victim["soft_deleted"] = True
    _save_index()


# 收图（偷表情）

async def _ingest_segment(bot: Bot, event: MessageEvent, seg) -> None:
    if not _enabled("STICKER_COLLECT_ENABLED", True):
        return
    if not getattr(config, "VISION_ENABLED", True):
        return
    # 下载发生在图库锁外。下载完成后再在同一把锁内查重和入库。
    try:
        data = await vision._get_image_bytes(bot, seg)
    except Exception as exc:
        logger.debug(f"[ai-chat/sticker] 取图失败：{exc}")
        return
    if not data or len(data) < 64:
        return
    # 过大（多半是实拍）跳过：> 1.5MB
    if len(data) > 1_500_000:
        return
    digest = hashlib.md5(data).hexdigest()
    async with _index_lock:
        if not _load_index() or _find_by_hash(digest):
            return
        if _load_verdicts().get(digest) is False:
            return

        ext = _sniff_ext(data)
        filename = f"{digest}{ext}"
        path = _IMAGES_DIR / filename
        _ensure_dirs()
        path.write_bytes(data)

        item = {
            "id": digest,
            "hash": digest,
            "filename": filename,
            "scene": "",
            "tags": [],
            "pending": True,
            "disabled": True,
            "source_group": int(event.group_id) if isinstance(event, GroupMessageEvent) else None,
            "source_user": int(event.user_id),
            "created_at": datetime.now(timezone.utc).isoformat(),
            "last_used_at": None,
        }
        _items().append(item)
        await _cap_library()
        _save_index()

    # 锁外判断，避免堵旁听。未通过前 pending，不会被选中发出。
    asyncio.create_task(_finish_ingest(digest, data))


def _forget_embed(item_id: str) -> None:
    try:
        from . import sticker_embed

        if sticker_embed.configured():
            sticker_embed._store().delete(sticker_embed.NAMESPACE, item_id)
    except Exception as exc:
        logger.debug(f"[ai-chat/sticker] 向量删除跳过：{exc!r}")


def _discard_image(item: dict, *, quarantine: bool) -> None:
    path = _image_path(item)
    if path is None:
        return
    if not quarantine:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        return
    dest_dir = _BANK_DIR / "rejected"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / path.name
    try:
        if dest.exists():
            dest.unlink()
        shutil.move(str(path), str(dest))
    except OSError:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


def _remove_item(item_id: str, *, quarantine: bool) -> dict | None:
    """从内存列表拿走一条，并删图或挪到 rejected。调用方负责 _save_index。"""
    kept: list = []
    removed = None
    for item in _items():
        if isinstance(item, dict) and str(item.get("id") or "") == str(item_id):
            removed = item
            continue
        kept.append(item)
    if removed is None:
        return None
    _index["items"] = kept
    _discard_image(removed, quarantine=quarantine)
    _forget_embed(str(item_id))
    return removed


def _append_rejection(item: dict, reason: str) -> None:
    path = _BANK_DIR / "rejected" / "index.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    rows: list = []
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, list):
                rows = loaded
        except (OSError, ValueError):
            rows = []
    rows.append({
        "id": str(item.get("id") or ""),
        "caption": str(item.get("caption") or ""),
        "scene": str(item.get("scene") or ""),
        "text": str(item.get("text") or ""),
        "reason": reason,
    })
    path.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")


def _annotation_unchanged(item_id: str, item: dict, before: tuple) -> bool:
    """排队或等模型返回时，原记录可能已经被替换、改标或启停。"""
    return _find_by_id(item_id) is item and annotation_state(item) == before


async def _finish_ingest(item_id: str, data: bytes) -> None:
    """先判断是不是表情包。否就丢弃；暂时判断不了就留 pending，最多三次。"""
    async with _index_lock:
        item = _find_by_id(item_id)
        if item is None or not item.get("pending"):
            return
        before = annotation_state(item)
    async with _annotate_sem:
        if not _annotation_unchanged(item_id, item, before):
            return
        verdict, reason = await _judge_sticker(data)
        scene, tags, caption, ocr = ("", [], "", "")
        if verdict is True:
            scene, tags, caption, ocr = await _annotate_bytes(data)
            style_reason = _not_sticker_style_reason(
                ocr=ocr, tags=tags, caption=caption, scene=scene
            )
            if style_reason:
                verdict = False
                reason = style_reason
    async with _index_lock:
        if not _annotation_unchanged(item_id, item, before):
            return
        if verdict is False:
            _remember_verdict(item_id, False)
            _append_rejection(item, reason or "不是表情包")
            _remove_item(item_id, quarantine=False)
            _save_index()
            logger.info(
                f"[ai-chat/sticker] 不是表情包，未入库 {item_id[:8]}…"
                + (f" {reason}" if reason else "")
            )
            return
        if verdict is not True:
            tries = int(item.get("annotate_tries") or 0) + 1
            item["annotate_tries"] = tries
            item["pending"] = True
            if tries >= 3:
                _remove_item(item_id, quarantine=False)
                _save_index()
                logger.info(f"[ai-chat/sticker] 多次无法确认是表情包，已丢弃 {item_id[:8]}")
                return
            _save_index()
            logger.info(f"[ai-chat/sticker] 表情包判断失败，稍后重试 {item_id[:8]}（{tries}/3）")
            return
        failed = _annotation_blank(scene, tags, caption, ocr)
        _remember_verdict(item_id, True)
        item.pop("pending", None)
        item["sticker_ok"] = True
        # 新图先禁用，等人工复核后再启用，避免未审的图被发出。
        item["disabled"] = True
        item["awaiting_review"] = True
        if failed:
            item["annotate_tries"] = int(item.get("annotate_tries") or 0) + 1
        else:
            item["annotate_tries"] = 0
        _apply_annotation(item, scene, tags, caption, ocr, force_caption=not failed)
        _save_index()
        if not failed:
            _schedule_embed(item)
        logger.info(
            f"[ai-chat/sticker] 已入库（待复核，默认禁用） {item_id[:8]}… → {scene}"
            + (f" / {ocr}" if ocr else "")
        )


# 后台补标、旧配文重写和手动重标

_AnnotationMode = Literal["manual", "missing", "stance"]


def _read_image(item: dict) -> bytes | None:
    path = _image_path(item)
    if path is None:
        return None
    try:
        return path.read_bytes()
    except OSError:
        return None


def _mark_unreadable(item: dict, mode: _AnnotationMode) -> None:
    """缺图时保留已有文字，后台任务不再反复尝试不可读的文件。"""
    if mode == "stance":
        item["stance_tries"] = 3
        item["stance_style"] = "spoken"
    else:
        item["caption"] = str(item.get("caption") or item.get("scene") or "")
        item["text"] = str(item.get("text") or "")
        if mode == "missing":
            item["annotate_tries"] = 3
    _save_index()


async def _refresh_annotation(item: dict, data: bytes, mode: _AnnotationMode) -> bool | None:
    """成功返回 True，识图失败返回 False。等待期间条目已被改动则丢弃旧结果，返回 None。"""
    item_id = str(item["id"])
    before = annotation_state(item)
    async with _annotate_sem:
        if not _annotation_unchanged(item_id, item, before):
            return None
        scene, tags, caption, ocr = await _annotate_bytes(data)
    async with _index_lock:
        if not _annotation_unchanged(item_id, item, before):
            return None
        failed = _annotation_blank(scene, tags, caption, ocr)
        if mode == "stance":
            if failed:
                tries = int(item.get("stance_tries") or 0) + 1
                item["stance_tries"] = tries
                if tries >= 3:
                    item["stance_style"] = "spoken"
            else:
                _apply_annotation(item, scene, tags, caption, ocr, force_caption=True)
                item["stance_style"] = "spoken"
                item["stance_tries"] = 0
        else:
            tries = int(item.get("annotate_tries") or 0) + int(failed)
            item["annotate_tries"] = 0 if mode == "manual" and not failed else tries
            _apply_annotation(
                item, scene, tags, caption, ocr,
                force_caption=mode == "manual" or not failed or tries >= 3,
            )
        _save_index()
        if not failed:
            _schedule_embed(item)
        return not failed


def _next_backfill(mode: _AnnotationMode, skipped: set[str]) -> tuple[dict, bytes] | None:
    """调用方持有图库锁。遇到缺图或已处理的记录时继续向后查找。"""
    for item in _items():
        if not isinstance(item, dict) or not item.get("id"):
            continue
        item_id = str(item["id"])
        if item_id in skipped:
            continue
        if mode == "stance":
            if not _needs_stance_rewrite(item):
                continue
        elif item.get("pending"):
            if int(item.get("annotate_tries") or 0) >= 3 or _image_path(item) is None:
                _remove_item(item_id, quarantine=False)
                _save_index()
                continue
        elif not _needs_rich_annotation(item):
            continue
        data = _read_image(item)
        if data is not None:
            return item, data
        _mark_unreadable(item, mode)
    return None


async def _run_backfill(mode: _AnnotationMode) -> None:
    """每次只处理一张。识图时释放图库锁，人工改过的记录本批不再重试。"""
    skipped: set[str] = set()
    completed = 0
    while True:
        async with _index_lock:
            target = _next_backfill(mode, skipped)
        if target is None:
            break
        item, data = target
        item_id = str(item["id"])
        if item.get("pending"):
            tries = item.get("annotate_tries")
            await _finish_ingest(item_id, data)
            # 未增加尝试次数说明本次判定已过时，不能马上重选这条覆盖刚保存的内容。
            if item.get("pending") and item.get("annotate_tries") == tries:
                skipped.add(item_id)
        else:
            updated = await _refresh_annotation(item, data, mode)
            if updated is None:
                skipped.add(item_id)
            elif updated:
                completed += 1
                logger.info(f"[ai-chat/sticker] 标注已更新 {item_id[:8]}…")
        await asyncio.sleep(0.4 if mode == "stance" else 0.2)
    if mode == "stance" and completed:
        logger.info(f"[ai-chat/sticker] 旧配文重标结束，共 {completed} 张")


async def _backfill_annotations() -> None:
    await _run_backfill("missing")


async def _rewrite_legacy_stances() -> None:
    await _run_backfill("stance")


def _ensure_stance_rewrite() -> None:
    global _stance_rewrite_started
    if _stance_rewrite_started or not getattr(config, "VISION_ENABLED", True):
        return
    _stance_rewrite_started = True
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        _stance_rewrite_started = False
        return
    loop.create_task(_rewrite_legacy_stances())


def _ensure_backfill() -> None:
    global _backfill_task
    if not getattr(config, "VISION_ENABLED", True):
        return
    if _backfill_task is not None and not _backfill_task.done():
        return
    if not any(
        isinstance(it, dict) and (_needs_rich_annotation(it) or it.get("pending"))
        for it in _items()
    ):
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    _backfill_task = loop.create_task(_backfill_annotations())


sticker_collector = on_message(priority=2, block=False)


@sticker_collector.handle()
async def handle_sticker_collect(bot: Bot, event: MessageEvent):
    """旁听群聊和私聊图片，不拦其他插件。重复图片不再提交审核。"""
    if not _enabled("STICKER_COLLECT_ENABLED", True):
        return
    if event.user_id == event.self_id:
        return
    if not isinstance(event, (GroupMessageEvent, PrivateMessageEvent)):
        return
    text = (event.get_plaintext() or "").strip()
    if text.startswith("/"):
        return

    candidates = _message_is_sticker_candidate(event)
    if not candidates:
        return

    _ensure_backfill()
    for seg in candidates:
        try:
            await _ingest_segment(bot, event, seg)
        except Exception as exc:
            logger.warning(f"[ai-chat/sticker] 入库异常：{exc}")


# 出站标记 + 选图 + 发送

def _ready_items() -> list[dict]:
    return [item for item in _items() if _sticker_ready(item)]


def _sticker_ready(item: dict) -> bool:
    return bool(
        isinstance(item, dict)
        and not item.get("disabled")
        and not item.get("pending")
        and _sticker_doc(item)
        and _image_path(item) is not None
    )


def sticker_tag_hint() -> str:
    return sticker_catalog.tag_hint(_items())


def sticker_catalog_block() -> str:
    """已启用表情的短名目录，按首次分配的名字查找。"""
    limit = _int_cfg("STICKER_CATALOG_MAX", 80)
    return sticker_catalog.catalog_block(_ready_items(), limit) if limit > 0 else ""


def sticker_tool_catalog() -> list[dict[str, str]]:
    return sticker_catalog.tool_catalog(_ready_items())


def outbound_sticker_instruction() -> str:
    """自然对话注入的发图说明；开关关闭时不注入。"""
    if not _enabled("STICKER_REPLY_ENABLED", True):
        return ""
    extra = sticker_catalog_block() or sticker_tag_hint()
    if extra:
        return STICKER_INSTRUCTION + "\n" + extra
    return STICKER_INSTRUCTION


AVATAR_PREFIX = "头像/"


def avatar_stickers_enabled() -> bool:
    return _enabled("STICKER_REPLY_ENABLED") and _enabled("AI_CHAT_AVATAR_MEME_ENABLED")


def avatar_instruction() -> str:
    """只给普通聊天提供模板名。头像由机器人取，模型不需要指定账号。"""
    if not avatar_stickers_enabled():
        return ""
    choices = "、".join(f"{key}（{name}）" for key, name in avatar_meme.AVATAR_TEMPLATES.items())
    return (
        "熟人玩闹、安慰或庆祝时，偶尔可以用本轮发送者的头像做一张互动表情。"
        f"例如对方求摸头，先自然回复，再在末尾加 [STICKER:{AVATAR_PREFIX}petpet]。"
        f"可用模板有{choices}。"
        "和图库表情只能选一种，最多写一个标记，不填账号。"
        "普通问答、对方不愿使用头像或不确定时都不要用。不要宣称图片已发出。"
    )


async def send_avatar_sticker(bot: Bot, event: MessageEvent, key: str) -> None:
    """文字送达后才取头像。只发内存中的图片，避免写入审核图库。"""
    if key not in avatar_meme.AVATAR_TEMPLATES or not avatar_stickers_enabled():
        return
    data = await avatar_meme.make_avatar_meme(bot, event, key=key)
    if data and avatar_stickers_enabled():
        await bot.send(event, MessageSegment.image(data))
        # 头像表情不能改标，避免管理命令误改该会话上一张图库图片。
        _last_sent_by_scope.pop(_scope_key(event), None)


def should_skip_send(reply: str, query: str | None) -> str | None:
    """模型已请求发图时的安全门；返回跳过原因。"""
    if not _enabled("STICKER_REPLY_ENABLED", True):
        return "disabled"
    mood = (query or "").strip()
    if not mood:
        return "no_request"
    if _COMMANDISH_RE.search((reply or "").strip()):
        return "commandish"
    return None


def _select_sticker(
    reply: str,
    *,
    fallback_any: bool = False,
    embed_scores: dict[str, float] | None = None,
    rotate: bool = False,
    rng: random.Random | None = None,
) -> dict | None:
    """点名 → 唯一 OCR 命中 → 分通道打分。rotate 时只在接近最高分的几张里抽一张。"""
    return sticker_search.select_sticker(
        reply, _ready_items(), _recent_ids,
        fallback_any=fallback_any, embed_scores=embed_scores, rotate=rotate, rng=rng,
        min_score=_float_cfg("STICKER_MATCH_MIN_SCORE", 1.2),
        embed_weight=_float_cfg("STICKER_EMBED_WEIGHT", 2.4),
        band=_float_cfg("STICKER_CHOOSE_BAND", 0.72),
        top_n=_int_cfg("STICKER_CHOOSE_TOP", 4),
    )


def pick_sticker(
    reply: str,
    *,
    fallback_any: bool = False,
    embed_scores: dict[str, float] | None = None,
) -> dict | None:
    """点名 → 唯一 OCR 命中 → OCR/语义分通道 BM25（可加向量余弦）；无强匹配则返回 None。

    fallback_any：对方明确要图或正文已经承诺发图时，匹配不上也从库里拿一张。
    embed_scores：item_id → 余弦相似度，未配置向量模型时不传。
    这一条始终取最高分，给测试和精确对照用。真正发出时走 choose_sticker。
    """
    return _select_sticker(
        reply, fallback_any=fallback_any, embed_scores=embed_scores, rotate=False,
    )


def choose_sticker(
    reply: str,
    *,
    fallback_any: bool = False,
    embed_scores: dict[str, float] | None = None,
    rng: random.Random | None = None,
) -> dict | None:
    """和 pick_sticker 同一套打分。过线且接近最高分的几张里轮换，弱匹配不进池。"""
    return _select_sticker(
        reply,
        fallback_any=fallback_any,
        embed_scores=embed_scores,
        rotate=True,
        rng=rng,
    )


async def _embed_scores_for(reply: str) -> dict[str, float] | None:
    query = _bare_query(reply)
    if not query:
        return None
    try:
        from . import sticker_embed
        hits = await sticker_embed.search_scores(query)
        return hits or None
    except Exception as exc:
        logger.debug(f"[ai-chat/sticker] 向量检索跳过：{exc!r}")
        return None


async def pick_sticker_async(reply: str, *, fallback_any: bool = False) -> dict | None:
    """BM25 路径上再混入标注文本向量；向量接口不可用时与 pick_sticker 相同。"""
    return pick_sticker(
        reply, fallback_any=fallback_any, embed_scores=await _embed_scores_for(reply),
    )


async def choose_sticker_async(
    reply: str,
    *,
    fallback_any: bool = False,
    rng: random.Random | None = None,
) -> dict | None:
    """发出前用的选图：向量可用时混进打分，再在相近的几张里轮换。"""
    return choose_sticker(
        reply,
        fallback_any=fallback_any,
        embed_scores=await _embed_scores_for(reply),
        rng=rng,
    )


async def align_reply_with_sticker(
    model: dict | None,
    reply: str,
    *,
    query: str | None = None,
    user_text: str = "",
    rng: random.Random | None = None,
) -> tuple[str, str | None]:
    """大意已经写成 reply。选一张应景的图，再把说法微调到这张图上。

    返回 (要发出的正文, 表情 id)。id 为空表示这轮不发图，正文保持原样。
    """
    if not _enabled("STICKER_REPLY_ENABLED", True):
        return reply, None
    resolved = infer_sticker_query(user_text or "", reply or "", query)
    explicit = looks_like_image_request(user_text or "") or looks_like_claimed_send(reply or "")
    if should_skip_send(reply or "", resolved):
        return reply, None
    try:
        item = await choose_sticker_async(resolved or "", fallback_any=explicit, rng=rng)
    except Exception as exc:
        logger.warning(f"[ai-chat/sticker] 选图失败，这轮不发：{exc!r}")
        return reply, None
    if item is None:
        return reply, None
    sid = str(item.get("id") or "")
    if not sid:
        return reply, None
    if not _enabled("STICKER_FIT_ENABLED", True) or not wording_needs_fit(reply, item):
        return reply, sid
    fitted = await _fit_wording(model, reply, item)
    if fitted and fitted != reply:
        logger.info(f"[ai-chat/sticker] 说法已按表情 {sid[:8]} 微调")
        return fitted, sid
    return reply, sid


def _schedule_embed(item: dict) -> None:
    try:
        from . import sticker_embed
        if not sticker_embed.configured():
            return
        snapshot = dict(item)
        asyncio.create_task(sticker_embed.index_item(snapshot))
    except Exception as exc:
        logger.debug(f"[ai-chat/sticker] 向量索引跳过：{exc!r}")


# 审核页与管理命令

def sticker_record(item: dict) -> dict:
    """改标页用的一条记录。"""
    return {
        "id": str(item.get("id") or ""),
        "name": str(item.get("name") or "").strip() or _derive_short_name(item),
        "caption": str(item.get("caption") or ""),
        "text": str(item.get("text") or ""),
        "scene": str(item.get("scene") or ""),
        "tags": [t for t in (item.get("tags") or []) if isinstance(t, str)],
        "disabled": bool(item.get("disabled")),
        "filename": str(item.get("filename") or ""),
        "has_image": _image_path(item) is not None,
        "incomplete": is_incomplete(item),
        "annotate_tries": int(item.get("annotate_tries") or 0),
    }


def list_sticker_records() -> list[dict]:
    """改标 WebUI 用的只读列表，不含磁盘路径以外的运行时字段。"""
    records = []
    for item in _items():
        if not isinstance(item, dict) or not item.get("id"):
            continue
        records.append(sticker_record(item))
    return records


def sticker_audit_stats(records: list[dict] | None = None) -> dict:
    rows = records if records is not None else list_sticker_records()
    return {
        "total": len(rows),
        "incomplete": sum(1 for row in rows if row.get("incomplete")),
        "disabled": sum(1 for row in rows if row.get("disabled")),
    }


async def backfill_one(item_id: str) -> dict | None:
    """管理员在改标页点「再标一次」：立刻用视觉模型重标这一张。"""
    async with _index_lock:
        item = _find_by_id(item_id)
        if item is None:
            return None
        data = _read_image(item)
        if data is None:
            _mark_unreadable(item, "manual")
            return sticker_record(item)
    await _refresh_annotation(item, data, "manual")
    current = _find_by_id(item_id)
    return sticker_record(current) if current is not None else None


BACKFILL_BATCH_MAX = 5
_batch_busy = False


def _needs_batch_backfill(row: dict) -> bool:
    return bool(row.get("incomplete") and not row.get("disabled") and row.get("has_image"))


def _backfill_candidates(*, ids: list[str] | None, limit: int) -> list[str]:
    """选出这一批要再标的 id；指定 id 按顺序，否则只挑待补且有图的。"""
    cap = max(1, min(int(limit or BACKFILL_BATCH_MAX), BACKFILL_BATCH_MAX))
    wanted: list[str] = []
    seen: set[str] = set()
    if ids is not None:
        for raw in ids:
            item_id = str(raw or "").strip()
            if not item_id or item_id in seen:
                continue
            seen.add(item_id)
            wanted.append(item_id)
            if len(wanted) >= cap:
                break
        return wanted
    for row in list_sticker_records():
        if not _needs_batch_backfill(row):
            continue
        wanted.append(str(row["id"]))
        if len(wanted) >= cap:
            break
    return wanted


def _batch_result(*, busy: bool, items: list[dict], skipped: list[str]) -> dict:
    records = list_sticker_records()
    return {
        "busy": busy,
        "items": items,
        "skipped": skipped,
        "remaining": sum(1 for row in records if _needs_batch_backfill(row)),
        "stats": sticker_audit_stats(records),
    }


async def backfill_batch(*, ids: list[str] | None = None, limit: int = BACKFILL_BATCH_MAX) -> dict:
    """改标页一次补最多 5 张。已有一批在跑时 busy=True，不另开并行。"""
    global _batch_busy
    if _batch_busy:
        return _batch_result(busy=True, items=[], skipped=[])
    _batch_busy = True
    try:
        done: list[dict] = []
        skipped: list[str] = []
        for item_id in _backfill_candidates(ids=ids, limit=limit):
            row = await backfill_one(item_id)
            if row is None:
                skipped.append(item_id)
            else:
                done.append(row)
        return _batch_result(busy=False, items=done, skipped=skipped)
    finally:
        _batch_busy = False


def correct_sticker(item_id: str, fields: dict[str, Any]) -> dict | None:
    """按字段改标注并写盘。空 fields 只返回当前项。"""
    item = _find_by_id(item_id)
    if item is None:
        return None
    if not fields:
        return item
    if "name" in fields:
        item["name"] = _clip(fields.get("name"), 12)
    if "caption" in fields:
        item["caption"] = _clip(fields.get("caption"), 80)
    if "text" in fields:
        item["text"] = _clip(fields.get("text"), 80)
    if "scene" in fields:
        item["scene"] = _clip(fields.get("scene"), 80)
    if "tags" in fields:
        tags = fields.get("tags")
        item["tags"] = tags if isinstance(tags, list) else _tag_list(tags)
    _save_index()
    _schedule_embed(item)
    return item


def set_sticker_disabled(item_id: str, disabled: bool) -> dict | None:
    item = _find_by_id(item_id)
    if item is None:
        return None
    if disabled:
        item["disabled"] = True
    else:
        item.pop("disabled", None)
        item.pop("soft_deleted", None)
        item.pop("awaiting_review", None)
    _save_index()
    return item


async def resolve_sticker_item(event: MessageEvent, bot: Bot | None = None) -> dict | None:
    """引用/附图按 hash 找库；找不到再用这个群或私聊最近发出的一张。"""
    segs = _image_segs_from_event(event)
    if segs and bot is not None:
        try:
            data = await vision._get_image_bytes(bot, segs[0])
        except Exception as exc:
            logger.warning(f"[ai-chat/sticker] 改标取图失败：{exc}")
            data = None
        if data:
            found = _find_by_hash(hashlib.md5(data).hexdigest())
            if found is not None:
                return found
    sid = _last_sent_by_scope.get(_scope_key(event))
    if not sid:
        return None
    return _find_by_id(sid)


async def _deliver_sticker(bot: Bot, event: MessageEvent, item: dict) -> bool:
    """把已经选定的一张发出去，并记下使用。"""
    path = _image_path(item)
    if path is None or not await sticker_messages.send_image(bot, event, path, item):
        return False

    sid = str(item.get("id") or "")
    if sid:
        scope = _scope_key(event)
        _recent_ids.append(sid)
        while len(_recent_ids) > _RECENT_MAX:
            _recent_ids.pop(0)
        _last_sent_by_scope[scope] = sid
        async with _index_lock:
            current = _find_by_id(sid)
            if current is not None:
                current["last_used_at"] = datetime.now(timezone.utc).isoformat()
                _save_index()
                _record_usage(sid, scope, current["last_used_at"])
    logger.info(f"[ai-chat/sticker] 已发送应景表情 {sid[:8]}… scene={item.get('scene')}")
    return True


async def send_chosen_sticker(bot: Bot, event: MessageEvent, item_id: str) -> bool:
    """发送 align_reply_with_sticker 已经定下的那一张，不再重选。"""
    if not _enabled("STICKER_REPLY_ENABLED", True):
        return False
    _ensure_backfill()
    item = _find_by_id(item_id)
    if item is None or not _sticker_ready(item):
        logger.debug("[ai-chat/sticker] 跳过：选定的表情已不可用")
        return False
    return await _deliver_sticker(bot, event, item)


async def maybe_send_contextual_sticker(
    bot: Bot,
    event: MessageEvent,
    reply: str,
    *,
    query: str | None = None,
    user_text: str = "",
) -> bool:
    """文字回复成功后调用：模型写了标记、对方要图、或正文承诺发图时才发。

    人设对话会先走 align_reply_with_sticker，再用 send_chosen_sticker 发已经定下的那张。
    这里留给没预先选定的路径，选图同样只在相近的几张里轮换。
    """
    _ensure_backfill()
    resolved = infer_sticker_query(user_text, reply, query)
    explicit = looks_like_image_request(user_text) or looks_like_claimed_send(reply)
    if explicit and not (query or "").strip():
        logger.info("[ai-chat/sticker] 要图或正文承诺发图但没写标记，按意图补发")
    reason = should_skip_send(reply, resolved)
    if reason:
        logger.debug(f"[ai-chat/sticker] 跳过：{reason}")
        return False

    item = await choose_sticker_async(resolved or "", fallback_any=explicit)
    if item is None:
        logger.debug("[ai-chat/sticker] 跳过：无匹配或空库")
        return False
    return await _deliver_sticker(bot, event, item)


def _apply_gate_file_unlocked() -> tuple[int, int]:
    """按 sticker_gate.json 标上已通过的，并清掉已否决的。调用方持有索引锁。"""
    verdicts = _load_verdicts()
    kept = dropped = 0
    if not verdicts:
        return kept, dropped
    for item_id, accepted in list(verdicts.items()):
        item = _find_by_id(item_id)
        if item is None:
            continue
        if accepted:
            if not item.get("sticker_ok"):
                item["sticker_ok"] = True
                item.pop("pending", None)
                kept += 1
        else:
            _remove_item(item_id, quarantine=True)
            dropped += 1
    if kept or dropped:
        _save_index()
    return kept, dropped


def _drop_missing_images_unlocked() -> int:
    """文件已经不在的记录没法再发，从库里去掉。"""
    removed = 0
    for item in list(_items()):
        if not isinstance(item, dict) or not item.get("filename"):
            continue
        if _image_path(item) is not None:
            continue
        if _remove_item(str(item.get("id") or ""), quarantine=False) is not None:
            removed += 1
    if removed:
        _save_index()
    return removed


def _review_targets_unlocked() -> list[tuple[dict, Path, tuple]]:
    """只保留候选记录、路径和标注快照。此时不批量读入图片。"""
    verdicts = _load_verdicts()
    targets = []
    for item in _items():
        if not isinstance(item, dict) or item.get("sticker_ok") or item.get("pending"):
            continue
        if str(item.get("id") or "") in verdicts:
            continue
        path = _image_path(item)
        if path is not None:
            targets.append((item, path, annotation_state(item)))
    return targets


async def _review_verdict(data: bytes) -> tuple[bool | None, str]:
    """只在无法判定时重试，三次仍不确定则留给人工确认。"""
    for attempt in range(3):
        verdict, reason = await _judge_sticker(data)
        if verdict is not None:
            return verdict, reason
        if attempt < 2:
            await asyncio.sleep(1.5 * (attempt + 1))
    return None, ""


def _commit_review_unlocked(
    item: dict, verdict: bool | None, reason: str, summary: dict, *, persist_index: bool,
) -> None:
    """持有索引锁且复核快照后，才允许修改判定和图片。"""
    item_id = str(item.get("id") or "")
    if verdict is True:
        _remember_verdict(item_id, True)
        if persist_index:
            item["sticker_ok"] = True
            item.pop("pending", None)
            _save_index()
        summary["kept"] += 1
        logger.info(f"[ai-chat/sticker] 确认为表情包 {item_id[:8]}…")
        print(f"[sticker-gate] keep {summary['kept']} {item_id[:8]}", flush=True)
    elif verdict is False:
        _remember_verdict(item_id, False)
        _append_rejection(item, reason or "不是表情包")
        if persist_index:
            _remove_item(item_id, quarantine=True)
            _save_index()
        else:
            _discard_image(item, quarantine=True)
        summary["dropped"] += 1
        logger.info(f"[ai-chat/sticker] 移出非表情包 {item_id[:8]}…")
        print(f"[sticker-gate] drop {summary['dropped']} {item_id[:8]} {reason}", flush=True)
    else:
        summary["uncertain"] += 1
        logger.warning(f"[ai-chat/sticker] 暂时无法判断，先保留 {item_id[:8]}")
        print(f"[sticker-gate] unsure {summary['uncertain']} {item_id[:8]}", flush=True)


async def _review_one(item: dict, path: Path, before: tuple, summary: dict, *, persist_index: bool) -> None:
    item_id = str(item.get("id") or "")
    if not _annotation_unchanged(item_id, item, before):
        summary["uncertain"] += 1
        return
    try:
        data = path.read_bytes()
    except OSError:
        return
    verdict, reason = await _review_verdict(data)
    async with _index_lock:
        if not _annotation_unchanged(item_id, item, before):
            # 不能覆盖已经发生的人工改标或启停，也不能移走已替换的图。
            summary["uncertain"] += 1
            return
        _commit_review_unlocked(item, verdict, reason, summary, persist_index=persist_index)


async def review_existing_stickers(*, persist_index: bool = True) -> dict:
    """把库里还没判定过的图交给视觉模型。不是表情包的移出记录。

    判定写在 sticker_gate.json。运行中的旧进程若把内存列表写回数据库，
    下次启动会按这份文件再清一次。判断失败的先留着，避免接口抖动时整库被删。
    persist_index 为假时只挪图片和写判定文件，不改数据库，避免和正在运行的机器人抢写。
    """
    summary = dict(checked=0, kept=0, dropped=0, uncertain=0, marked=0, missing=0)
    async with _index_lock:
        if not _load_index():
            return summary
        if persist_index:
            summary["marked"], summary["dropped"] = _apply_gate_file_unlocked()
            summary["missing"] = _drop_missing_images_unlocked()
        targets = _review_targets_unlocked()
        summary["checked"] = len(targets)

    # 两个协程轮流从同一个迭代器取任务，最多同时持有两张原图。
    # 取消或发生异常时，TaskGroup 等待两个协程一起退出。
    pending = iter(targets)

    async def worker() -> None:
        for item, path, before in pending:
            await _review_one(item, path, before, summary, persist_index=persist_index)

    async with asyncio.TaskGroup() as group:
        for _ in range(min(2, len(targets))):
            group.create_task(worker())
    logger.info(f"[ai-chat/sticker] 旧图复核 {summary}")
    return summary


# 测试辅助
def reset_for_tests(*, bank_dir: Path | None = None) -> None:
    global _BANK_DIR, _IMAGES_DIR, _INDEX_FILE, _DB_FILE, _index, _index_loaded
    global _backfill_task, _batch_busy, _stance_rewrite_started
    _db.close_all()  # Windows 下切换临时库前先释放文件句柄
    if bank_dir is not None:
        _BANK_DIR = bank_dir
        _IMAGES_DIR = bank_dir / "images"
        _INDEX_FILE = bank_dir / "index.json"
        _DB_FILE = bank_dir / "ai_chat.db"
    _index = {"items": []}
    _index_loaded = False
    _recent_ids.clear()
    _last_sent_by_scope.clear()
    _backfill_task = None
    _stance_rewrite_started = False
    _batch_busy = False
    try:
        from . import sticker_embed
        sticker_embed.reset_store()
    except Exception:
        pass
