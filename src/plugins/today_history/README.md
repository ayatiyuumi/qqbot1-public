# 历史上的今天（today_history）

查这一天（或指定月日）发生过的大事。需要显式命令，不自动推送。

参考社区 `nonebot-plugin-today-in-history` 的命令形态；数据走中文维基 Wikimedia REST，不整包接入、不配密钥。

<!-- command-catalog:start -->
## 命令与触发

本节由 `src/command_catalog.py` 生成。运行中 `/cmd today_history` 显示自己可用的普通入口；`/adm cmd today_history` 显示自己有角色权限的管理入口。菜单默认渲染为分页图片，末尾加 `文字` 可复制命令。`[参数]` 可省略，`a|b` 表示择一。

| 主命令与参数 | 功能 | 别名（参数相同） | 使用条件 |
|---|---|---|---|
| `/历史上的今天 [月-日]` | 查这一天发生过的大事；不写日期时用北京时间当天 | `/今日历史`、`/todayinhistory` | `today_history` 普通命令白名单 |

使用说明：

- 需要显式命令，不自动推送。数据来自中文维基 Wikimedia REST。同一会话默认 30 秒冷却。
<!-- command-catalog:end -->

## 说明

- `/历史上的今天` 用北京时间的当天。
- `/历史上的今天 10-31` 也可写成 `10.31`、`10/31`、`10月31日`。
- 卡片最多 6 条，偏近年份。同一会话默认 30 秒冷却。安静模式仍可主动查询。

## 源码阅读

第一次看代码可先读 [从零开始读代码](../../../docs/CODE_READING.md)，再看 [本插件的完整模块索引](../../../docs/SOURCE_INDEX.md#plugin-today-history)。
