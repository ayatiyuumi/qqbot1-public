"""按群设置插件（group_settings）

功能
----
1. 按群运行时插件开关：每个群可独立关闭/开启插件，立即生效，无需重启。
2. 安静模式：设置指定时长或夜间时段的免打扰，暂停非必要自动消息和推送。
3. 跨插件共享接口：供后台推送插件（steam_monitor、twitter_monitor 等）检查本群状态。

命令
----
/本群设置              查看本群当前设置状态
/group switch 关|开 插件名    在本群关闭/开启指定插件（需 group_settings 角色）
/group switch 列表           查看本群已关闭的插件
/group quiet [时长]           设置安静模式（/group quiet 2小时、/group quiet 30分钟、/group quiet 夜间、/group quiet cancel）

设计要点
--------
- 管理类插件（group_settings、plugin_manager、whitelist）不可被关闭。
- 安静模式下，白名单中的插件（如 ai_chat、image_store、game_party 等命令类插件）
  不受影响；自动推送类插件（steam_monitor、twitter_monitor、bilibili_monitor、
  oopz_monitor、repeat_machine 等）会被拦截。
- 安静模式支持指定时长（自动过期）和夜间时段（每日重复）。
- 通过 run_preprocessor 拦截，不修改插件本身。
- 权限：group_settings 角色可管理，普通查看遵循插件命令白名单。
- 持久化到 group_settings.json：重启不丢。

跨插件共享接口（供后台推送插件调用）
-----------------------------------
from src.group_settings_access import should_skip_push

# 在后台推送前检查安静及本群禁用；只读配置，不加载群设置响应器。
if should_skip_push(group_id, "steam_monitor"):
    continue  # 跳过该群

代码结构
--------
- config.py   文件路径、常量、数据读写、跨插件共享接口
- handlers.py 命令注册、run_preprocessor、后台清理
"""

# 按依赖顺序导入
from . import config  # noqa: F401
from . import handlers  # noqa: F401
