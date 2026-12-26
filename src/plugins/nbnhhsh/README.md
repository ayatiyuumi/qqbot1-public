# 缩写翻译（nbnhhsh）

接入 [nonebot-plugin-nbnhhsh](https://github.com/ByteColtX/nonebot-plugin-nbnhhsh) `0.2.3`。

**命令**：`/nbnhhsh yyds`（别名 `/好好说话` `/hhsh` `/缩写`）；`/nbnhhsh submit 缩写 释义`。

只响应这些命令。普通聊天里的「yyds是什么」「A50是啥」不会再触发。结果默认出图。数据来自神奇海螺试验场。

<!-- command-catalog:start -->
## 命令与触发

本节由 `src/command_catalog.py` 生成。运行中 `/cmd nbnhhsh` 显示自己可用的普通入口；`/adm cmd nbnhhsh` 显示自己有角色权限的管理入口。菜单默认渲染为分页图片，末尾加 `文字` 可复制命令。`[参数]` 可省略，`a|b` 表示择一。

| 主命令与参数 | 功能 | 别名（参数相同） | 使用条件 |
|---|---|---|---|
| `/nbnhhsh 缩写` | 翻译拼音首字母缩写 | `/好好说话`、`/hhsh`、`/缩写` | `nbnhhsh` 普通命令白名单 |
| `/nbnhhsh help` | 查看缩写命令帮助 | 同上 | `nbnhhsh` 普通命令白名单 |
| `/nbnhhsh submit 缩写 释义` | 提交缩写释义（需审核） | `/提交` | `nbnhhsh` 普通命令白名单 |

使用说明：

- 只响应 /nbnhhsh、/好好说话、/hhsh、/缩写；「xx是啥」这类普通句子不再查询。
- 结果默认出图防风控。
<!-- command-catalog:end -->
