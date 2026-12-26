"""今日运势：本地目录负责开关与资源路径，上游包负责抽签绘图。

FORTUNE_PATH 指向项目 data/fortune（含主题图、字体、文案）。
命令与主题开关仍由上游 nonebot_plugin_fortune 处理。
"""

from pathlib import Path

from nonebot.log import logger

from src.community_plugins import keep_single_reply, load_community, set_defaults

_FORTUNE_PATH = Path(__file__).resolve().parents[3] / "data" / "fortune"
set_defaults(fortune_path=str(_FORTUNE_PATH), localstore_use_cwd=True)
try:
    _fortune = load_community("fortune")
except Exception as exc:
    logger.error(f"[fortune] 社区插件加载失败，已跳过（Bot 继续运行）: {exc!r}")
else:
    # 今日运势 / 抽签 / xx抽签 / 指定xx签自己会回。拦住后面的聊天。
    for _name in ("general_divine", "specific_divine", "limit_setting"):
        _matcher = getattr(_fortune, _name, None)
        if _matcher is None:
            logger.warning(f"[fortune] 未找到{_name}，这句话仍可能回两次")
            continue
        keep_single_reply(_matcher)
