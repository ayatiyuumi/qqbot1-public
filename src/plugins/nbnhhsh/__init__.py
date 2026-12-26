# -*- coding: utf-8 -*-
"""缩写翻译（能不能好好说话）：本地目录包装并加载社区包。

只响应 /nbnhhsh、/好好说话、/hhsh、/缩写。
「xx是啥」「xx什么意思」和自动划词都不再回复。
结果默认出图防风控。
"""

from nonebot.log import logger

from src.community_plugins import load_community, set_defaults

set_defaults(
    localstore_use_cwd=True,
    nbnhhsh_auto=False,
    nbnhhsh_auto_min_len=2,
    nbnhhsh_timeout=10,
    nbnhhsh_text2pic=True,
)

try:
    load_community("nbnhhsh")
except Exception as exc:
    logger.error(f"[nbnhhsh] 社区插件加载失败，已跳过（Bot 继续运行）: {exc!r}")
else:
    try:
        from nonebot_plugin_nbnhhsh import handlers as _hhsh

        # 上游在导入时就挂了旁听。这里拆掉，避免普通句子误触发。
        _hhsh.question_matcher.destroy()
        _hhsh.auto_matcher.destroy()

        _upstream_help = _hhsh._build_help

        def _command_only_help() -> str:
            lines = [
                line
                for line in _upstream_help().splitlines()
                if not line.startswith(("自然语言：", "自动划词："))
            ]
            lines.append("只响应斜杠命令，普通聊天不会自动查询。")
            return "\n".join(lines)

        _hhsh._build_help = _command_only_help
        logger.info("[nbnhhsh] 已关闭疑问句旁听和自动划词，仅命令触发")
    except Exception as exc:
        logger.warning(f"[nbnhhsh] 关闭旁听失败（命令仍可用）: {exc!r}")
