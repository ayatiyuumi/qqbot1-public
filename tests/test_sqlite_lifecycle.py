"""数据库生命周期和完整恢复。所有读写都在临时目录中，以模拟数据触发真实 SQLite 行为。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from src.bot_core import backup_store as backup, sqlite_store as store


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.db = self.root / "chat #1.db"
        self.dest = self.root / "backups"
        self.enterContext(patch.object(store, "DEFAULT_DB", self.db))
        self.enterContext(patch.object(backup, "backup_dir", return_value=self.dest))
        self.addCleanup(store.close_all)

    def test_no_create_and_no_ddl_when_readonly(self):
        with self.assertRaises(sqlite3.OperationalError), store.readonly(self.db):
            pass
        self.assertFalse(self.db.exists())
        with closing(sqlite3.connect(self.db)) as conn:
            conn.execute("CREATE TABLE marker(x)")
        with store.readonly(self.db) as db:
            self.assertEqual(db.execute("SELECT name FROM sqlite_master").fetchall(), [("marker",)])
            with self.assertRaises(sqlite3.OperationalError):
                db.execute("INSERT INTO marker VALUES(1)")
        with self.assertRaises(sqlite3.ProgrammingError):
            db.execute("SELECT 1")

    def test_deferred_commit_failure_does_not_poison_reused_connection(self):
        conn = store.connect(self.db)
        conn.executescript("""
            CREATE TABLE parents(id INTEGER PRIMARY KEY);
            CREATE TABLE children(id INTEGER REFERENCES parents(id) DEFERRABLE INITIALLY DEFERRED);
        """)
        with self.assertRaises(sqlite3.IntegrityError), store.transaction(self.db) as writer:
            writer.execute("INSERT INTO children VALUES(1)")
        self.assertIs(store.connect(self.db), conn)
        self.assertFalse(conn.in_transaction)
        with store.transaction(self.db) as writer:
            writer.execute("INSERT INTO parents VALUES(1)")
        self.assertEqual(store.query(self.db, "SELECT * FROM children"), [])

    def test_nested_query_keeps_temporary_connection_until_last_exit(self):
        other = self.root / "scratch.db"
        with store.transaction(other) as db:
            db.execute("INSERT INTO meta VALUES ('a','b')")
            self.assertEqual(store.query(other, "SELECT v FROM meta")[0][0], "b")
            db.execute("UPDATE meta SET v='c'")
        with self.assertRaises(sqlite3.ProgrammingError):
            db.execute("SELECT 1")
        self.assertEqual(store.query(other, "SELECT v FROM meta")[0][0], "c")

    def test_migration_does_not_replace_existing_archive(self):
        source = self.root / "notes.json"
        archive = self.root / "notes.json.migrated"
        archive.write_bytes(b"old")
        source.write_bytes(b'{"v":"test"}')
        def migrate(db, data):
            db.execute("INSERT INTO meta VALUES ('example', ?)", (data["v"],))
        with patch.dict(os.environ, AI_CHAT_DB=str(self.db)):
            self.assertTrue(store.import_json_once(self.db, source, "meta", migrate))
        self.assertEqual(archive.read_bytes(), b"old")
        self.assertEqual((self.root / "notes.json.1.migrated").read_bytes(), b'{"v":"test"}')

    def test_backup_stands_alone_with_live_wal_and_uncommitted_changes(self):
        conn = store.connect(self.db)
        conn.execute("PRAGMA wal_autocheckpoint=0")
        conn.execute("INSERT INTO meta VALUES ('visible','a')")
        with store.transaction(self.db) as writer:
            writer.execute("INSERT INTO meta VALUES ('private','b')")
            folder = backup.make_backup()
            self.assertEqual([p.name for p in folder.iterdir()], ["ai_chat.db"])
            with store.readonly(folder / "ai_chat.db") as snapshot:
                self.assertEqual(snapshot.execute("SELECT k, v FROM meta").fetchall(), [("visible", "a")])
        self.assertEqual(len(store.query(self.db, "SELECT k FROM meta")), 2)

    def test_simultaneous_backups_keep_unique_folders_and_do_not_prune_unrelated_files(self):
        store.connect(self.db)
        manual = self.dest / "20180102_000001"
        manual.mkdir(parents=True)
        (manual / "ai_chat.db").write_bytes(b"manual")
        (manual / "notes.md").write_text("keep", encoding="utf-8")
        with patch.object(backup, "datetime") as clock, ThreadPoolExecutor(max_workers=3) as workers:
            clock.now.return_value = datetime(2025, 1, 1, tzinfo=timezone.utc)
            folders = list(workers.map(lambda _: backup.make_backup(keep=2), range(5)))
        self.assertEqual(len(set(folders)), 5)
        self.assertTrue(all(p.is_dir() for p in sorted(folders)[-2:]))
        self.assertEqual(sum(p.is_dir() for p in folders), 2)
        self.assertEqual((manual / "ai_chat.db").read_bytes(), b"manual")

    def test_failed_snapshot_is_not_published_or_pruned(self):
        store.connect(self.db)
        first = backup.make_backup()
        with patch.object(backup, "_snapshot", side_effect=OSError("disk")):
            with self.assertRaises(OSError):
                backup.make_backup(keep=1)
        self.assertEqual(list(self.dest.iterdir()), [first])
