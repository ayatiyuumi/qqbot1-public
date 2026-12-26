# -*- coding: utf-8 -*-
"""准备抽签和谁艾特我兼容包与抽签资源。直接运行会下载资源并安装依赖。"""
from __future__ import annotations

import io
import json
import subprocess
import sys
import zipfile
from pathlib import Path
from urllib.request import urlopen, Request

if __package__:
    from .compat_wheel import build_wheel
else:
    from compat_wheel import build_wheel

PROJECT = Path(__file__).resolve().parents[1]
WHEELS = PROJECT / ".community-wheels"
FORTUNE_DATA = PROJECT / "data" / "fortune"
UA = {"User-Agent": "qqbot1-fortune-setup"}


def _get(url: str, timeout: int = 120) -> bytes:
    req = Request(url, headers=UA)
    with urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _download_wheel(name: str, version: str) -> tuple[dict, bytes]:
    release = json.loads(_get(f"https://pypi.org/pypi/{name}/{version}/json"))
    asset = next(u for u in release["urls"] if u["filename"].endswith("-py3-none-any.whl"))
    return asset, _get(asset["url"])


def _fortune_patches() -> dict:
    old = "ttfront = ImageFont.truetype(fontPath[\"title\"], font_size)\n    font_length = ttfront.getsize(title)"
    new = (
        "ttfront = ImageFont.truetype(fontPath[\"title\"], font_size)\n"
        "    if hasattr(ttfront, \"getsize\"):\n"
        "        font_length = ttfront.getsize(title)\n"
        "    else:\n"
        "        bbox = ttfront.getbbox(title) or (0, 0, 0, 0)\n"
        "        font_length = (bbox[2] - bbox[0], bbox[3] - bbox[1])"
    )
    patch = PROJECT / "scripts" / "patches" / "nonebot_plugin_fortune_config.py"
    return {
        "nonebot_plugin_fortune/config.py": patch.read_bytes(),
        "nonebot_plugin_fortune/utils.py": (old, new),
    }


def build_fortune_wheel() -> Path:
    name, version = "nonebot-plugin-fortune", "0.4.12"
    asset, content = _download_wheel(name, version)
    output = build_wheel(
        name, version, asset, content, WHEELS,
        changes={
            "pillow": "pillow>=9.0.0", "httpx": "httpx>=0.23.0", "aiofiles": "aiofiles>=0.8.0",
            "nonebot-plugin-apscheduler": "nonebot-plugin-apscheduler>=0.2.0",
        },
        patches=_fortune_patches(),
        notes=[
            "config.py: pydantic.v1, fortune_auto_update disabled by default, local rule migration",
            "utils.py: ImageFont.getsize with getbbox fallback for Pillow>=10",
        ],
    )
    print("Prepared", output.name)
    return output


def build_who_at_me_wheel() -> Path:
    name, version = "nonebot-plugin-who-at-me", "0.3.3"
    asset, content = _download_wheel(name, version)
    output = build_wheel(
        name, version, asset, content, WHEELS,
        changes={"pydantic": "pydantic>=2,<3", "black": None}, patches={},
    )
    print("Prepared", output.name)
    return output


THEMES = [
    "amazing_grace", "arknights", "asoul", "azure", "dc4", "einstein", "genshin",
    "granblue_fantasy", "hololive", "hoshizora", "liqingge", "onmyoji", "pcr",
    "pretty_derby", "punishing", "sakura", "summer_pockets", "sweet_illusion",
    "touhou", "touhou_lostword", "touhou_old", "warship_girls_r",
]


def prepare_fortune_resources(wheel: Path) -> None:
    FORTUNE_DATA.mkdir(parents=True, exist_ok=True)
    img_dir = FORTUNE_DATA / "img"
    img_dir.mkdir(parents=True, exist_ok=True)
    # copy font + fortune copywriting from installed/built wheel
    with zipfile.ZipFile(wheel) as zf:
        for entry in zf.namelist():
            if "/resource/font/" in entry or "/resource/fortune/" in entry:
                if entry.endswith("/"):
                    continue
                rel = entry.split("/resource/", 1)[1]
                dest = FORTUNE_DATA / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                if not dest.exists():
                    dest.write_bytes(zf.read(entry))
            elif entry.endswith("/resource/specific_rules.json"):
                dest = FORTUNE_DATA / "specific_rules.json"
                if not dest.exists():
                    dest.write_bytes(zf.read(entry))
    # download theme zips if missing
    for theme in THEMES:
        theme_dir = img_dir / theme
        if theme_dir.exists() and any(theme_dir.iterdir()):
            continue
        url = f"https://github.com/MinatoAquaCrews/nonebot_plugin_fortune/releases/download/v0.4.10/{theme}.zip"
        print("Downloading theme", theme)
        data = _get(url, timeout=180)
        theme_dir.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            # zip may contain theme/frame_*.jpg or just frames
            for entry in zf.namelist():
                if entry.endswith("/") or entry.startswith("__MACOSX"):
                    continue
                name = Path(entry).name
                if not name:
                    continue
                (theme_dir / name).write_bytes(zf.read(entry))
    print("Fortune resources ready at", FORTUNE_DATA)


def main() -> None:
    WHEELS.mkdir(exist_ok=True)
    fortune = build_fortune_wheel()
    who = build_who_at_me_wheel()
    prepare_fortune_resources(fortune)
    # install packages via pip
    cmd = [
        sys.executable, "-m", "pip", "install",
        "--find-links", str(WHEELS),
        str(fortune), str(who),
        "nonebot-plugin-antirecall==0.1.4",
        "peewee>=3.14.4",
    ]
    subprocess.run(cmd, check=True, cwd=PROJECT)
    subprocess.run([sys.executable, "-m", "pip", "check"], check=True, cwd=PROJECT)
    print("INSTALL_OK")


if __name__ == "__main__":
    main()
