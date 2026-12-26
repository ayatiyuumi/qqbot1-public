# 棋类游戏（boardgame）

接入 [nonebot-plugin-boardgame](https://github.com/noneplugin/nonebot-plugin-boardgame) `0.4.1`。

依赖 `nonebot-plugin-htmlrender==0.4.0`（Playwright 渲染棋盘）。本机需已安装 Chromium（`playwright install chromium`）。

在群里 @机器人 后发 `五子棋` / `围棋` / `黑白棋`，或 `/boardgame -r gomoku|go|othello`；加 `--white` 后手。

开局后可以发送 `落子 A1` 或 `/落子 A1`。其他操作有 `/查看棋局`、`/悔棋`、`/结束下棋`；黑白棋可 `/跳过回合`。超时或结束后可用 `/重载五子棋棋局` 等恢复。

默认常开，每个群同时只能有一局。普通聊天里提到棋名不会开局。无斜杠写法同样检查插件白名单和本群开关。按群关闭用 `/group switch 关 boardgame`。

<!-- command-catalog:start -->
## 命令与触发

本节由 `src/command_catalog.py` 生成。运行中 `/cmd boardgame` 显示自己可用的普通入口；`/adm cmd boardgame` 显示自己有角色权限的管理入口。菜单默认渲染为分页图片，末尾加 `文字` 可复制命令。`[参数]` 可省略，`a|b` 表示择一。

| 主命令与参数 | 功能 | 别名（参数相同） | 使用条件 |
|---|---|---|---|
| `/boardgame [-r 规则] [--white]` | 先 @机器人 再发起棋局。规则 gomoku/go/othello，--white 后手 | — | `boardgame` 普通命令白名单；仅群聊 |
| `/落子 坐标` | 棋局中发送 /落子 A1 或 落子 A1 | — | `boardgame` 普通命令白名单；仅群聊 |
| `/显示棋盘` | 显示当前棋局 | `/显示棋局`、`/查看棋盘`、`/查看棋局` | `boardgame` 普通命令白名单；仅群聊 |
| `/悔棋` | 撤销上一手 | — | `boardgame` 普通命令白名单；仅群聊 |
| `/跳过` | 跳过回合（仅黑白棋） | `/跳过回合` | `boardgame` 普通命令白名单；仅群聊 |
| `/结束下棋` | 结束当前棋局 | `/结束游戏`、`/结束象棋` | `boardgame` 普通命令白名单；仅群聊 |
| `/重载棋局 [-r 规则]` | 恢复中断的棋局 | `/恢复棋局` | `boardgame` 普通命令白名单；仅群聊 |

触发或后台行为：

- @机器人 +「五子棋」「围棋」「黑白棋」也可开局（可带先手/后手）。
- 超时或结束后可用「重载五子棋棋局」等恢复。普通聊天提到棋名不会开局。

使用说明：

- 默认常开；需 @机器人 发起；依赖 htmlrender/Playwright 出图；一群同时一局。
<!-- command-catalog:end -->
