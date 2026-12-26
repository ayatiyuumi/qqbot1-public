"""离线生成帮助菜单样例，便于调整卡片和表格后检查实际排版。

使用演示模型、演示白名单和角色；只检查源码目录是否启用，不读取真实配置，
不启动 NoneBot、浏览器或外部服务，也不向 QQ 发送消息。
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))

from PIL import Image, ImageDraw, ImageFont

from src.bot_core.help_image import render_help_images
from src.command_catalog import build_command_menu


# 所有 QQ 权限、模型名称和会话来自脚本的合成样例，不加载真实插件或读取生产密钥。
# 输出 PNG、文字、索引和联系表，供字体/布局校验；只清理本脚本约定的旧页文件。
def preview(output: Path) -> list[dict]:
    output.mkdir(parents=True, exist_ok=True)
    plugin_root = PROJECT / "src/plugins"
    options = dict(
        is_group=True,
        enabled=lambda name: name == "echo" or (plugin_root / name / "__init__.py").is_file(),
        ordinary_visible=lambda name, user_id: True,
        has_role=lambda user_id, role: role in {"ai_memory", "plugin_manager", "subscriptions", "group_settings"},
        models=("demo",),
    )
    queries = (
        ("help", {"overview": True}),
        ("cmd", {}),
        ("media", {"topic": "图片"}),
        ("image-store", {"topic": "image_store"}),
        ("admin-cmd", {"admin_only": True}),
        ("admin-twitter", {"admin_only": True, "topic": "twitter"}),
        ("admin-group", {"admin_only": True, "topic": "group_settings"}),
    )
    manifest = []
    for name, query in queries:
        menu = build_command_menu("preview-user", **options, **query)
        pages = render_help_images(menu.text, menu=menu)
        paths = []
        for index, page in enumerate(pages, start=1):
            path = output / f"{name}-{index:02d}.png"
            path.write_bytes(page.image)
            paths.append(path.name)
        # 只清理本脚本在同一输出目录生成的旧分页，防止上次 7 页的样例残留。
        for stale in output.glob(f"{name}-[0-9][0-9].png"):
            if stale.name not in paths and stale.is_file() and stale.resolve().parent == output.resolve():
                stale.unlink()
        (output / f"{name}.txt").write_text(menu.text, encoding="utf-8")
        manifest.append(dict(name=name, title=menu.title, layout=menu.layout, pages=paths))
    (output / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    # 缩略总览仅用来比较层次和配色；细字请查看每页原图。
    tiles = []
    for entry in manifest:
        with Image.open(output / entry["pages"][0]) as original:
            sample = original.convert("RGB")
            sample.thumbnail((340, 567))
        tile = Image.new("RGB", (364, 610), "#FFFFFF")
        tile.paste(sample, ((364 - sample.width) // 2, 30))
        ImageDraw.Draw(tile).text((12, 8), entry["name"], fill="#34445D", font=ImageFont.load_default())
        tiles.append(tile)
    columns = 3
    sheet = Image.new("RGB", (columns * 384 + 20, ((len(tiles) + columns - 1) // columns) * 630 + 20), "#DFE6F1")
    for index, tile in enumerate(tiles):
        sheet.paste(tile, (20 + index % columns * 384, 20 + index // columns * 630))
    sheet.save(output / "contact-sheet.png")
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=PROJECT / "artifacts/help-card-preview")
    args = parser.parse_args()
    for entry in preview(args.output_dir.resolve()):
        print(f"{entry['name']}: {len(entry['pages'])} 页")
    print(f"图片已保存：{args.output_dir.resolve()}")
