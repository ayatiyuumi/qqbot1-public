# 跟随撤回（follow_withdraw）

接入 [nonebot-plugin-follow-withdraw](https://github.com/CMHopeSunshine/nonebot-plugin-follow-withdraw) `0.2.0`。

**行为**：用户撤回触发命令的那条消息时，Bot 自动撤回对应回复（可撤多条）。

**管理命令**：`清除消息记录`（仅超级用户）清空本插件缓存的消息 ID。

默认常开；可用 `/group switch 关 follow_withdraw` 按群关闭。依赖 `nonebot-plugin-datastore`。

配置（可选，写在 `.env.prod`）：

- `FOLLOW_WITHDRAW_ALL=true` — 撤回所有关联回复（默认 true）
- `FOLLOW_WITHDRAW_INTERVAL=0.5` — 多条撤回间隔秒
- `FOLLOW_WITHDRAW_PLUGIN_BLACKLIST=[]` — 不跟随的插件名列表

<!-- command-catalog:start -->
## 命令与触发

本节由 `src/command_catalog.py` 生成。运行中 `/cmd follow_withdraw` 显示自己可用的普通入口；`/adm cmd follow_withdraw` 显示自己有角色权限的管理入口。菜单默认渲染为分页图片，末尾加 `文字` 可复制命令。`[参数]` 可省略，`a|b` 表示择一。

| 主命令与参数 | 功能 | 别名（参数相同） | 使用条件 |
|---|---|---|---|
| `/清除消息记录` | 清空本插件记录的消息 ID | — | SUPERUSERS，另需`follow_withdraw` 普通命令白名单 |

触发或后台行为：

- 用户撤回命令消息时，Bot 跟随撤回自己的回复。

使用说明：

- 默认常开；按群关闭用 /group switch 关 follow_withdraw。
- 多条回复按 FOLLOW_WITHDRAW_INTERVAL 间隔撤回。

实际管理命令直接发送，不带 `/adm` 前缀，内部仍按角色校验。`/adm cmd` 仅查看管理菜单，不执行管理操作；普通命令白名单与管理员角色独立。群开关和安静模式仍可能暂停响应。
<!-- command-catalog:end -->
