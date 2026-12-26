# Steam 插件对比研究

核对日期：2026-10-03。参考 [nek0us/nonebot-plugin-steam-game-status](https://github.com/nek0us/nonebot-plugin-steam-game-status)，阅读其主轮询、状态转换、入库监控、图片缓存实现，并与本地 `steam_monitor` 对比。研究后的六项建议已经在本地实现，没有安装或运行对方插件；使用说明以本地 [Steam README](../src/plugins/steam_monitor/README.md) 为准。

## 结论

保留本地监控，优先借鉴状态确认、通知处理和资源缓存。当前本地实现已经具有批量查询、连接池、退避重试、代理选择、资料卡与群安静检查，整体替换会增加迁移与重复播报风险。

## 值得优化的点

| 优先级 | 当前情况与影响 | 建议 |
|---|---|---|
| 高 | `handlers._poll_once` 在第一次看到玩家缺少 gameid 时立即报退出；下一轮恢复又报进入，可能产生假退出和时长重置 | 增加连续两次“不在游戏”的确认；恢复游戏时清除待确认计数。真正结束会多等待一轮，记录首次缺失时间可避免把确认延迟算成游玩时长 |
| 高 | 状态只在整轮结束后 `_save_state`；前面通知已发送，后面某个账号渲染异常或进程中断时，已发送事件没有落盘，下轮可能重复通知 | 把状态转换与发送拆开，持久化事件及投递结果；渲染失败降级文字，按账号隔离异常。明确发送失败重试策略，避免单纯提前保存状态后永久漏报 |
| 中 | 一个 SteamID 可被多位 QQ 用户绑定到同群，反向映射产生多条目标；`_notify_all` 每条都发 | 按 `(SteamID, group_id)` 去重群目标；私聊按 `(SteamID, QQ号)` 保留独立目标 |
| 中 | 轮询拿到绑定快照后，下载头像和发送存在等待；期间解绑/重绑可能仍收到旧任务的通知 | 在发送前复核绑定关系；较复杂并发可参考对方的 generation 和群锁设计。本地已经复核群禁用/安静，仍缺绑定快照检查 |
| 中 | 游戏进出通知重复下载头像；本地六小时 TTL 缓存主要针对游戏、资料信息，`_download_image` 本身无图片字节缓存 | 增加按 URL 的图片缓存、容量限制、过期清理；保持现有图片校验和失败降级。小规模绑定可先用内存 TTL，不必立即引入大量磁盘缓存 |
| 可选 | 当前功能为进出游戏、资料查询；没有游戏库新增播报 | 独立新增“游戏库新增”功能，首次建立基线不播报旧游戏；低频轮询，游戏库不可见或接口失败不清空基线；群里默认关闭，用户明确开启后推送 |

以上问题来自代码路径分析；尚未通过线上真实 API 响应复现假退出或用户收到重复通知，因此不应把它们写成已发生的线上故障。

## 上游可借鉴的实现

- [status_state.py](https://github.com/nek0us/nonebot-plugin-steam-game-status/blob/main/nonebot_plugin_steam_game_status/status_state.py)：`decide_status_transition` 将网络查询与状态转换分离，使用 `pending_stop_count`/`stop_confirmations` 确认结束；`delivery_snapshot_is_current` 复核绑定与 generation。
- 同文件的 `persist_then_send` 在成功落盘后才发送。它偏向防重复，不能保证发送失败一定补发；移植时需结合本项目希望的重试语义，不直接照搬调用顺序。
- [cache.py](https://github.com/nek0us/nonebot-plugin-steam-game-status/blob/main/nonebot_plugin_steam_game_status/cache.py)：按 URL 和图像变体计算缓存名，命中时刷新使用时间，清理长期未用文件。
- [owned_games.py](https://github.com/nek0us/nonebot-plugin-steam-game-status/blob/main/nonebot_plugin_steam_game_status/owned_games.py)：去重账号、受限并发、首次基线、不因不可见游戏库覆盖旧基线。这些适合新增入库通知时参考。
- [README](https://github.com/nek0us/nonebot-plugin-steam-game-status#readme) 还列出了动态头像卡、喜加一与折扣订阅等功能；这些属于功能扩展，需要另外评估网络、依赖和资源开销。

## 本地已经做好的部分

`api._get_summaries` 每批最多查询 100 个 SteamID；对方主轮询按账号单独请求，再限制并发。因此这里应保留本地批量请求，不能把对方的并发查询直接认定为更省请求。

`api._api_get` 已有共享 HTTP 客户端、网络重试、429/5xx 退避、Retry-After 和可控直连兜底；图片下载也验证内容并重试。`handlers._send_notify` 在发送时检查群安静/禁用。`/steaminfo` 已有资料背景、成就、近期游戏卡片，优化应该集中在可靠性和资源重复使用。

本地定位：`src/plugins/steam_monitor/handlers.py` 的 `_notify_all`、`_poll_once`；`api.py` 的 `_api_get`、`_get_summaries`、`_download_image`；`config.py` 的 `_current_game_id`、`_save_state`。

## 建议实施顺序与验证

先做结束确认、目标去重、渲染失败降级，再设计状态/事件持久化。验证应模拟“游戏→缺一次→恢复”“连续缺两次”“切换游戏”“同账号同群多绑定”“渲染异常”“部分发送失败”“发送前解绑”和“重启后继续轮询”，确保通知数量与时长正确。之后再考虑图片缓存和按群关闭的新入库功能。

## 本地实施结果

已增加 `transitions.py`、`monitor.py`、`image_cache.py`：退出二次确认、同群去重、绑定 token 复核、卡片文字降级、原子通知队列和有限图片缓存均已接入。入库播报由 `/steam library` 按群管理，使用 `subscriptions` 权限，默认关闭，每小时查询，首次成功只建立基线。`/adm cmd steam` 只查询对应管理菜单。

旧绑定和状态在运行时兼容，旧 `state.json` 保留作迁移来源。状态与通知目标共同写入 `monitor.json`，失败目标有限重试；明确成功的目标不重复发送。QQ 回执丢失或发送后保存确认前中断仍存在重复窗口，不能将这一实现描述为严格的 exactly-once。

验证结果：Steam 相关 47 项离线测试全部通过，包括队列保存失败、部分成功后恢复、切换两条消息各自计数、异步绑定变化、状态/入库任务并发、私密游戏库恢复、缓存过期与下载取消。实际 NoneBot 加载及 `subscriptions` 管理员路由注册通过，未启动真实后台任务。全项目 238 项中 235 项通过，3 项失败仍为此前的北邮人登录提示旧断言；未修改该插件或测试。
