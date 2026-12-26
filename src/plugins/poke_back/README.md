# 自动回戳（poke_back）

在群里或私聊里戳一戳机器人，机器人先回戳一次，再尝试用你的头像随机制作一张表情发回原会话。未开启表情、没有可用模板或生成失败时，只保留回戳。

<!-- command-catalog:start -->
## 命令与触发

本节由 `src/command_catalog.py` 生成。运行中 `/cmd poke_back` 显示自己可用的普通入口；`/adm cmd poke_back` 显示自己有角色权限的管理入口。菜单默认渲染为分页图片，末尾加 `文字` 可复制命令。`[参数]` 可省略，`a|b` 表示择一。

本插件没有 QQ 斜杠命令。

触发或后台行为：

- 在群聊或私聊戳机器人，冷却允许时回戳，成功后尝试用发起人的头像制作一张表情。
<!-- command-catalog:end -->

## 触发

- 直接戳机器人，无需 @。群友之间互戳、机器人自己戳自己都不会触发。

## 实现要点

- 戳一戳属于**通知事件**，用 `on_notice` 监听。
- NapCat 不支持用 `[CQ:poke]` 消息段发戳一戳（会报 retcode=1200），
  因此用 `bot.call_api("send_poke", ...)` 调用专属接口。
- 群里用 `send_group_msg` 发图，私聊用 `send_private_msg`。只在回戳成功后尝试一次，发送失败不重试。
- 在群里关闭 `poke_back`、关闭 `memes` 或进入安静模式时，跳过额外发图。头像表情还遵守 `memes` 白名单和当前会话的模板开关。

## 防刷屏

- 同一机器人、同一聊天、同一人，在 `COOLDOWN_SECONDS` 秒内最多回戳一次，默认 30 秒。
- 头像表情另有 30 秒冷却，戳一戳和 AI 聊天独立计时。
- 状态只存在内存，重启清空。

## 依赖

- 回戳只需要 NoneBot 和 NapCat。额外发图复用 [memes](../memes/README.md) 的本地模板。

## 说明

- `COOLDOWN_SECONDS` 常量在 `__init__.py` 顶部可调。
- 戳一戳发图默认开启。要只保留回戳，在 `.env.prod` 设置 `MEMES_POKE_ENABLED=false`，重启机器人后生效。

## 源码阅读

第一次看代码可先读 [从零开始读代码](../../../docs/CODE_READING.md)，再看 [本插件的完整模块索引](../../../docs/SOURCE_INDEX.md#plugin-poke-back)。入口、配置、网络请求和处理函数的职责分别列在索引中；功能与配置仍以本页说明为准。
