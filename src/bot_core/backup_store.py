"""用 SQLite 生成一致的聊天数据库快照。可选复制表情图片，仅轮换本工具的备份目录。"""

from __future__ import annotations

import os
import re
import shutil
import sqlite3
import stat
import threading
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from nonebot.log import logger

from .beijing_time import BEIJING
from .sqlite_store import readonly

_BACKUP_LOCK = threading.Lock()
_BACKUP_NAME = re.compile(r"[0-9]{8}_[0-9]{6}(?:_[0-9]{6})?")
_BACKUP_FILES = {"ai_chat.db", "ai_chat.db-wal", "ai_chat.db-shm", "sticker_images"}


def _env_int(name: str, default: int) -> int:
    raw = (os.getenv(name) or "").strip()
    try:
        return int(float(raw)) if raw else default
    except (ValueError, OverflowError):
        return default


def backup_dir() -> Path:
    return Path.cwd() / "data" / "backups"


def db_path() -> Path:
    from src.bot_core.sqlite_store import DEFAULT_DB
    return Path(DEFAULT_DB)


def _snapshot(source: Path, destination: Path) -> None:
    """在线备份包含已提交到 WAL 的数据，恢复时不依赖原来的 -wal 或 -shm。"""
    deadline = time.monotonic() + 90

    def check_time(status: int, remaining: int, total: int) -> None:
        if status != sqlite3.SQLITE_DONE and time.monotonic() >= deadline:
            raise TimeoutError("等待数据库备份超时")

    with readonly(source) as src, closing(sqlite3.connect(destination)) as dst:
        src.backup(dst, pages=256, progress=check_time, sleep=0.05)
        if dst.execute("PRAGMA quick_check(1)").fetchone() != ("ok",):
            raise sqlite3.DatabaseError("备份完整性检查失败")


def _publish(folder: Path, root: Path) -> Path:
    """同秒多次备份也分开放。完成数据库校验和可选图片复制后才出现正式目录。"""
    stamp = datetime.now(BEIJING).strftime("%Y%m%d_%H%M%S")
    # 已轮换掉的旧编号不能复用，否则按名称排序时最新快照会落到最前面。
    previous = (item.name for item in root.iterdir() if item.name.startswith(stamp) and _BACKUP_NAME.fullmatch(item.name))
    last = max((int(name[len(stamp) + 1:] or "0") for name in previous), default=-1)
    for index in range(last + 1, 1_000_000):
        target = root / (f"{stamp}_{index:06d}" if index else stamp)
        if target.exists():
            continue
        try:
            return folder.rename(target)
        except FileExistsError:
            continue
    raise FileExistsError("未找到空闲备份目录")


def make_backup(*, keep: int | None = None, include_images: bool = False) -> Path:
    keep_n = _env_int("AI_CHAT_BACKUP_KEEP", 7) if keep is None else keep
    source = db_path()
    if not source.is_file():
        raise FileNotFoundError("未找到聊天数据库")
    root = backup_dir()
    with _BACKUP_LOCK:
        root.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix=".backup-", dir=root) as temporary:
            folder = Path(temporary) / "snapshot"
            folder.mkdir()
            _snapshot(source, folder / "ai_chat.db")
            if include_images:
                img = Path.cwd() / "data" / "contextual_stickers" / "images"
                if img.is_dir():
                    shutil.copytree(img, folder / "sticker_images")
            destination = _publish(folder, root)
        _prune(root, keep_n, current=destination)
    logger.info(f"[backup] 已生成备份 {destination.name}")
    return destination


def _managed_backup(path: Path) -> bool:
    if not _BACKUP_NAME.fullmatch(path.name):
        return False
    try:
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode):
            return False
        if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            return False
        return (path / "ai_chat.db").is_file() and all(item.name in _BACKUP_FILES for item in path.iterdir())
    except OSError:
        return False


def _prune(root: Path, keep: int, *, current: Path | None = None) -> None:
    if keep <= 0 or not root.is_dir():
        return
    folders = (p for p in root.iterdir() if p != current and _managed_backup(p))
    old = sorted(folders, key=lambda p: p.name, reverse=True)
    keep_previous = keep - 1 if current is not None else keep
    for folder in old[keep_previous:]:
        shutil.rmtree(folder, ignore_errors=True)


def restore_hint() -> str:
    return (
        "恢复前先停 Bot，将原库及其同名 -wal、-shm 文件一并移到安全位置，"
        "再把备份中的 ai_chat.db 复制到 data/ai_chat.db。"
        "\n旧 JSON 迁移副本保存在 *.json.migrated。"
    )
