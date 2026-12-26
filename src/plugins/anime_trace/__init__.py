"""动漫/Galgame 角色识别：本地目录负责开关，上游包负责实际识别。

阅读顺序：先设定默认前缀，再加载上游插件，最后替换它的触发规则。
实际上传图片和识别角色仍由上游执行；本文件只把入口限制为完整命令。
"""

import re
from nonebot.adapters.onebot.v11 import MessageEvent
from nonebot.rule import Rule
from nonebot.log import logger

from src.community_plugins import load_community, set_defaults

# 使用明确的 /识别角色 入口，避免上游默认的 # 加任意“人物”误触发普通聊天。
set_defaults(animetrace_cmd="/", animetrace_keyword={"识别角色"}, animetrace_priority=4)
try:
    load_community("anime_trace")
except Exception as exc:
    logger.error(f"[anime_trace] 社区插件加载失败，已跳过（Bot 继续运行）: {exc!r}")
else:

    from nonebot_plugin_anime_trace import acg_trace, conf


    # 把上游宽泛关键词匹配收紧为完整命令形式，普通消息同时出现关键词/网址时不自动上传图片。
    # 规则只判断是否匹配，缺图等待与角色查询仍使用已加载的上游处理器。
    async def _role_command(event: MessageEvent) -> bool:
        # 上游的关键词规则允许关键词散落在整条消息中，这里收紧为完整命令。
        # 配置过自定义前缀/关键词时仍使用用户的值；图片本身不进入纯文本匹配。
        keywords = "|".join(re.escape(word) for word in conf.animetrace_keyword if word)
        if not keywords:
            return False
        pattern = re.escape(conf.animetrace_cmd) + rf"\s*(?:{keywords})(?:\s*(?:gal|动漫))?\s*"
        return re.fullmatch(pattern, event.message.extract_plain_text().strip()) is not None


    acg_trace.rule = Rule(_role_command)
