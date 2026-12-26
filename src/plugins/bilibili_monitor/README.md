# B站动态订阅（bilibili_monitor）

定时拉取指定 B站 UP主 的最新动态（视频 / 图文），有更新就自动转发到指定群，无需 @ 机器人。

<!-- command-catalog:start -->
## 命令与触发

本节由 `src/command_catalog.py` 生成。运行中 `/cmd bilibili_monitor` 显示自己可用的普通入口；`/adm cmd bilibili_monitor` 显示自己有角色权限的管理入口。菜单默认渲染为分页图片，末尾加 `文字` 可复制命令。`[参数]` 可省略，`a|b` 表示择一。

| 主命令与参数 | 功能 | 别名（参数相同） | 使用条件 |
|---|---|---|---|
| `/bili digest 开\|关\|状态 [群号]` | 设置本群订阅摘要；默认合并 60 秒内同一 UP主的最多 8 条更新 | — | `subscriptions` 管理员角色 |
| `/b站列表 [UID或UP主名]` | 查看 UP主订阅或详情。普通用户只显示本群状态 | `/B站列表`、`/bili列表`、`/blist` | `bilibili_monitor` 普通命令白名单 |
| `/b站测试 UID或UP主名 [群号]` | 在本群发送已订阅 UP主的最新动态。跨群和私聊指定群需要订阅管理权限 | `/B站测试`、`/bili测试`、`/btest` | `bilibili_monitor` 普通命令白名单 |
| `/bili sub UID或UP主名 [群号]` | 订阅 UP主；私聊必须带群号 | — | `subscriptions` 管理员角色 |
| `/bili unsub UID或UP主名 [群号]` | 取消目标群的 UP主订阅；私聊必须带群号 | — | `subscriptions` 管理员角色 |

触发或后台行为：

- 后台监控视频、图文等新动态并推送；首次订阅只记录基线。

使用说明：

- 列表和本群测试是普通白名单命令。订阅、取消和跨群测试需要 subscriptions 角色。

实际管理命令直接发送，不带 `/adm` 前缀，内部仍按角色校验。`/adm cmd` 仅查看管理菜单，不执行管理操作；普通命令白名单与管理员角色独立。群开关和安静模式仍可能暂停响应。
<!-- command-catalog:end -->

## 数据来源与前提

直接调 B站 官方动态接口（`x/polymer/web-dynamic/v1/feed/space`），不依赖 RSSHub / 无头浏览器。

> ⚠️ **使用订阅监控时请登录 B站**：在项目目录运行 `scripts/login_cookies.py`，
> 选择 B站并在弹出的 Edge 中登录，完成后按回车。完整步骤见
> [浏览器登录态管理](../../../docs/COOKIE_LOGIN.md)。也可继续在 `.env.prod` 配 `BILIBILI_COOKIE`。
> 配置 Cookie 也不能保证接口始终可用。

如果终端出现 `code -352`，通常表示 B站触发了接口风控；若日志同时提示
`Cookie 登录态已失效`，请重新运行登录脚本登录 B站。
插件遇到 `-352` 后会停止本轮剩余请求，并按 1、2、4、8……分钟自动退避（最长
30 分钟），避免每分钟持续刷屏并加重风控。

## 配置文件（`config.json`，改完不用重启，下一轮轮询生效）

```json
{
  "poll_interval_seconds": 60,
  "proxy": "http://127.0.0.1:7897",
  "max_images_per_item": 4,
  "subscriptions": [
    { "uid": "123456", "name": "示例UP主", "groups": [123456789] }
  ]
}
```

每条订阅都需要 `groups`。数字群号和以字符串保存的同一群号算作一个目标。`"groups": []` 表示明确清空推送群。
如果配置缺少来源、推送群字段或群号格式异常，轮询会暂停。修复后仍按原有有效期处理队列。

| 字段 | 含义 |
|---|---|
| `poll_interval_seconds` | 轮询间隔（秒） |
| `proxy` | 旧代理候选；统一配置 `OUTBOUND_PROXY_PRIMARY` / `OUTBOUND_PROXY_FALLBACK` 优先，均不可用则按调用方直连规则处理 |
| `max_images_per_item` | 每条动态最多下载几张图 |
| `subscriptions` | 订阅列表：`uid`（必填，UP主 UID）+ `name`（显示名）+ `groups`（推送群） |

## 说明

- 第一次订阅只记录基线、不发历史动态，避免刷屏。
- 发送格式：先发一条文字更新（UP主名 + 标题/正文 + 链接），再把封面/配图放进
  一条合并转发（聊天记录）；若配置的代理下载失败，会自动尝试直连 B站图片 CDN。
- UP主 UID 可以从其 B站空间主页链接里拿到（`space.bilibili.com/数字` 里的数字）。
- 添加/取消订阅需 `src/admin_roles.json` 的 `roles.subscriptions` 角色，群聊和私聊都检查。
  空名单表示无人获权，旧 `config.json` 的 `admins` 不再授权。列表和测试都要通过普通命令白名单。
  普通成员只能查看本群的订阅状态并向本群发送测试。私聊指定群、群聊指定其他群还要有 `subscriptions` 角色。
  测试会实际向目标群发送消息。管理菜单与角色说明见 [COMMANDS.md](../../../docs/COMMANDS.md)。

## 依赖

- `httpx`


## 运行控制与健康记录（2026-10-03）

新增 `delivery.json` 持久化投递：游标与待发事件一起落盘，逐群确认，文字/图片分别确认，失败目标有限重试，静音/退订不补发。旧 `state.json` 自动迁移基线。

配置默认值、队列恢复和观测范围见 [运行控制文档](../../../docs/RUNTIME_CONTROL.md)。

## 源码阅读

第一次看代码可先读 [从零开始读代码](../../../docs/CODE_READING.md)，再看 [本插件的完整模块索引](../../../docs/SOURCE_INDEX.md#plugin-bilibili-monitor)。入口、配置、网络请求和处理函数的职责分别列在索引中；功能与配置仍以本页说明为准。

## 2026-10-08 插件边界检查

max_images_per_item=0 时只发文字，文字送达后按成功返回，不再因原始动态含图误报发送失败。
