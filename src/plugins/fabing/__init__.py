"""发病语录：本地目录包装并加载社区包 nonebot-plugin-random-stereotypes。

用法：发病 @某人（也可用 发电 / 发癫）；可写名字；未指定会追问。
不带斜杠也交给原插件。@ 机器人时只回这一次，聊天不再另写一段。
引用回复一条夸张舔狗/痴汉式文案，把对方昵称嵌进语录。

默认常开。冷却放宽；表情包可选（有 memes 时自动附带）。
加载失败时软失败：只打错误日志，不拖垮整个 Bot 启动。
"""

from nonebot.log import logger

from src.community_plugins import keep_single_reply, load_community, set_defaults

set_defaults(
    localstore_use_cwd=True,
    # 默认 1800s 太长，群里玩梗放宽
    stereotypes_cd=60,
    stereotypes_count=8,
    stereotypes_count_time=60,
    stereotypes_punish_count=12,
    stereotypes_cd_key_type="user",
    stereotypes_show_trigger_user_name=False,
    stereotypes_enable_meme=True,
    stereotypes_aliases=["发电", "发癫"],
    # 必须早于自然聊天（20），并且拦住它。加载后再校一次，避免配置没吃到。
    stereotypes_priority=15,
    stereotypes_block=True,
)


def _bind_plain_commands(matcher) -> None:
    """全局命令起始符只有斜杠。给发病补上不带斜杠的开头，参数仍走原命令。"""
    from nonebot.rule import TRIE_VALUE, TrieRule

    from nonebot_plugin_random_stereotypes.config import config as fabing_config

    words = ["发病", *sorted(fabing_config.stereotypes_aliases)]
    for word in words:
        TrieRule.add_prefix(word, TRIE_VALUE("", (word,)))
    keep_single_reply(matcher, priority=15)


try:
    _fabing = load_community("fabing")
except Exception as exc:
    logger.error(f"[fabing] 社区包加载失败（已跳过，Bot 继续启动）: {exc!r}")
else:
    _cmd = getattr(getattr(_fabing, "__main__", None), "cmd_stereotypes", None)
    if _cmd is None:
        logger.warning("[fabing] 未找到发病响应器，聊天仍可能自己编一段")
    else:
        _bind_plain_commands(_cmd)
