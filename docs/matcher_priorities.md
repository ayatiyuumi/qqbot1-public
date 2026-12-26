# 匹配器优先级与抢消息说明

NoneBot 数字**越小越先**处理。`block=True` 会拦住后面的匹配器。

核对日期：按本地 `src/plugins` 源码整理（2026-11）。

## 关键优先级速查

| 优先级 | 插件 / 匹配器 | block | 说明 |
|--------|----------------|-------|------|
| 0 | antirecall 撤回通知 | True | 群撤回事件，不抢普通消息 |
| 1 | ai_chat group_recorder / loop_guard 旁听 | False | 只记不拦 |
| 4 | admin_console 管理路由 | True | /clrm 等管理分流 |
| 5 | 多数斜杠命令（botinfo、weather、限行…） | True | 显式命令 |
| 5 | bot_info /botstatus | True | 管理员健康检查 |
| 15 | ai_chat zuan_comeback 被骂回击 | True | @/to_me 且命中辱骂触发词时直接回句，不走模型；默认 mild 池 |
| 20 | ai_chat 自然对话 @/to_me | True | 群 @ 与私聊 |

链接解析类（bilibili_parser、douyin_parser 等）多为命令或 URL 规则，优先级常见 5–15；贴纯链接时可能与自然聊天竞争，但通常不 to_me。

## 已知冲突与处理

### nbnhhsh 只走命令

上游会旁听「xx是啥」「xx什么意思」，并在 `NBNHHSH_AUTO=true` 时自动划词。像「你知道 A50 是啥吗」也会被当成缩写提问。

本地包装 `src/plugins/nbnhhsh/__init__.py` 在加载后 `destroy()` 上游的 `question_matcher` 和 `auto_matcher`。只保留 `/nbnhhsh`、`/好好说话`、`/hhsh`、`/缩写`。这些句子交给后面的聊天插件，包括 ai_chat 的 @ / to_me。

### 同一句只回一次

今天吃什么 / 今天喝什么，以及今日运势、`xx抽签`、`指定xx签`，自己会回复。本地包装把这些响应器设为 `block=True`（优先级已小于自然聊天的 20）。点歌响应器从和旁听相同的 1 挪到 15，再 `block=True`，避免拦住还没记完的旁听。

发病 / 发电 / 发癫放到 15 且 `block=True`。不带斜杠也交给原插件。`帮我发病` 这种不是命令开头的句子仍进聊天。

群里关掉对应插件时，前置检查会直接跳过，这句话仍可以进聊天。

### antirecall

走 `on_notice`，与聊天消息匹配器无关。

### bilibili_parser 等解析器

识别链接/卡片即回解析卡，无需 @。若同一条消息既有链接又 @ 机器人，可能先被解析器处理（视具体 priority/rule）。

### ai_chat 防 bot 互聊

`loop_guard` 旁听 priority=1、`block=False`；自然聊天 priority=20。互聊达到上限时直接 `finish()` 不回。

## 改优先级时注意

- 旁听类务必 `block=False`，否则整群消息只进一个插件。
- 抢 `@` 的旁听要用 `EventToMe` / `to_me` 排除，或把 priority 放到 ai_chat **之后**且不 block @。
- 管理命令（admin_console）保持比普通命令更靠前（当前 4 < 5）。
