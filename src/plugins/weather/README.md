# 天气查询（weather）

用公开的 wttr.in 查实时天气，发短卡片。需要显式命令，不抢群里随口说的「上海天气」。

参考社区 `nonebot-plugin-weather-lite` 的 wttr.in 用法，不另配和风/高德密钥。

<!-- command-catalog:start -->
## 命令与触发

本节由 `src/command_catalog.py` 生成。运行中 `/cmd weather` 显示自己可用的普通入口；`/adm cmd weather` 显示自己有角色权限的管理入口。菜单默认渲染为分页图片，末尾加 `文字` 可复制命令。`[参数]` 可省略，`a|b` 表示择一。

| 主命令与参数 | 功能 | 别名（参数相同） | 使用条件 |
|---|---|---|---|
| `/天气 [城市]` | 查实时天气；不写城市时用本会话上次查过的地方 | `/weather`、`/今日天气`、`/查天气` | `weather` 普通命令白名单 |

使用说明：

- 需要显式命令，不会把群里随口说的「上海天气」抢走。数据来自 wttr.in，不另配天气密钥。同一会话默认 30 秒冷却。
<!-- command-catalog:end -->

## 说明

- `/天气 上海` 查该城市；同一群或私聊再发 `/天气` 会用上次城市。
- 卡片含状况、气温、体感、湿度、风和降水。
- 同一会话默认 30 秒冷却。安静模式仍可主动查询。

## 可调参数（`config.py`）

| 常量 | 含义 | 默认 |
|---|---|---|
| `COOLDOWN_SECONDS` | 同一会话冷却 | 30 |
| `MAX_CITY_CHARS` | 城市名最长 | 32 |
| `TIMEOUT_SECONDS` | wttr.in 超时 | 12 |

## 依赖

- 访问 `https://wttr.in/`，不经过 `ai_chat` 的模型和密钥。

## 源码阅读

第一次看代码可先读 [从零开始读代码](../../../docs/CODE_READING.md)，再看 [本插件的完整模块索引](../../../docs/SOURCE_INDEX.md#plugin-weather)。
