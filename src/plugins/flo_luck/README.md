# 今日人品（flo_luck）

接入 [nonebot-plugin-flo-luck](https://github.com/Florenz0707/nonebot-plugin-flo-luck) `0.2.1`。

**命令**：`/jrrp` 今日幸运值；`/jrrp.today` 今日全员平均；`/jrrp.week` `/jrrp.month` `/jrrp.year` `/jrrp.all` 个人区间平均；`/jrrp.rank` 当日排行；`/jrrp.help` 帮助。

超级用户：`/jrrp.add` `/jrrp.del` `/jrrp.check` 管理特殊列表。

默认常开；按群关闭用 `/group switch 关 flo_luck`。与 fortune 运势图相互独立（数字人品 vs 抽签图）。

<!-- command-catalog:start -->
## 命令与触发

本节由 `src/command_catalog.py` 生成。运行中 `/cmd flo_luck` 显示自己可用的普通入口；`/adm cmd flo_luck` 显示自己有角色权限的管理入口。菜单默认渲染为分页图片，末尾加 `文字` 可复制命令。`[参数]` 可省略，`a|b` 表示择一。

| 主命令与参数 | 功能 | 别名（参数相同） | 使用条件 |
|---|---|---|---|
| `/jrrp` | 查看今日幸运值（0–100） | — | `flo_luck` 普通命令白名单 |
| `/jrrp.help` | 查看人品命令帮助 | 同上 | `flo_luck` 普通命令白名单 |
| `/jrrp.today` | 查看今日全员平均幸运值 | — | `flo_luck` 普通命令白名单 |
| `/jrrp.week` | 查看本周个人平均幸运值 | — | `flo_luck` 普通命令白名单 |
| `/jrrp.month` | 查看本月个人平均幸运值 | — | `flo_luck` 普通命令白名单 |
| `/jrrp.year` | 查看今年个人平均幸运值 | — | `flo_luck` 普通命令白名单 |
| `/jrrp.all` | 查看全部记录的平均幸运值 | — | `flo_luck` 普通命令白名单 |
| `/jrrp.rank` | 查看自己今日幸运值排行 | — | `flo_luck` 普通命令白名单 |
| `/jrrp.add QQ号 [-g 问候] [-b 下限] [-t 上限]` | 将用户加入特殊列表 | — | SUPERUSERS，另需`flo_luck` 普通命令白名单 |
| `/jrrp.del 条目ID` | 从特殊列表移除 | — | SUPERUSERS，另需`flo_luck` 普通命令白名单 |
| `/jrrp.check` | 查看特殊列表 | — | SUPERUSERS，另需`flo_luck` 普通命令白名单 |

使用说明：

- 默认常开；与 fortune 抽签图独立；数据经 localstore 存项目目录。

实际管理命令直接发送，不带 `/adm` 前缀，内部仍按角色校验。`/adm cmd` 仅查看管理菜单，不执行管理操作；普通命令白名单与管理员角色独立。群开关和安静模式仍可能暂停响应。
<!-- command-catalog:end -->
