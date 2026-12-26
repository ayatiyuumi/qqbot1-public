"""私聊收藏的 SQLite 存取，条目和图片在同一事务提交。"""

from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
import sqlite3
import unicodedata

from src.bot_core.sqlite_store import readonly


_SCHEMA = """
CREATE TABLE IF NOT EXISTS bookmarks (
    id INTEGER PRIMARY KEY,
    bot_id TEXT NOT NULL,
    owner_id TEXT NOT NULL,
    command_id TEXT NOT NULL,
    note TEXT NOT NULL,
    text TEXT NOT NULL,
    searchable TEXT NOT NULL,
    UNIQUE (bot_id, owner_id, command_id)
);
CREATE INDEX IF NOT EXISTS bookmark_owner
    ON bookmarks (bot_id, owner_id, id DESC);
CREATE TABLE IF NOT EXISTS bookmark_images (
    bookmark_id INTEGER NOT NULL REFERENCES bookmarks(id),
    position INTEGER NOT NULL,
    content BLOB NOT NULL,
    PRIMARY KEY (bookmark_id, position)
);
"""

_COLUMNS = """
    id, note, text,
    (SELECT COUNT(*) FROM bookmark_images WHERE bookmark_id = bookmarks.id) AS image_count
"""


def normalize(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold()


@dataclass(frozen=True)
class Bookmark:
    id: int
    note: str
    text: str
    image_count: int
    images: tuple[bytes, ...] = ()


class BookmarkStore:
    def __init__(self, path: Path):
        self.path = path

    def save(self, bot_id: str, owner_id: str, command_id: str, note: str,
             text: str, images: tuple[bytes, ...]) -> int:
        searchable = normalize("\n".join((note, text, "图片" if images else "")))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=8)) as db, db:
            db.execute("PRAGMA foreign_keys = ON")
            db.executescript(_SCHEMA)
            scope = (bot_id, owner_id, command_id)
            row = db.execute("""
                INSERT INTO bookmarks (bot_id, owner_id, command_id, note, text, searchable)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT (bot_id, owner_id, command_id) DO NOTHING RETURNING id
            """, (*scope, note, text, searchable)).fetchone()
            if row is None:
                row = db.execute("""
                    SELECT id FROM bookmarks WHERE bot_id = ? AND owner_id = ? AND command_id = ?
                """, scope).fetchone()
                return int(row[0])
            entry_id = int(row[0])
            db.executemany("""
                INSERT INTO bookmark_images (bookmark_id, position, content) VALUES (?, ?, ?)
            """, ((entry_id, index, content) for index, content in enumerate(images)))
            return entry_id

    def search(self, bot_id: str, owner_id: str, query: str, *, limit: int = 6) -> list[Bookmark]:
        if not self.path.is_file():
            return []
        words = normalize(query).split()
        filters = "".join(" AND instr(searchable, ?) > 0" for _ in words)
        with readonly(self.path) as db:
            rows = db.execute(f"""
                SELECT {_COLUMNS} FROM bookmarks WHERE bot_id = ? AND owner_id = ?{filters}
                ORDER BY id DESC LIMIT ?
            """, (bot_id, owner_id, *words, limit)).fetchall()
        return [Bookmark(*row) for row in rows]

    def get(self, bot_id: str, owner_id: str, entry_id: int) -> Bookmark | None:
        if not self.path.is_file():
            return None
        with readonly(self.path) as db:
            row = db.execute(f"""
                SELECT {_COLUMNS} FROM bookmarks WHERE bot_id = ? AND owner_id = ? AND id = ?
            """, (bot_id, owner_id, entry_id)).fetchone()
            if row is None:
                return None
            images = tuple(image for (image,) in db.execute("""
                SELECT content FROM bookmark_images WHERE bookmark_id = ? ORDER BY position
            """, (entry_id,)))
        return Bookmark(*row, images=images)
