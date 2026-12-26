"""安装本项目选用的社区插件，保留 Python 3.14 的兼容依赖。

从 PyPI 下载指定版本。核对 SHA256 后应用 PATCHES 和 SOURCE_PATCHES 中明确列出的改动。
本地版本加 +qqbot1.1，pip check 也能准确区分它们，避免靠 --no-deps 隐藏冲突。
迁移到新电脑时，在项目目录执行 .venv/Scripts/python scripts/install_community_plugins.py。

依赖安装工具：build_compat_wheel 生成有来源记录的兼容wheel，main 调用当前Python环境安装。执行会访问网络并改变依赖环境，与检查脚本的只读用途不同。
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys
from urllib.request import urlopen

if __package__:
    from .compat_wheel import build_wheel
else:
    from compat_wheel import build_wheel

PROJECT = Path(__file__).resolve().parents[1]
WHEELS = PROJECT / ".community-wheels"
PATCHES = {
    "PicImageSearch": ("3.12.11", {"lxml": "lxml>=5.4,<7"}),
    "ELF-RSS": ("2.6.25", {
        "Pillow": "Pillow>=10.4,<13",
        "tenacity": "tenacity>=9.1.2,<10",
    }),
    "nonebot-plugin-multincm": ("1.3.1.post1", {
        "nonebot-plugin-htmlrender": "nonebot-plugin-htmlrender>=0.4.0,<0.5.0",
        "cachetools": "cachetools>=5.5.0,<6.0.0",
    }),
    "nonebot-plugin-what2eat": ("0.3.6", {
        "nonebot-plugin-apscheduler": "nonebot-plugin-apscheduler>=0.2.0",
        "httpx": "httpx>=0.23.0",
        "aiofiles": "aiofiles>=0.8.0",
    }),
}


# 文件名对应一个或多个旧、新代码片段。缺少替换点时停止生成。
SOURCE_PATCHES = {
    "nonebot-plugin-multincm": {
        "nonebot_plugin_multincm/interaction/commands/resolve.py": (
            'aliases={"resolve", "parse", "get"}',
            'aliases={"resolve", "parse"}',
        ),
    },
    "nonebot-plugin-what2eat": {
        "nonebot_plugin_what2eat/config.py": (
            "from pydantic import BaseModel, Extra",
            "from pydantic.v1 import BaseModel, Extra",
        ),
        "nonebot_plugin_what2eat/__init__.py": (
            (
                (
                    "from nonebot_plugin_apscheduler import scheduler\n\n"
                    "from .data_source import eating_manager\n"
                    "from .utils import Meals, save_cq_image\n\n"
                    'require("nonebot_plugin_apscheduler")'
                ),
                (
                    'require("nonebot_plugin_apscheduler")\n'
                    "from nonebot_plugin_apscheduler import scheduler  # isort:skip\n\n"
                    "from .data_source import eating_manager\n"
                    "from .utils import Meals, save_cq_image"
                ),
            ),
            (
                'show_group_menu = on_command(\n'
                '    "菜单", aliases={"群菜单", "查看菜单"}, permission=GROUP, priority=15, block=True)'
                ,
                'show_group_menu = on_command(\n'
                '    "群菜单", aliases={"查看菜单"}, permission=GROUP, priority=15, block=True)'
                ,
            ),
        ),
    },
}

def build_compat_wheel(name: str, version: str, changes: dict[str, str]) -> Path:
    """下载来源信息和原包，校验和打包由共享的离线构建步骤完成。"""
    with urlopen(f"https://pypi.org/pypi/{name}/{version}/json", timeout=30) as response:
        release = json.load(response)
    asset = next(item for item in release["urls"] if item["filename"].endswith("-py3-none-any.whl"))
    with urlopen(asset["url"], timeout=60) as response:
        content = response.read()
    output = build_wheel(
        name, version, asset, content, WHEELS,
        changes=changes, patches=SOURCE_PATCHES.get(name, {}),
    )
    print(f"Prepared {name} {version}+qqbot1.1")
    return output


# 执行后会安装/构建声明的社区依赖，属于环境修改脚本，不要当成单纯语法检查运行。
def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepare-only", action="store_true")
    args = parser.parse_args()
    WHEELS.mkdir(exist_ok=True)
    for name, (version, changes) in PATCHES.items():
        build_compat_wheel(name, version, changes)
    pyncm_wheels = list(WHEELS.glob("pyncm-*.whl"))
    if not pyncm_wheels:
        raise SystemExit(
            "missing .community-wheels/pyncm-*.whl; build with: "
            "pip wheel --no-deps -w .community-wheels "
            '"pyncm @ git+https://github.com/Code-MonkeyZhang/pyncm.git"'
        )
    if not args.prepare_only:
        subprocess.run([sys.executable, "-m", "pip", "install", "--find-links", str(WHEELS),
                        "--only-binary=lxml,Pillow", "-e", str(PROJECT)], check=True, cwd=PROJECT)
        subprocess.run([sys.executable, "-m", "pip", "check"], check=True, cwd=PROJECT)


if __name__ == "__main__":
    main()
