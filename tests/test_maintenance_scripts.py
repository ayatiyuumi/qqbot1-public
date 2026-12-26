"""维护脚本的离线入口。只使用合成语料、临时文件和模拟网络。"""

import ast
from contextlib import closing, redirect_stdout
import io
import json
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from scripts import build_source_index as index, build_zuan_union as union, diagnose_steam as diagnostic
from scripts import sync_command_docs as docs


class DocumentationTests(unittest.TestCase):
    def test_replace_section_never_overwrites_handwritten_content_with_damaged_markers(self):
        for prefix in (docs.START, docs.END, docs.END + docs.START, docs.START * 2 + docs.END):
            with self.subTest(prefix=prefix), self.assertRaises(ValueError):
                docs.replace_section(prefix + "手写段落", "新版")
        block = docs.replace_section("# 标题\n\n## 配置\n手写内容\n", "新版")
        self.assertIn("## 配置\n手写内容", block)
        self.assertEqual(docs.replace_section(block, "新版"), block)

    def test_display_name_sync_keeps_status_links_and_code_comments(self):
        plugin = next(p for p in docs.PLUGINS if p.name == "weather")
        original = "> 已禁用\n\n# 旧名称\n\n## 配置\n```sh\n# 配置示例\n```\n"
        updated = docs._plugin_readme(original, plugin, "说明")
        self.assertTrue(updated.startswith("> 已禁用\n\n# 天气查询（weather）\n"))
        self.assertIn("```sh\n# 配置示例\n```", updated)
        self.assertEqual(docs._plugin_readme(updated, plugin, "说明"), updated)
        with self.assertRaises(ValueError):
            docs._plugin_readme("```sh\n# 配置示例\n```", plugin, "说明")
        link = "(src/plugins/_weather/README.md)"
        text = "[weather（当前禁用）]" + link + " [配置说明]" + link
        expected = "[天气查询（weather）]" + link + "（当前禁用） [配置说明]" + link
        self.assertEqual(docs._plugin_links(text), expected)
        self.assertEqual(docs._plugin_links(expected), expected)

    def test_plugin_readmes_link_to_existing_docs_and_source_anchors(self):
        directory = index.ROOT / "docs"
        source = (directory / "SOURCE_INDEX.md").read_text(encoding="utf-8-sig")
        anchors = set(re.findall(r'<a id="([^"]+)"></a>', source))
        for path in (index.ROOT / "src/plugins").glob("*/README.md"):
            text = path.read_text(encoding="utf-8-sig")
            for link in re.findall(r"\]\(((?:\.\./)+docs/[^)]+)\)", text):
                with self.subTest(plugin=path.parent.name, link=link):
                    filename, _, anchor = link.partition("#")
                    target = (path.parent / filename).resolve()
                    self.assertEqual(target.parent, directory.resolve())
                    self.assertTrue(target.is_file())
                    if target.name == "SOURCE_INDEX.md" and anchor:
                        self.assertIn(anchor, anchors)

    def test_index_reports_missing_preferred_entry_and_discovers_constants(self):
        path = index.ROOT / "src/bot_core/workload.py"
        with self.assertRaisesRegex(ValueError, "Gate.acquire"):
            index.entries(path, ast.parse("def other(): pass"))
        helper = index.ROOT / "src/sample.py"
        self.assertIn("LIMIT", index.entries(helper, ast.parse("LIMIT: int = 10")))
        self.assertIn("outer", index.entries(helper, ast.parse("from . import outer")))


def sample_corpus(folder: Path):
    (folder / "builtin_gentle.json").write_text('["abc", "A B C"]', encoding="utf-8")
    (folder / "builtin_violent.json").write_text('["ABC"]', encoding="utf-8")
    with closing(sqlite3.connect(folder / "data.db")) as db, db:
        db.execute("CREATE TABLE main(text TEXT, level TEXT)")
        db.executemany("INSERT INTO main VALUES (?,?)", [("示例语句", "min"), ("abc", "max")])
    (folder / "maren.php").write_text('$data="示例语句|文字内容";$data2="例子三";', encoding="utf-8")
    (folder / "Insult.txt").write_text("示例语句\n另一条合成例子\n", encoding="utf-8")
    quote = chr(96)
    (folder / "sql.sql").write_text(
        f"insert into {quote}lajihuamin{quote} values (1,'ABC');\n"
        f"insert into {quote}lajihuamax{quote} values (2,'示例语句');\n",
        encoding="utf-8",
    )


class CorpusTests(unittest.TestCase):
    def test_source_order_and_conflicting_levels_preserved(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            sample_corpus(root)
            result = union.build_union(root)
        rows = {row["text"]: row for row in result["items"]}
        self.assertEqual(rows["ABC"]["intensity"], "violent")
        self.assertEqual(rows["ABC"]["sources"], ["fuckyou_gentle", "fuckyou_violent", "zuanbot", "rubbish_min"])
        self.assertEqual(result["counts"]["mild_violent_source_collision"], 2)
        self.assertEqual(result["kept_new_keys"]["fuckyou_violent_new_keys"], 0)
        self.assertEqual(result["raw_counts"]["zuanbot_min"], 1)
        self.assertEqual(result["raw_counts"]["Insult_txt_unspecified"], 1)

    def test_missing_input_db_is_never_created(self):
        with TemporaryDirectory() as folder:
            missing = Path(folder) / "data.db"
            with self.assertRaises(sqlite3.OperationalError):
                union.load_sqlite(missing)
            self.assertFalse(missing.exists())


class SteamDiagnosticTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.body = {"response": {"players": [{"avatarfull": "https://test.invalid/photo"}]}}
        self.response = SimpleNamespace(status_code=200, headers={}, content=b"sample", json=lambda: self.body)
        self.client = SimpleNamespace(get=AsyncMock(return_value=self.response))
        self.config = SimpleNamespace(
            _proxy=lambda: "", _cfg=lambda key: "synthetic-private-value",
            _get_client=lambda: self.client, _close_client=AsyncMock(),
        )
        self.api = SimpleNamespace(
            _game_header_url=lambda appid: "https://example.invalid/header",
            _profile_item_image=lambda item: "https://test.invalid/banner",
            _get_owned_games_full=AsyncMock(return_value=[]),
            _get_profile_game_achievements=AsyncMock(return_value={}),
        )
        self.card = SimpleNamespace(
            _render_card=Mock(return_value=b"png"), _profile_games=lambda games: games,
            _profile_headers=AsyncMock(return_value={}), _load_badge_images=AsyncMock(return_value={}),
        )
        self.enterContext(patch.object(diagnostic, "load_modules", return_value=(self.config, self.api, self.card)))
        self.out = self.enterContext(redirect_stdout(io.StringIO()))

    async def test_failure_does_not_print_secrets_and_always_closes_the_client(self):
        outer = ValueError("request?key=synthetic-private-value")
        outer.__cause__ = OSError("synthetic-private-value")
        self.client.get.side_effect = outer
        await diagnostic.diagnose("123", preview="unused.png")
        self.assertNotIn("synthetic-private-value", self.out.getvalue())
        self.assertIn("OSError", self.out.getvalue())
        self.assertIn("skipped", self.out.getvalue())
        self.config._close_client.assert_awaited_once()
        self.card._render_card.assert_not_called()

    async def test_profile_uses_only_uncached_queries_and_writes_requested_preview(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "preview.png"
            await diagnostic.diagnose("123", preview=path)
            self.assertEqual(path.read_bytes(), b"png")
        rows = [json.loads(line) for line in self.out.getvalue().splitlines()]
        self.assertEqual(len([row for row in rows if "probe" in row]), 8)
        self.assertNotIn("synthetic-private-value", self.out.getvalue())
        self.config._close_client.assert_awaited_once()
        self.api._get_profile_game_achievements.assert_awaited_once_with("123", [])
        self.assertEqual(self.card._render_card.call_args.args[2:4], (b"sample", b"sample"))
