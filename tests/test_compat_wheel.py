"""只在空目录内生成微型测试包，验证补丁和数据迁移，不下载、不安装依赖。"""

import base64
import csv
from datetime import date
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch
from zipfile import ZipFile

from scripts import compat_wheel, install_community_plugins as install, setup_new_community_plugins as setup


def package(name, version, requirements, files):
    module = name.lower().replace("-", "_")
    metadata = f"{module}-{version}.dist-info"
    buf = io.BytesIO()
    with ZipFile(buf, "w") as archive:
        header = [f"Name: {name}", f"Version: {version}", *(f"Requires-Dist: {req}" for req in requirements)]
        archive.writestr(f"{metadata}/METADATA", "\n".join(header) + "\n\nRequires-Dist: pillow\n")
        archive.writestr(f"{metadata}/RECORD", "outdated")
        for path, content in files.items():
            archive.writestr(path, content)
    raw = buf.getvalue()
    asset = {
        "filename": f"{module}-{version}-py3-none-any.whl",
        "url": "https://example.invalid/offline.whl",
        "digests": {"sha256": hashlib.sha256(raw).hexdigest()},
    }
    return asset, raw


class CompatWheelTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(setup, "WHEELS", self.folder))

    def check_record(self, output):
        with ZipFile(output) as archive:
            record, = [name for name in archive.namelist() if name.endswith(".dist-info/RECORD")]
            rows = list(csv.reader(archive.read(record).decode().splitlines()))
            self.assertCountEqual((row[0] for row in rows), archive.namelist())
            self.assertEqual(rows[-1], [record, "", ""])
            for name, digest, size in rows[:-1]:
                data = archive.read(name)
                expected = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
                self.assertEqual((digest, int(size)), ("sha256=" + expected, len(data)))

    def test_fortune_records_reference_the_actual_overlay(self):
        utils = "nonebot_plugin_fortune/utils.py"
        config = "nonebot_plugin_fortune/config.py"
        sample = package(
            "nonebot-plugin-fortune", "0.4.12", ["pillow", "httpx<1", "aiofiles", "nonebot-plugin-apscheduler"],
            {config: b"original", utils: setup._fortune_patches()[utils][0]},
        )
        with patch.object(setup, "_download_wheel", return_value=sample):
            path = setup.build_fortune_wheel()
        self.check_record(path)
        with ZipFile(path) as archive:
            self.assertEqual(archive.read(config), setup._fortune_patches()[config])
            self.assertIn(b"getbbox", archive.read(utils))

    def test_drop_tooling_dependency_and_preserve_similarly_named_packages_and_description(self):
        sample = package(
            "nonebot-plugin-who-at-me", "0.3.3", ["pydantic<2", "pydantic-settings", "black", "black-extra"],
            {"module.py": b"pass"},
        )
        with patch.object(setup, "_download_wheel", return_value=sample):
            path = setup.build_who_at_me_wheel()
        self.check_record(path)
        with ZipFile(path) as archive:
            name, = [n for n in archive.namelist() if n.endswith("METADATA")]
            metadata = archive.read(name).decode().splitlines()
        self.assertIn("Requires-Dist: pydantic>=2,<3", metadata)
        self.assertIn("Requires-Dist: pydantic-settings", metadata)
        self.assertIn("Requires-Dist: black-extra", metadata)
        self.assertNotIn("Requires-Dist: black", metadata)
        self.assertEqual(metadata[-1], "Requires-Dist: pillow")

    def test_all_declared_patch_sequences_and_requirements(self):
        for name, (version, changes) in install.PATCHES.items():
            files = {"module.py": b"pass"}
            for path, change in install.SOURCE_PATCHES.get(name, {}).items():
                pairs = (change,) if isinstance(change[0], str) else change
                files[path] = "\n".join(old for old, _ in pairs)
            asset, raw = package(name, version, changes.keys(), files)
            with self.subTest(name=name), patch.object(install, "WHEELS", self.folder), \
                    patch.object(install, "urlopen", side_effect=[
                        io.BytesIO(json.dumps({"urls": [asset]}).encode()), io.BytesIO(raw)
                    ]):
                self.check_record(install.build_compat_wheel(name, version, changes))

    def test_wrong_hash_missing_entry_or_patch_point_never_publish(self):
        asset, content = package("sample", "1.0", [], {"demo.py": b"pass"})
        for data, changes, source in (
            (b"bad", {}, {}), (content, {"other": "other"}, {}),
            (content, {}, {"missing.py": b"v"}), (content, {}, {"demo.py": ("old", "new")}),
        ):
            with self.assertRaises(ValueError):
                compat_wheel.build_wheel("sample", "1.0", asset, data, self.folder, changes=changes, patches=source)
        self.assertEqual(list(self.folder.iterdir()), [])


class FortuneMigrationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        driver = SimpleNamespace(config=SimpleNamespace(dict=lambda: {"fortune_path": self.folder}), on_startup=lambda f: f)
        download = ModuleType("sample_fortune.download")
        download.download_resource = AsyncMock(return_value=False)
        download.ResourceError = RuntimeError
        self.download = download.download_resource
        spec = importlib.util.spec_from_file_location(
            "sample_fortune.config", setup.PROJECT / "scripts/patches/nonebot_plugin_fortune_config.py",
        )
        self.config = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {download.__name__: download}), patch("nonebot.get_driver", return_value=driver):
            spec.loader.exec_module(self.config)

    def local_resources(self):
        for relative in ("font/Mamelon.otf", "font/sakura.ttf", "fortune/copywriting.json"):
            target = self.folder / relative
            target.parent.mkdir(exist_ok=True)
            target.write_text("{}", encoding="utf-8")

    async def test_legacy_fields_migrate_only_once_and_preserve_original_settings(self):
        self.local_resources()
        data = self.folder / "fortune_data.json"
        data.write_text('{"1":{"2":{"nickname":"abc","is_divined":true},"3":{"is_divined":false}}}')
        legacy = self.folder / "fortune_setting.json"
        legacy.write_text('{"group_rule":{"1":"a"},"specific_rule":{"3":["c"]}}')
        await self.config.fortune_check()
        groups = json.loads(data.read_text())["1"]
        self.assertEqual(groups["2"], {"last_sign_date": date.today().isoformat()})
        self.assertEqual(groups["3"], {"last_sign_date": 0})
        self.assertEqual(json.loads((self.folder / "group_rules.json").read_text()), {"1": "a"})
        self.assertEqual(json.loads((self.folder / "specific_rules.json").read_text()), {"3": ["c"]})
        self.assertTrue(legacy.exists())
        with patch.object(self.config, "_write_json", Mock()) as writer:
            await self.config.fortune_check()
            writer.assert_not_called()
        self.download.assert_not_awaited()

    async def test_missing_font_and_damaged_data_are_not_silently_accepted(self):
        with self.assertRaisesRegex(RuntimeError, "Mamelon"):
            await self.config.fortune_check()
        self.local_resources()
        bad = self.folder / "fortune_data.json"
        bad.write_text("{")
        with self.assertRaises(ValueError):
            await self.config.fortune_check()
        self.assertEqual(bad.read_text(), "{")
        self.download.assert_not_awaited()
