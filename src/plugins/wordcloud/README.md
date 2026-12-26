# 群聊词云（wordcloud）

接入 [nonebot-plugin-wordcloud](https://github.com/he0119/nonebot-plugin-wordcloud) 0.11.1，使用 ChatRecorder + ORM SQLite 保存收到的消息并生成词云。可按今日、昨日、本周等周期查询，也可设置定时推送。

默认图片 1920×1200，黑色背景；时区 Asia/Shanghai，不记录机器人自己发送的消息。`WORDCLOUD_WIDTH`、`WORDCLOUD_HEIGHT`、`WORDCLOUD_BACKGROUND_COLOR` 等配置可在 `.env.prod` 覆盖，改后重启。

词云从接入后收到的消息开始积累，不自动导入 `message_dashboard` 旧数据库。群开关暂停响应和定时发送，ChatRecorder 的被动记录仍继续进行；如需停止整个记录组件，需要全局关闭相关插件并重启。

消息记录、定时设置等模型使用共享的 `data/nonebot_plugin_orm/db.sqlite3`，各组件使用自己的数据表；词云轮廓存放在 `data/nonebot_plugin_wordcloud/`，也属于运行数据。首次部署先执行 `scripts/check_community_plugins.py --initialize-database` 完成数据库迁移。已有默认数据库使用正常 upgrade，不执行开发用的清空重建。

轮廓和定时任务管理沿用上游的群管理员、群主或 `SUPERUSERS` 权限，不使用本项目 `admin_roles.json` 的管理角色。`--default` 修改默认轮廓属于超级用户操作。查询别人的消息也受上游权限控制。

管理名为 `wordcloud`：支持全局/本群开关、普通命令白名单和 `/cmd wordcloud`。定时推送发送前检查本群禁用与安静模式；使用 ContextVar 限定作用范围，其他插件的发送不受影响。

<!-- command-catalog:start -->
## 命令与触发

本节由 `src/command_catalog.py` 生成。运行中 `/cmd wordcloud` 显示自己可用的普通入口；`/adm cmd wordcloud` 显示自己有角色权限的管理入口。菜单默认渲染为分页图片，末尾加 `文字` 可复制命令。`[参数]` 可省略，`a|b` 表示择一。

| 主命令与参数 | 功能 | 别名（参数相同） | 使用条件 |
|---|---|---|---|
| `/词云 [今日\|昨日\|本周\|上周\|本月\|上月\|年度\|历史]` | 从接入后记录的消息生成词云 | — | `wordcloud` 普通命令白名单；仅群聊 |
| `/今日词云` | 生成本群今日词云 | 同上 | `wordcloud` 普通命令白名单；仅群聊 |
| `/我的今日词云` | 生成自己的今日词云 | 同上 | `wordcloud` 普通命令白名单；仅群聊 |
| `/历史词云 2026-01-01` | 查某一天，也可以用 ~ 分隔起止时间 | 同上 | `wordcloud` 普通命令白名单；仅群聊 |
| `/设置词云形状 [图片]` | 设置本群词云的轮廓图片 | — | 群管理、群主或 SUPERUSERS，另需`wordcloud` 普通命令白名单；仅群聊 |
| `/删除词云形状` | 恢复本群词云默认轮廓 | — | 群管理、群主或 SUPERUSERS，另需`wordcloud` 普通命令白名单；仅群聊 |
| `/词云定时发送 --action 开启 每日 23:00` | 设置定时词云，支持每日/每周/每月/每年 | — | 群管理、群主或 SUPERUSERS，另需`wordcloud` 普通命令白名单；仅群聊 |
| `/开启词云每日定时发送 23:00` | 开启每日词云推送，时间为北京时间 | 同上 | 群管理、群主或 SUPERUSERS，另需`wordcloud` 普通命令白名单；仅群聊 |
| `/关闭词云每日定时发送` | 关闭每日词云推送 | 同上 | 群管理、群主或 SUPERUSERS，另需`wordcloud` 普通命令白名单；仅群聊 |
| `/词云每日定时发送状态` | 查看每日词云推送设置 | 同上 | 群管理、群主或 SUPERUSERS，另需`wordcloud` 普通命令白名单；仅群聊 |

触发或后台行为：

- 自动记录收到的消息；设置定时任务后自动生成并发送词云。

使用说明：

- 新数据库从接入后积累消息，不自动导入旧监控台历史。
- 轮廓和定时管理使用上游的群管理员/群主或 SUPERUSERS 权限；本群禁用或安静时跳过定时推送。

实际管理命令直接发送，不带 `/adm` 前缀，内部仍按角色校验。`/adm cmd` 仅查看管理菜单，不执行管理操作；普通命令白名单与管理员角色独立。群开关和安静模式仍可能暂停响应。
<!-- command-catalog:end -->

## 源码阅读

第一次看代码可先读 [从零开始读代码](../../../docs/CODE_READING.md)，再看 [本插件的完整模块索引](../../../docs/SOURCE_INDEX.md#plugin-wordcloud)。入口、配置、网络请求和处理函数的职责分别列在索引中；功能与配置仍以本页说明为准。
