"""处理 B站和 X 的订阅摘要开关，避免两个插件维护两份相同逻辑。

插件入口先完成管理员授权，再把配置模块、平台名称和命令尾部交给 handle_setting。
本函数只解析“开/关/状态 [群号]”，读写该平台配置，并结束当前响应器；不注册命令。
群聊省略群号时使用当前群，私聊必须填写群号。
"""
from src.bot_core.interaction_text import cute_reply
from src.bot_core.qq_ids import parse_qq_number

from nonebot.adapters.onebot.v11 import GroupMessageEvent
from src.bot_core.subscription_digest import policy


async def handle_setting(config, label, event, matcher, text):
    """config 需提供 _load_config/_save_config；matcher.finish 会终止本次处理。"""
    # 先确定动作与目标群，避免参数错误时提前修改配置。
    parts = text.split()
    if not parts or len(parts) > 2 or parts[0] not in {"开", "关", "状态"}:
        await matcher.finish(cute_reply(f"用法：/{label} digest 开|关|状态 [群号]", "usage"))
    if len(parts) == 2:
        number = parse_qq_number(parts[1])
        if number is None:
            await matcher.finish(cute_reply("请填写有效的群号。", "usage"))
            return
        gid = str(number)
    else:
        if not isinstance(event, GroupMessageEvent):
            await matcher.finish(cute_reply("私聊请指定群号。", "usage"))
        gid = str(event.group_id)
    # “状态”只读；开关保存到 digest_groups，下一轮入队时按群采用新规则。
    cfg = config._load_config()
    if parts[0] != "状态":
        cfg.setdefault("digest_groups", {})[str(gid)] = parts[0] == "开"
        config._save_config(cfg)
    enabled, window, maximum = policy(cfg, gid)
    await matcher.finish(cute_reply(f"群 {gid} 的订阅摘要：{'开启' if enabled else '关闭'}。\n"
                         f"合并窗口 {window} 秒，每份最多 {maximum} 条，同一来源合并；单条仍完整发送。", "info"))
