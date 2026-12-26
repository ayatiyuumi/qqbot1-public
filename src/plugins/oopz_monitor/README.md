# Oopz 房间监控（oopz_monitor）

监听 **Oopz 语音平台**里「某人进入 / 离开语音房间（频道）」的事件，把
「进入人昵称 + 房间名」整理成一句话，自动推到配置好的 QQ 群。

> 作用场景：你不用开着 Oopz 也能知道谁进了哪个开黑房间。

<!-- command-catalog:start -->
## 命令与触发

本节由 `src/command_catalog.py` 生成。运行中 `/cmd oopz_monitor` 显示自己可用的普通入口；`/adm cmd oopz_monitor` 显示自己有角色权限的管理入口。菜单默认渲染为分页图片，末尾加 `文字` 可复制命令。`[参数]` 可省略，`a|b` 表示择一。

本插件没有 QQ 斜杠命令。

触发或后台行为：

- 自动监听已配置 Oopz 域的房间进出并推送到 QQ 群，无聊天命令。
<!-- command-catalog:end -->

## 效果

```
🔊 千花 进入了语音房间「开黑大厅」（当前 3 人）
🔇 千花 离开了语音房间「开黑大厅」（当前 2 人）
```

## 前置：装依赖 + 配账号

### 1. 安装 oopz-sdk（只需一次）

在项目目录（`qqbot1`）下，用项目自带的 Python 安装：

```powershell
cd C:\example\qqbot1
.venv\Scripts\python.exe -m pip install oopz-sdk
```

> 如果后续登录时提示需要浏览器（Playwright），再补装：
>
> ```powershell
> .venv\Scripts\python.exe -m pip install playwright
> .venv\Scripts\python.exe -m playwright install chromium
> ```

### 2. 配 Oopz 小号（`.env.prod`）

在项目根目录 `.env.prod` 里加两行（**建议用专门的小号，别用主号**）：

```env
OOPZ_LOGIN_PHONE=你的Oopz登录手机号
OOPZ_LOGIN_PASSWORD=你的密码
```

改完 `.env.prod` 要**重启机器人**才生效。

## 配置文件（`config.json`）

```json
{
  "groups": [20002],
  "areas": [],
  "enter_text": "🔊 {name} 进入了语音房间「{room}」",
  "leave_text": "🔇 {name} 离开了语音房间「{room}」",
  "show_active_count": true
}
```

| 字段 | 含义 |
|---|---|
| `groups` | 要推送到的 QQ 群号数组（可多个群）。 |
| `areas` | 要订阅的 Oopz **域 ID** 数组。留空 `[]` = 自动订阅所有已加入的域；填了则只订阅这些域（推荐只盯一两个域时用，更稳）。 |
| `enter_text` | 进入房间时的消息模板。 |
| `leave_text` | 离开房间时的消息模板。 |
| `show_active_count` | `true` 时末尾追加「（当前 N 人）」。 |

消息模板占位符：

| 占位符 | 含义 |
|---|---|
| `{name}` | 进入/离开人的昵称（多人一起时用「、」连起来） |
| `{room}` | 房间名（Oopz 里就是「语音频道」名） |
| `{area}` | 域名 |
| `{count}` | 房间当前人数 |

## 怎么知道「域 ID」是啥

如果你不想订阅全部域、只想盯某个域，需要先拿到它的域 ID。最简单的方法：
先保持 `areas` 为 `[]` 启动一次，机器人日志里会打印已加入的域；或者用
oopz-sdk 的示例脚本把域列出来。拿到域 ID 后填进 `areas` 即可。

## 说明与坑

- **必须订阅域事件**：Oopz 默认不推送「进出房间」这类域事件，本插件会自动订阅
  （`areas` 空 = 全订阅；非空 = 只订阅列出的域）。
- **查名字有缓存**：域名 / 房间名会缓存，避免事件频繁时重复调接口。
- **启动自带重试兜底**：开机时网络 / DNS 还没就绪导致登录失败，会延迟 5 秒自动重试
  （`config.py` 里的 `START_RETRY_DELAY` / `START_RETRY_MAX` 可调）；WebSocket 断线
  由 SDK 自动重连，主循环异常退出也会延迟自动重启几次。
- **登录也在后台完成**：启动钩子立即返回，网络慢不会拖住 NoneBot 准备启动；
  SDK 密码登录的网络超时为 30 秒，外层等待上限为 32 秒。关闭机器人会取消
  登录 / 重连任务并释放连接，重复调用启动钩子不创建第二个任务。
- Web 监控台显示登录中、连接中、重连、连接失败及订阅请求状态，并记录登录、
  连接、订阅和投递的成功 / 失败。订阅成功指请求已发出，不代表已收到服务端确认；
  没有可订阅的域会单独提示。
- **连接显式使用系统 DNS**：WebSocket 和昵称 / 房间查询的 HTTP 会话都使用
  `aiohttp.ThreadedResolver`，避免 Windows 网卡 / VPN 环境中 aiodns 报
  `Could not contact DNS servers`。每次重连都会重新应用；不会改系统 DNS 或
  其他插件的连接方式。接入层位于 `src/bot_core/oopz_network.py`，已核对
  `oopz-sdk 0.15.0` 的传输接口。
- 日志中的“后台任务已启动”只代表任务创建完成；看到
  **“Oopz WebSocket 已连接（系统 DNS）”** 才代表 WebSocket 已建立连接。
- **机器人自己的进出会被过滤**，不会推送到群里。
- **不依赖 QQ 消息**：本插件只监听 Oopz、复用 NoneBot 已有的 QQ 连接发消息，
  不需要改 NapCat 配置。
- 这是社区 SDK（非 Oopz 官方开放 API），请用小号并遵守平台规则，存在账号被
  风控/封禁的可能。
- oopz-sdk 仍是早期项目，接口字段可能调整；若推送不出名字或报错，先看机器人
  日志里 `[oopz_monitor]` 开头的行。

## 调试

有个独立的测试脚本，可以脱离 NoneBot 单独验证 Oopz 登录 + 连接 + 订阅：

```powershell
.venv\Scripts\python.exe scripts\test_oopz.py 60
```

它会打印登录结果、已加入的域和房间列表、以及期间收到的 `voice.enter/leave` 事件，
排查「收不到通知」问题时先跑它看 Oopz 这边通不通。

## 依赖

- `oopz-sdk`（已列入 `pyproject.toml`；按主 README 安装项目依赖后无需重复安装）。
- 复用项目已装的 `httpx`、NoneBot、OneBot V11 连接，无需额外装包。

## 源码阅读

第一次看代码可先读 [从零开始读代码](../../../docs/CODE_READING.md)，再看 [本插件的完整模块索引](../../../docs/SOURCE_INDEX.md#plugin-oopz-monitor)。入口、配置、网络请求和处理函数的职责分别列在索引中；功能与配置仍以本页说明为准。

## 2026-10-08 插件边界检查

停机期间保留原任务引用，并发 stop 只取消一次；再次 start 要等原 SDK 连接清理结束。停止调用者被取消时先等清理，再向外传播取消，连接不重复关闭。
