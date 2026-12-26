# 发病语录（fabing）

本地目录包装社区包 [nonebot-plugin-random-stereotypes](https://github.com/lgc-NB2Dev/nonebot-plugin-random-stereotypes)。
默认常开；加载失败只打错误日志，不拖垮启动。

用法：`发病 @某人`（别名 `发电` / `发癫`）；也可直接写名字。不带斜杠同样走这个插件。@ 机器人时只回这一次，聊天不再另写一段。会引用回复一条夸张文案，并把对方昵称嵌进语录。
有 `memes` 时可选附带表情包。冷却约 60 秒（按用户）。

<!-- command-catalog:start -->
## 命令与触发

本节由 `src/command_catalog.py` 生成。运行中 `/cmd fabing` 显示自己可用的普通入口；`/adm cmd fabing` 显示自己有角色权限的管理入口。菜单默认渲染为分页图片，末尾加 `文字` 可复制命令。`[参数]` 可省略，`a|b` 表示择一。

| 主命令与参数 | 功能 | 别名（参数相同） | 使用条件 |
|---|---|---|---|
| `/发病 @某人` | 随机发病语录，把对方昵称嵌进夸张舔狗文案；引用回复 | `/发电`、`/发癫` | `fabing` 普通命令白名单 |
| `/发病 名字` | 不 @ 也可直接写名字；都没有会追问对象 | 同上 | `fabing` 普通命令白名单 |

使用说明：

- 社区包 nonebot-plugin-random-stereotypes；冷却约 60s；有 memes 时可附带表情包。
<!-- command-catalog:end -->

## 配置

由 `src/plugins/fabing/__init__.py` 的 `set_defaults(...)` 写入社区包默认值，例如：
`stereotypes_cd=60`、`stereotypes_aliases=["发电","发癫"]`、`stereotypes_enable_meme=True`、`stereotypes_priority=15`、`stereotypes_block=True`。
已关闭 stereotypes_show_trigger_user_name，回复不再加「某某说：----------」前缀。改完需重启。

## 依赖

- 社区包：`nonebot-plugin-random-stereotypes`（见 `pyproject.toml` / 安装脚本）
- 可选：`memes`（表情包）
