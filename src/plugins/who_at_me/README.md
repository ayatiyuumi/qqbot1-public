# 谁艾特我（who_at_me）

接入 [nonebot-plugin-who-at-me](https://github.com/SEAFHMC/nonebot-plugin-who-at-me) `0.3.3+qqbot1.1`。

**命令**：`谁艾特我`；`/清除数据库` `/clear_db` `/已阅`；`/清除全部数据库`（SUPERUSERS）。

需 NapCat 合并转发。库：`data/who@me`。管理名 `who_at_me`。

<!-- command-catalog:start -->
## 命令与触发

本节由 `src/command_catalog.py` 生成。运行中 `/cmd who_at_me` 显示自己可用的普通入口；`/adm cmd who_at_me` 显示自己有角色权限的管理入口。菜单默认渲染为分页图片，末尾加 `文字` 可复制命令。`[参数]` 可省略，`a|b` 表示择一。

| 主命令与参数 | 功能 | 别名（参数相同） | 使用条件 |
|---|---|---|---|
| `谁艾特我` | 合并转发查看近期谁 @ / 回复过你 | `谁@我` | 公开查看 |
| `/清除数据库` | 清除自己的被艾特记录 | `/clear_db`、`/db_clear`、`/已阅` | `who_at_me` 普通命令白名单 |
| `/清除全部数据库` | 清空全部被艾特记录 | `/clear_all`、`/db_clear --purge` | SUPERUSERS，另需`who_at_me` 普通命令白名单 |

触发或后台行为：

- 自动旁听群内 @ 与回复；本群关闭 who_at_me 时不写库。

使用说明：

- 需要协议端支持合并转发；默认保留约 3 天。

实际管理命令直接发送，不带 `/adm` 前缀，内部仍按角色校验。`/adm cmd` 仅查看管理菜单，不执行管理操作；普通命令白名单与管理员角色独立。群开关和安静模式仍可能暂停响应。
<!-- command-catalog:end -->
