"""今天吃/喝什么：本地目录开关，资源路径，再按包名加载。

WHAT2EAT_PATH 指向项目 data/what2eat（菜单/饮品/问候与配图）。
默认常开；吃饭小助手需群管开启；不自动联网更新文本资源。
"""

from pathlib import Path

from nonebot.log import logger

from src.community_plugins import keep_single_reply, load_community, set_defaults

_WHAT2EAT_PATH = Path(__file__).resolve().parents[3] / "data" / "what2eat"
set_defaults(
    what2eat_path=str(_WHAT2EAT_PATH),
    what2eat_auto_update=False,
    localstore_use_cwd=True,
)

try:
    _what2eat = load_community("what2eat")
except Exception as exc:
    logger.error(f"[what2eat] 社区插件加载失败，已跳过（Bot 继续运行）: {exc!r}")
else:
    # 今天吃什么 / 今天喝什么自己会回。拦住后面的聊天，避免同一句回两次。群里 @ 机器人时不走本插件，改由聊天接。
    for _name in ("what2eat", "what2drink"):
        _matcher = getattr(_what2eat, _name, None)
        if _matcher is None:
            logger.warning(f"[what2eat] 未找到{_name}，这句话仍可能回两次")
            continue
        keep_single_reply(_matcher)
