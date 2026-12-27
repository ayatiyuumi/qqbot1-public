# qqbot1

基于 **NoneBot2、NapCat 和 OneBot V11** 的 QQ 机器人，支持多模型聊天、图片检索、链接解析、订阅提醒和群聊工具。仓库包含 76 个本地插件目录，另有内置 `echo`。群消息监控台和组队插件默认关闭。

[快速开始](#二快速开始) · [数据处理与权限](docs/DATA_HANDLING.md) · [命令速查](docs/COMMAND_REFERENCE.md) · [项目架构](docs/ARCHITECTURE.md) · [MIT 许可](LICENSE)

> **接入真实群前请先检查权限。** 部分插件会自动记录消息，聊天、总结和图片处理可能向配置的服务发送内容。请先阅读[数据说明和群公告示例](docs/DATA_HANDLING.md)，在测试群用合成数据验证。
>
> 源码只附示例配置。账号、密钥、聊天记录、媒体、语音样本和本机服务由部署者自行准备。插件目录和命令清单核对日期为 2026-12-27，外部接口需按实际环境验证。

| 想做什么 | 相关文档 |
|---|---|
| 部署机器人 | [创建本地配置](#2-创建本地配置) · [配套服务](deploy/README.md) · [社区插件](docs/COMMUNITY_PLUGINS.md) |
| 管理群和命令 | [命令与权限](docs/COMMANDS.md) · [本群设置](src/plugins/group_settings/README.md) · [验证清单](docs/新功能验证清单.md) |
| 阅读和修改代码 | [从零开始](docs/CODE_READING.md) · [源码索引](docs/SOURCE_INDEX.md) · [开发约定](docs/PLUGIN_DEVELOPMENT.md) · [交互文案](docs/INTERACTION_TEXT.md) |

## 许可

本项目的自有代码采用 [MIT 许可证](LICENSE)。允许使用、修改、分发和商用。分发代码副本或实质部分时，请保留相应的版权和许可声明。

抽签组件的兼容代码保留[上游版权和 MIT 许可](THIRD_PARTY_NOTICES.md)。第三方依赖和外部资源适用各自的许可与使用条件。仓库许可不授予模型服务、平台账号或第三方媒体的使用权限。

---

## 一、项目简介

| 项目 | 说明 |
|---|---|
| 框架 | NoneBot2 >=2.5.0（依赖声明） |
| 适配器 | nonebot-adapter-onebot >=2.4.6（OneBot V11，依赖声明） |
| QQ 协议端 | NapCat |
| 驱动 | FastAPI + HTTPX |
| Python | 3.11 至 3.x（媒体模块使用 `asyncio.timeout`） |

已实现的功能：

- **AI 聊天**（支持按会话保存对话记忆，模型服务可配置）
- **多模型聊天**（`/聊天模型` 查看普通聊天模型，维护者可持久切换；`/deepseek`、`/gemini` 等独立回答本条消息）
- **外接 API 练习**（查数据、下图片）
- **B 站内容解析**（视频 / 图文动态 / 专栏 / 直播间，识别链接 / 小程序卡片，合并转发图文详情，无需 @ 机器人）
- **小红书笔记解析**（识别链接 / 小程序卡片，自动回笔记详情，无需 @ 机器人）
- **GitHub 仓库解析**（识别链接，自动拉取仓库信息、AI 总结项目作用并整页截图回发，无需 @ 机器人）
- **Gitee 仓库解析**（识别链接，自动拉取仓库信息、AI 总结项目作用并整页截图回发，无需 @ 机器人）
- **北邮人论坛帖子解析**（支持普通和 `#!article` 链接；登录 Cookie 可选配置，自动回复首篇正文与附件图片）
- **X / 微博 / 知乎链接解析**（识别单帖、问题、回答和文章；按可用数据回正文或分享卡片简介，无需 @ 机器人）
- **视频分享简介**（QQ 短视频 / 微信视频号，优先网页描述、其次分享卡片简介）
- **日语词卡**（`/moji 词语` 查词、读音、释义和例句，`/moji r` 随机学习）
- **复读机**（群里连续相同消息：快捷名单用户接第二条立即跟，其他人接第三条才跟；每轮复读一次，无需 @）
- **戳一戳回戳**（被戳一戳时自动回戳对方一次，无需 @ 机器人）
- **闭嘴撤回**（引用机器人的消息并说“闭嘴”时：白名单用户→撤回并随机回一句；其他人→不服气地回一句、不撤回）
- **X（原推特）更新监控**（定时拉取指定账号的更新图文，自动转发到指定群，无需 @）
- **B站 UP主更新监控**（定时拉取指定 B站 UP主 的最新动态/视频，自动转发到指定群，无需 @）
- **Steam 游戏进出监控**（绑定 Steam 账号后，进出游戏自动通知到绑定时的群/私聊，并统计本次时长）
- **Oopz 房间进出监控**（监听 Oopz 语音平台「进出房间」事件，把「昵称 + 房间名」自动推到 QQ 群）
- **分插件命令白名单**（`whitelist` 插件：每个插件一份白名单，拦该插件的 `/斜杠命令`，空白名单 = 所有人可用）
- **开黑组队**（`game_party` 当前以 `_game_party` 禁用，启用后：群里创建/加入/退出/解散队伍，满员自动通知）
- **自然语言提醒**（`reminders` 插件：中文时间解析，支持周期提醒，重启不丢）
- **群知识库**（`group_knowledge` 插件：显式记住/查询/删除群内信息，带标签分类）
- **按群设置**（`group_settings` 插件：每群独立开关插件 + 安静模式免打扰）
- **群消息 Web 监控台**（`message_dashboard` 当前以 `_message_dashboard` **禁用**：启用后可按群查看消息/指令、展开附件、向所选群发纯文字、管理全局/本群插件开关）

---

## 二、快速开始

下面以 Windows PowerShell 为例。先安装 Git 和 Python 3.11 或更新的 3.x 版本。首次克隆时，在没有同名子目录的工作区执行以下命令。已取得源码时，直接进入包含 `pyproject.toml` 的根目录。

```powershell
git clone https://github.com/YuYuumiWang/qqbot1-public.git qqbot1
Set-Location -LiteralPath .\qqbot1
```

将目录命名为 `qqbot1` 便于可选的工作区启动器定位。单独运行机器人也可使用其他目录名。

### 1. 安装依赖

已有可用虚拟环境时可跳过第一行。第二行生成安装脚本需要的 pyncm 依赖包。安装会访问外部软件源，请先核对依赖和脚本。

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip wheel --no-deps -w .community-wheels "pyncm @ git+https://github.com/Code-MonkeyZhang/pyncm.git"
.\.venv\Scripts\python.exe scripts/install_community_plugins.py
.\.venv\Scripts\python.exe scripts/check_community_plugins.py --initialize-database
```

项目声明已包含 nb-cli、NoneBot2、OneBot 适配器、httpx、Pillow、edge-tts、oopz-sdk
以及 MCP 和社区插件依赖。安装脚本还会生成并校验兼容 wheel，
详见 [社区插件接入说明](docs/COMMUNITY_PLUGINS.md)。
抽签插件兼容代码的来源与 MIT 许可见[第三方代码声明](THIRD_PARTY_NOTICES.md)。迁移时重建虚拟环境，旧环境的绝对路径可能失效。

可选组件按功能补装：仓库截图需要 `playwright`，默认使用系统 Edge；没有 Edge 时按对应
插件 README 配置 Chromium。离线 OCR 可安装 `rapidocr_onnxruntime`。NapCat、RSSHub
和 GPT-SoVITS 是独立服务。工作区启动器和 RSSHub 模板的放置方法见[部署说明](deploy/README.md)。

### 2. 创建本地配置

首次部署时在项目根目录运行以下 PowerShell 命令。每条命令只创建缺失的文件，保留已有设置。

```powershell
if (!(Test-Path .env.prod)) { Copy-Item .env.example .env.prod }
if (!(Test-Path src/admin_roles.json)) { Copy-Item src/admin_roles.example.json src/admin_roles.json }
if (!(Test-Path src/plugins/ai_chat/models.json)) { Copy-Item src/plugins/ai_chat/models.example.json src/plugins/ai_chat/models.json }
if (!(Test-Path src/plugins/ai_chat/persona_state.json)) { Copy-Item src/plugins/ai_chat/persona_state.example.json src/plugins/ai_chat/persona_state.json }
```

| 在哪里设置 | 需要填写什么 |
|---|---|
| `.env.prod` | 确认监听地址和端口，按需填写各插件的登录信息。`AI_CHAT_FENGREN_CONTROLLER` 留空时，任何人都不能指挥锋刃。 |
| `src/admin_roles.json` | 在需要的角色数组中填写 QQ 号。初始四项为空，详情见[角色配置](docs/COMMANDS.md#3-角色配置)。 |
| `src/plugins/ai_chat/models.json` | 选择要使用的条目，换成实际接口地址、模型名和密钥。`.invalid` 是占位域名，密钥为空时不会用于请求。 |
| `src/plugins/ai_chat/persona_state.json` | 示例选用纸鸢，不含按群覆盖记录。 |
| `src/plugins/repeat_machine/config.json` | 如需快捷复读，按[复读机配置](src/plugins/repeat_machine/README.md)填写 `early_repeat_users`。缺省时所有人都等第三条。 |

向量检索需要配置 `IMAGE_EMBEDDING_BASE_URL` 和 `IMAGE_EMBEDDING_MODEL`。Claude Code 联动依赖本机工具，可用 `QQBOT_CLAUDE_CODE_DIR` 指定其目录。两者均为可选项。

登录和授权只写到本地副本。请勿把密钥填进受版本控制的 `.example` 文件。连接 QQ 前先检查普通命令的白名单和群设置，空白名单会允许所有人使用对应的普通命令。

AI 聊天（多模型）的 Key 统一配在 `src/plugins/ai_chat/models.json`（不再写在 `.env.prod`）。
按需在 `.env.prod` 里配置其它可选 Key（如 `STEAM_API_KEY`、`OOPZ_LOGIN_PHONE` 等，见「四、配置说明」）：

```env
DRIVER=~fastapi+~httpx
```

> AI 模型配置见 `src/plugins/ai_chat/models.json`（含 Key / 地址 / 模型名），改完重启机器人即可。

### 3. 启动

在项目目录双击 `start_all.bat` 可启动机器人。此启动器允许替换同项目的旧进程，请先确认端口和实例。

也可在 `qqbot1/` 的 PowerShell 中运行：

```powershell
.\.venv\Scripts\nb.exe run
```

激活虚拟环境后可简写为 `nb run`。开发时可加 `-r`，它会在受监听文件变化后重启整个进程。需要保持在线实例不重启时，按[项目约定](AGENTS.md)处理。
修改 `.env.prod`、JSON 命令名或插件目录开关后，按授权安排手动重启，不依赖文件监听自动生效。

`nb run` / `bot.py` 启动前会调用 `src.bot_core.free_listen_port`：只结束占用本项目 `127.0.0.1:PORT`（默认 8081）且命令行能确认为本仓库 NoneBot 的旧实例。前台交互式 `nb run` 受 `.runtime/nb_listen.lock` 保护，**默认不会被另一次启动误杀**；需要强制换实例时用 `start_all.bat`（脚本已设 `QQBOT_FORCE_FREE_PORT=1`），或在当前终端先 `set QQBOT_FORCE_FREE_PORT=1` 再启动。

`napcat_launcher` 启用时会等待已有 Bot 重连或自动启动 NapCat；首次或登录失效仍需扫码。
禁用该插件时需自行启动并登录 NapCat。RSSHub 和 GPT-SoVITS 由各自 launcher 按配置启动。
日志确认所需插件加载成功、OneBot V11 连接成功后再发命令。终端保持打开，停止用 `Ctrl+C`。
如果 VS Code 终端没有出现关停日志，见 [Windows 终端停机排查](docs/RUNTIME_CONTROL.md#windows-终端启动与停机)。

管理员可用 `/debug 开` 获取各插件成功或失败的执行报告，`/debug 最近` 或记录编号
回查日志，私聊 `/debug 后台` 查看后台任务；普通回复直接提供业务结果。详见
[全插件调试](docs/DEBUG.md)。

### 4. 验证

在 QQ 私聊机器人发 `/echo 测试`，能收到回复说明框架正常。再发一句普通消息，验证当前模型能否回复。
用 `/聊天模型` 查看当前选择。初次使用时优先尝试 Grok。

---

## 三、插件与命令

本仓库在 `src/plugins/` 下有 **76 个本地插件目录**，其中 74 个目录启用，`_game_party` 与 `_message_dashboard` 禁用。社区包接入层计入本地目录，另有内置 `echo`，共 77 项。目录状态不保证运行时加载成功。

插件统一放在 `src/plugins/` 下，**一个插件一个文件夹**。熟悉的小改可直接定位源码。需要确认功能、命令、配置或依赖时，查阅插件目录中与 `__init__.py` 同级的 `README.md`。
下表列出常用插件，完整清单见[命令与触发参考](docs/COMMAND_REFERENCE.md)。

菜单和文档共用插件显示名。以“天气查询（`weather`）”为例，`/cmd 天气查询` 和 `/cmd weather` 都能查看帮助。插件开关和权限配置仍填写英文 ID `weather`。

| 插件 | 一句话功能 |
|---|---|
| [AI 聊天（ai_chat）](src/plugins/ai_chat/README.md) | 多模型指令聊天 + 自然对话 + 语音 + 帮助菜单（核心） |
| [群聊总结（chat_summary）](src/plugins/chat_summary/README.md) | 群聊旁听 + 一句话总结大家在聊什么 |
| [猜群友（quote_quiz）](src/plugins/quote_quiz/README.md) | 多人猜群友原话，发 `/猜群友 试玩` 可用虚构题体验 |
| [群消息监控台（message_dashboard）](src/plugins/_message_dashboard/README.md)（当前禁用） | 群消息 Web 监控台；目录现为 `_message_dashboard`，启用后重启才加载 |
| [B站链接解析（bilibili_parser）](src/plugins/bilibili_parser/README.md) | 解析 B 站视频/动态/专栏/直播间/用户主页链接 |
| [快手作品解析（kuaishou_parser）](src/plugins/kuaishou_parser/README.md) | 快手公开视频/图文链接与短链解析 |
| [AcFun 视频解析（acfun_parser）](src/plugins/acfun_parser/README.md) | AcFun 公开视频信息与封面 |
| [YouTube 视频解析（youtube_parser）](src/plugins/youtube_parser/README.md) | YouTube watch/Shorts/短链单视频预览 |
| [视频转 GIF（video_gif）](src/plugins/video_gif/README.md) | 引用 QQ 视频或视频分享，裁片、字幕、帧率与尺寸设置后回发 GIF |
| [B站动态订阅（bilibili_monitor）](src/plugins/bilibili_monitor/README.md) | B站 UP主 更新定时推送 |
| [QQ 与微信视频简介解析（video_description_parser）](src/plugins/video_description_parser/README.md) | QQ 短视频 / 微信视频号的纯文字分享简介 |
| [抖音作品解析（douyin_parser）](src/plugins/douyin_parser/README.md) | 解析抖音作品与文章数据；纯文章口令识别标题并提示正文限制 |
| [小红书笔记解析（xiaohongshu_parser）](src/plugins/xiaohongshu_parser/README.md) | 解析小红书笔记链接 |
| [闲鱼商品解析（xianyu_parser）](src/plugins/xianyu_parser/README.md) | 解析闲鱼商品分享链接（标题、价格、商品图） |
| [小黑盒帖子解析（xiaoheihe_parser）](src/plugins/xiaoheihe_parser/README.md) | 解析小黑盒帖子链接（图文合并转发） |
| [GitHub 仓库解析（github_parser）](src/plugins/github_parser/README.md) | 解析 GitHub 仓库链接（信息 + 项目总结 + 整页截图） |
| [Gitee 仓库解析（gitee_parser）](src/plugins/gitee_parser/README.md) | 解析 Gitee 仓库链接（信息 + 项目总结 + 整页截图） |
| [X 帖子解析（x_parser）](src/plugins/x_parser/README.md) | 解析 X / Twitter 单条帖子（官方接口或本地 RSSHub 近期动态） |
| [微博帖子解析（weibo_parser）](src/plugins/weibo_parser/README.md) | 解析微博单条内容（公开详情、网页或 QQ 分享卡片） |
| [知乎链接解析（zhihu_parser）](src/plugins/zhihu_parser/README.md) | 解析知乎问题、回答和专栏文章 |
| [北邮人论坛解析（byr_parser）](src/plugins/byr_parser/README.md) | 解析北邮人论坛帖子首篇正文与附件图片，支持登录 Cookie |
| [Pixiv 作品解析（pixiv_parser）](src/plugins/pixiv_parser/README.md) | Pixiv 公开作品链接解析、自然语言/标签检索与图片转发 |
| [图片管理（image_store）](src/plugins/image_store/README.md) | 图片存取图库（含 OCR 检索、语义搜索、表情制作） |
| [动漫角色识别（anime_trace）](src/plugins/anime_trace/README.md) | 动漫与 Galgame 图片角色识别 |
| [图片搜源（pic_search）](src/plugins/pic_search/README.md) | 网络以图搜源（YetAnotherPicSearch），使用 `/搜源` |
| [群聊词云（wordcloud）](src/plugins/wordcloud/README.md) | 群聊词云、个人词云与定时发送 |
| [表情包制作（memes）](src/plugins/memes/README.md) | 表情包模板制作与图片工具 |
| [发病语录（fabing）](src/plugins/fabing/README.md) | 发病语录：`发病 @某人`（发电/发癫），社区包 random-stereotypes |
| [Emoji 合成（emojimix）](src/plugins/emojimix/README.md) | 两个 emoji 合成 Emoji Kitchen 图片 |
| [B站评论分析（comment_analysis）](src/plugins/comment_analysis/README.md) | B站视频热评、评论/弹幕词云与 AI 样本分析 |
| [RSS 订阅（elf_rss）](src/plugins/elf_rss/README.md) | RSS/Atom 订阅与群/私聊更新推送 |
| [自动回戳（poke_back）](src/plugins/poke_back/README.md) | 被戳一戳自动回戳 |
| [群聊复读（repeat_machine）](src/plugins/repeat_machine/README.md) | 连续相同消息：快捷名单接第二条复读，其他人第三条复读 |
| [引用撤回（shut_up）](src/plugins/shut_up/README.md) | 引用机器人说“闭嘴”时撤回/回怼 |
| [Steam 游戏监控（steam_monitor）](src/plugins/steam_monitor/README.md) | Steam 绑定 + 游戏进出监控 |
| [Oopz 房间监控（oopz_monitor）](src/plugins/oopz_monitor/README.md) | Oopz 语音房间进出监控与推送 |
| [X 动态订阅（twitter_monitor）](src/plugins/twitter_monitor/README.md) | X（原推特）账号更新定时转发 |
| [RSSHub 启动器（rsshub_launcher）](src/plugins/rsshub_launcher/README.md) | 启动时自动拉起本地 RSSHub |
| [NapCat 启动器（napcat_launcher）](src/plugins/napcat_launcher/README.md) | 启动完成后自动拉起 NapCat / QQ |
| [GPT-SoVITS 启动器（gptsovits_launcher）](src/plugins/gptsovits_launcher/README.md) | 启动时自动拉起 GPT-SoVITS 语音 API |
| [宝可梦与猫图（web_demo）](src/plugins/web_demo/README.md) | 外接 API 练习示例 |
| [MOJi 日语查词（moji_dict）](src/plugins/moji_dict/README.md) | MOJi 辞書查词与随机学词 |
| [全局插件开关（plugin_manager）](src/plugins/plugin_manager/README.md) | 聊天里 `/plugin` 集中开关所有插件（总开关） |
| [命令白名单（whitelist）](src/plugins/whitelist/README.md) | 分插件命令白名单（每个插件一份，拦 /斜杠命令） |
| [开黑组队（game_party）](src/plugins/_game_party/README.md)（当前禁用） | 开黑组队：创建/加入/退出/解散，满员自动通知 |
| [定时提醒（reminders）](src/plugins/reminders/README.md) | 自然语言提醒：中文时间解析，支持周期提醒 |
| [聊天知识库（group_knowledge）](src/plugins/group_knowledge/README.md) | 群知识库：显式记住/查询/删除群内信息 |
| [群聊设置（group_settings）](src/plugins/group_settings/README.md) | 按群运行时插件开关 + 安静模式（免打扰） |


### 新增互动（2026-10-13）

- `/今日运势`（`/抽签`）：今日运势图，每人每群每天一次
- `谁艾特我`：合并转发查看近期 @；`/已阅` 清除自己的记录
- 防撤回**默认全关**。使用 `/group switch 开 antirecall [群号]`（私聊须带群号）或在群内发送 `/开启本群防撤回`。需要 `group_settings` 管理角色，详见[授权与缓存范围](src/plugins/antirecall/README.md)。
- 跟随撤回：默认常开；用户撤回命令消息时 Bot 跟着撤回复；按群关 `/group switch 关 follow_withdraw`
- 今日人品：`/jrrp` 数字幸运值与排行（flo_luck）
- 缩写翻译：`/nbnhhsh`（nbnhhsh，仅命令）
- 棋类：@机器人 + 五子棋/围棋/黑白棋（boardgame，需 htmlrender）
- 网易云点歌：/点歌 卡片+语音（multincm）
- 今天吃什么：自然语言问吃/喝什么（what2eat）
- 塔罗牌：`/占卜` 牌阵、`/塔罗牌` 单张；资源 `data/tarot`；默认常开
- **本群高频梗**：群聊被动计数短句，@AI 时注入一行旁听标签；不插嘴；`/clrm memes` 可清
- **发病**：`发病 @某人`（别名 `发电`/`发癫`），随机夸张语录；见 [发病语录（fabing）](src/plugins/fabing/README.md)
- **曼波语音**：GPT-SoVITS 参考音频可配 `voice_ref/reference.wav`（`GPT_SOVITS_REF_AUDIO_PATH`）；`/ttsmode gptsovits` 后 `/voice` 用该音色

### 查询与群工具（2026-10-30）

群里发 `/help` 可在「群聊工具」「互动与工具」里看到这些入口；`/cmd 天气` 这类会展开用法。都要显式打命令，不抢闲聊、不默认定时推送。

- `/天气 上海`：实时天气；同一会话记住城市
- `/油价 上海`：92/95/98/0#；同一会话记住地区
- `/金价`：行情，也可 `/金价 金店` / `银行` / `回收`
- `/限行`：北京尾号；可查明天、本周、某个尾号
- `/假期`：距周末和接下来的法定假、节日
- `/抽人`：随机点群友，或抽选项 / 1～N
- `/语录` `/语录加` `/语录删`：本群文字语录，可按关键词或 `@某人` 抽
- `/历史上的今天`：可带 `10-31` 这类日期
- `/热搜`：默认微博，`/热搜 百度` 换源
- `/一言`：可指定动画/文学/诗词等类型
- `/答案之书`：本地短答，可不写问题
- `/汇率`：空参数看对人民币；`/汇率 100 美元` 换算
- `/翻译 Hello`：也可指定语言，或引用消息再译
- `/早报`：新闻简报；定时推送默认关，需 `/早报推送 开`
- `/botinfo`：延迟、已加载插件数、当前人设
- `/群档案`：本群口头档案（谁常说什么）

<!-- command-catalog:start -->
### 常用命令速查表

`/help` 查看功能概览；`/cmd` 只看自己可用的普通命令与已启用的自动功能；`/adm cmd` 只看自己已获角色权限的管理命令、参数与范围，且只查询菜单、不执行管理操作。三个菜单默认使用分类卡片；指定分类查看插件导航，指定插件展开帮助卡片与参数表格，长内容分页。末尾加 `文字` 可复制完整命令。例如 `/cmd 图片`、`/cmd image_store`、`/cmd 全部`、`/adm cmd twitter`。实际管理命令直接发送，不带 `/adm` 前缀，权限由机器人内部检查。

完整参数和全部别名见 [完整命令参考](docs/COMMAND_REFERENCE.md)，权限与改名见 [命令配置](docs/COMMANDS.md)。

| 插件 | 入口 |
|---|---|
| [AI 聊天（ai_chat）](src/plugins/ai_chat/README.md) | 配置的模型命令、`/help`、`/cmd`、`/adm cmd`、`/clrm me`、`/聊天模型`、`/聊天模型 切换`、`/人设`、`/voice`、`/gpt`、`/cc表情`、`/think`、`/imagine`、`/群档案`、`/ttsmode`、`/botbackup`、`/debug`、`/clrm`、`/人设 切换`、`/人设 全局`、`/人设 本群`、`/人设 群号`、`/表情`、`/表情看`、`/表情改`、`/改标`、`/表情禁用`、`/表情启用`、`/表情用量` |
| [私聊收藏（private_bookmarks）](src/plugins/private_bookmarks/README.md) | `/收`、`/找` |
| [图片管理（image_store）](src/plugins/image_store/README.md) | `/save`、`/l`、`/f`、`/r`、`/get`、`/del`、`/搜图`、`/配字`、`/图片索引`、`/向量索引` |
| [动漫角色识别（anime_trace）](src/plugins/anime_trace/README.md) | `/识别角色` |
| [图片搜源（pic_search）](src/plugins/pic_search/README.md) | `/搜源` |
| [B站截图搜视频（bilibili_shot）](src/plugins/bilibili_shot/README.md) | `/搜B站` |
| [群聊词云（wordcloud）](src/plugins/wordcloud/README.md) | `/词云`、`/设置词云形状`、`/删除词云形状`、`/词云定时发送` |
| [表情包制作（memes）](src/plugins/memes/README.md) | `/meme.list`、`/meme.random`、`/meme.info`、`/meme.search`、`/表情包制作`、`/表情详情`、`/表情搜索`、`/随机表情`、`/禁用表情`、`/启用表情`、`/全局禁用表情`、`/全局启用表情`、`/图片操作`、`/表情调用统计` |
| [Emoji 合成（emojimix）](src/plugins/emojimix/README.md) | `/emojimix` |
| [今日运势（fortune）](src/plugins/fortune/README.md) | `/今日运势`、`主题列表`、`查看主题`、`设置原神签`、`重置主题` |
| [谁艾特我（who_at_me）](src/plugins/who_at_me/README.md) | `谁艾特我`、`/清除数据库`、`/清除全部数据库` |
| [群聊防撤回（antirecall）](src/plugins/antirecall/README.md) | `/group switch`、`/开启本群防撤回`、`/关闭本群防撤回`、`/防撤回菜单` |
| [跟随撤回（follow_withdraw）](src/plugins/follow_withdraw/README.md) | `/清除消息记录` |
| [塔罗牌占卜（tarot）](src/plugins/tarot/README.md) | `/占卜`、`/塔罗牌`、`开启群聊转发`、`关闭群聊转发` |
| [今日人品（flo_luck）](src/plugins/flo_luck/README.md) | `/jrrp`、`/jrrp.today`、`/jrrp.week`、`/jrrp.month`、`/jrrp.year`、`/jrrp.all`、`/jrrp.rank`、`/jrrp.add`、`/jrrp.del`、`/jrrp.check` |
| [缩写翻译（nbnhhsh）](src/plugins/nbnhhsh/README.md) | `/nbnhhsh`、`/nbnhhsh submit` |
| [棋类游戏（boardgame）](src/plugins/boardgame/README.md) | `/boardgame`、`/落子`、`/显示棋盘`、`/悔棋`、`/跳过`、`/结束下棋`、`/重载棋局` |
| [网易云点歌（multincm）](src/plugins/multincm/README.md) | `/点歌`、`/网易声音`、`/网易电台`、`/网易歌单`、`/网易专辑`、`/解析`、`/直链`、`/上传`、`/歌词` |
| [发病语录（fabing）](src/plugins/fabing/README.md) | `/发病` |
| [饮食推荐（what2eat）](src/plugins/what2eat/README.md) | `今天吃什么`、`今天喝什么`、`/添加`、`/移除`、`/加菜`、`/群菜单`、`/基础菜单`、`/开启小助手`、`/关闭小助手`、`/添加问候`、`/删除问候` |
| [B站评论分析（comment_analysis）](src/plugins/comment_analysis/README.md) | `/b站分析`、`/b站热评` |
| [RSS 订阅（elf_rss）](src/plugins/elf_rss/README.md) | `/add`、`/show`、`/deldy`、`/change`、`/show_all`、`/rsshub_add`、`/add_cookies`、`/upload_file` |
| [Pixiv 作品解析（pixiv_parser）](src/plugins/pixiv_parser/README.md) | `/pixivai`、`/pixivtag` |
| [X 动态订阅（twitter_monitor）](src/plugins/twitter_monitor/README.md) | `/twitter digest`、`/推特列表`、`/twitter sub`、`/twitter unsub`、`/twitter test` |
| [B站动态订阅（bilibili_monitor）](src/plugins/bilibili_monitor/README.md) | `/bili digest`、`/b站列表`、`/b站测试`、`/bili sub`、`/bili unsub` |
| [Steam 游戏监控（steam_monitor）](src/plugins/steam_monitor/README.md) | `/steamcheck`、`/steambind`、`/steaminfo`、`/steamunbind`、`/steamtest`、`/steam library` |
| [定时提醒（reminders）](src/plugins/reminders/README.md) | `/提醒`、`/我的提醒`、`/取消提醒` |
| [聊天知识库（group_knowledge）](src/plugins/group_knowledge/README.md) | `/记住`、`/忘记`、`/群记忆`、`/查` |
| [群聊总结（chat_summary）](src/plugins/chat_summary/README.md) | `/总结` |
| [每日早报（morning_news）](src/plugins/morning_news/README.md) | `/早报`、`/早报推送` |
| [天气查询（weather）](src/plugins/weather/README.md) | `/天气` |
| [油价查询（oil_price）](src/plugins/oil_price/README.md) | `/油价` |
| [金价查询（gold_price）](src/plugins/gold_price/README.md) | `/金价` |
| [北京限行查询（traffic_limit）](src/plugins/traffic_limit/README.md) | `/限行` |
| [假期倒计时（holiday）](src/plugins/holiday/README.md) | `/假期` |
| [随机抽人（pick_one）](src/plugins/pick_one/README.md) | `/抽人` |
| [历史上的今天（today_history）](src/plugins/today_history/README.md) | `/历史上的今天` |
| [热搜榜（hot_search）](src/plugins/hot_search/README.md) | `/热搜` |
| [一言（hitokoto）](src/plugins/hitokoto/README.md) | `/一言` |
| [答案之书（answer_book）](src/plugins/answer_book/README.md) | `/答案之书` |
| [汇率查询（exchange_rate）](src/plugins/exchange_rate/README.md) | `/汇率` |
| [文本翻译（translate）](src/plugins/translate/README.md) | `/翻译` |
| [群聊语录（group_quotes）](src/plugins/group_quotes/README.md) | `/语录`、`/语录加`、`/语录删` |
| [猜群友（quote_quiz）](src/plugins/quote_quiz/README.md) | `/猜群友`、`/答题` |
| [MOJi 日语查词（moji_dict）](src/plugins/moji_dict/README.md) | `/moji` |
| [宝可梦与猫图（web_demo）](src/plugins/web_demo/README.md) | `/poke`、`/cat` |
| [机器人信息（bot_info）](src/plugins/bot_info/README.md) | `/botinfo`、`/botstatus` |
| [命令白名单（whitelist）](src/plugins/whitelist/README.md) | `/白名单` |
| [全局插件开关（plugin_manager）](src/plugins/plugin_manager/README.md) | `/plugin` |
| [群聊设置（group_settings）](src/plugins/group_settings/README.md) | `/本群设置`、`/group switch`、`/group quiet` |
| [开黑组队（game_party）](src/plugins/_game_party/README.md) | `/开黑`、`/加入`、`/退出`、`/队伍`、`/解散`、当前关闭，开启后重启 |
| [B站链接解析（bilibili_parser）](src/plugins/bilibili_parser/README.md) | 无 QQ 命令；自动事件、后台服务或网页入口 |
| [快手作品解析（kuaishou_parser）](src/plugins/kuaishou_parser/README.md) | 无 QQ 命令；自动事件、后台服务或网页入口 |
| [AcFun 视频解析（acfun_parser）](src/plugins/acfun_parser/README.md) | 无 QQ 命令；自动事件、后台服务或网页入口 |
| [YouTube 视频解析（youtube_parser）](src/plugins/youtube_parser/README.md) | 无 QQ 命令；自动事件、后台服务或网页入口 |
| [视频转 GIF（video_gif）](src/plugins/video_gif/README.md) | `/转gif` |
| [抖音作品解析（douyin_parser）](src/plugins/douyin_parser/README.md) | 无 QQ 命令；自动事件、后台服务或网页入口 |
| [QQ 与微信视频简介解析（video_description_parser）](src/plugins/video_description_parser/README.md) | 无 QQ 命令；自动事件、后台服务或网页入口 |
| [小红书笔记解析（xiaohongshu_parser）](src/plugins/xiaohongshu_parser/README.md) | 无 QQ 命令；自动事件、后台服务或网页入口 |
| [闲鱼商品解析（xianyu_parser）](src/plugins/xianyu_parser/README.md) | 无 QQ 命令；自动事件、后台服务或网页入口 |
| [小黑盒帖子解析（xiaoheihe_parser）](src/plugins/xiaoheihe_parser/README.md) | 无 QQ 命令；自动事件、后台服务或网页入口 |
| [GitHub 仓库解析（github_parser）](src/plugins/github_parser/README.md) | 无 QQ 命令；自动事件、后台服务或网页入口 |
| [Gitee 仓库解析（gitee_parser）](src/plugins/gitee_parser/README.md) | 无 QQ 命令；自动事件、后台服务或网页入口 |
| [X 帖子解析（x_parser）](src/plugins/x_parser/README.md) | `/搜X` |
| [微博帖子解析（weibo_parser）](src/plugins/weibo_parser/README.md) | 无 QQ 命令；自动事件、后台服务或网页入口 |
| [知乎链接解析（zhihu_parser）](src/plugins/zhihu_parser/README.md) | 无 QQ 命令；自动事件、后台服务或网页入口 |
| [北邮人论坛解析（byr_parser）](src/plugins/byr_parser/README.md) | 无 QQ 命令；自动事件、后台服务或网页入口 |
| [自动回戳（poke_back）](src/plugins/poke_back/README.md) | 无 QQ 命令；自动事件、后台服务或网页入口 |
| [群聊复读（repeat_machine）](src/plugins/repeat_machine/README.md) | 无 QQ 命令；自动事件、后台服务或网页入口 |
| [引用撤回（shut_up）](src/plugins/shut_up/README.md) | 无 QQ 命令；自动事件、后台服务或网页入口 |
| [群消息监控台（message_dashboard）](src/plugins/_message_dashboard/README.md) | 当前关闭，开启后重启 |
| [Oopz 房间监控（oopz_monitor）](src/plugins/oopz_monitor/README.md) | 无 QQ 命令；自动事件、后台服务或网页入口 |
| [RSSHub 启动器（rsshub_launcher）](src/plugins/rsshub_launcher/README.md) | 无 QQ 命令；自动事件、后台服务或网页入口 |
| [NapCat 启动器（napcat_launcher）](src/plugins/napcat_launcher/README.md) | 无 QQ 命令；自动事件、后台服务或网页入口 |
| [GPT-SoVITS 启动器（gptsovits_launcher）](src/plugins/gptsovits_launcher/README.md) | 无 QQ 命令；自动事件、后台服务或网页入口 |
| [浏览器退出清理（htmlrender_soft_shutdown）](src/plugins/htmlrender_soft_shutdown/README.md) | 无 QQ 命令；自动事件、后台服务或网页入口 |
| [内置回声（echo）](pyproject.toml) | `/echo` |
<!-- command-catalog:end -->

### 功能与配置导航

上表列出了每个插件的入口，具体参数、全部别名、触发条件和权限放在各插件 README 与
[完整命令参考](docs/COMMAND_REFERENCE.md) 中统一维护。主文档保留安装、全局配置与部署说明。

| 想做的事 | 从哪里开始 |
|---|---|
| 查普通聊天用的模型 | `/聊天模型` 或 `/聊天模型 列表` |
| 切换普通聊天模型 | AI 记忆维护者发 `/聊天模型 切换 gemini`。私聊直接聊和群里 @ bot 都立即生效，重启后保留 |
| 恢复内置模型顺序 | `/聊天模型 切换 默认`，恢复 `grok → wbflash → deepseek` |
| 单独问指定模型 | `/grok 问题`、`/gemini 问题` 等，每次只使用本条文字和直接附图 |
| 查看角色想法 | `/think` 直接显示上一轮标记的角色台词。带问题时，有角色台词就先发台词再发答案 |
| AI 识图、语音、个人与群记忆 | [AI 聊天（ai_chat）](src/plugins/ai_chat/README.md)、[命令权限](docs/COMMANDS.md) |
| 存图、OCR、描述/向量检索、配字 | [图片管理（image_store）](src/plugins/image_store/README.md) |
| Pixiv 描述/标签搜索及作品解析 | [Pixiv 作品解析（pixiv_parser）](src/plugins/pixiv_parser/README.md) |
| X 用户昵称候选、订阅及测试 | [X 动态订阅（twitter_monitor）](src/plugins/twitter_monitor/README.md)；有 @ 用账号，无 @ 查昵称 |
| B站动态订阅或 Steam 游戏通知 | [B站动态订阅（bilibili_monitor）](src/plugins/bilibili_monitor/README.md)、[Steam 游戏监控（steam_monitor）](src/plugins/steam_monitor/README.md) |
| Oopz 房间通知 | [Oopz 房间监控（oopz_monitor）](src/plugins/oopz_monitor/README.md) |
| 提醒、知识记录、聊天总结或开黑 | [定时提醒（reminders）](src/plugins/reminders/README.md)、[聊天知识库（group_knowledge）](src/plugins/group_knowledge/README.md)、[群聊总结（chat_summary）](src/plugins/chat_summary/README.md)、[开黑组队（game_party）](src/plugins/_game_party/README.md) |
| 日语查词、宝可梦或猫图 | [MOJi 日语查词（moji_dict）](src/plugins/moji_dict/README.md)、[宝可梦与猫图（web_demo）](src/plugins/web_demo/README.md) |
| 全局插件开关、普通命令白名单、本群开关与安静 | [全局插件开关（plugin_manager）](src/plugins/plugin_manager/README.md)、[命令白名单（whitelist）](src/plugins/whitelist/README.md)、[群聊设置（group_settings）](src/plugins/group_settings/README.md) |
| 群消息查看、附件展开、网页发送与插件管理（当前禁用） | [群消息监控台（message_dashboard）](src/plugins/_message_dashboard/README.md) |
| RSSHub、NapCat、GPT-SoVITS 随启动拉起 | [RSSHub 启动器（rsshub_launcher）](src/plugins/rsshub_launcher/README.md)、[NapCat 启动器（napcat_launcher）](src/plugins/napcat_launcher/README.md)、[GPT-SoVITS 启动器（gptsovits_launcher）](src/plugins/gptsovits_launcher/README.md) |

链接解析平台与自动互动也在上表及完整参考中逐项列出。支持链接、登录条件、代理和发送限制
以对应插件 README 为准；目录启用不代表实际加载成功，联调时查看日志。

聊天里的全局开关改目录名，**手动重启后生效**；本群开关和安静模式保存后立即影响后续响应。
管理员角色在 `src/admin_roles.json` 按用途分配，空名单表示无人获权；普通命令白名单为空则开放。
网页监控台（当前禁用）启用后使用独立的本机/令牌鉴权。四种设置的范围详见 [COMMANDS.md](docs/COMMANDS.md)。

### 命令说明的维护方式

菜单显示名、各插件 README 的标题与“命令与触发”小节、上方速查表和完整参考共用
`src/command_catalog.py`。添加或修改入口后，在 `qqbot1/` 执行：

```powershell
.\.venv\Scripts\python.exe scripts/check_command_catalog.py
.\.venv\Scripts\python.exe scripts/sync_command_docs.py
.\.venv\Scripts\python.exe scripts/sync_command_docs.py --check
.\.venv\Scripts\python.exe scripts/build_source_index.py
```

检查脚本逐个比较源码中的主命令、别名及管理员角色；模型命令运行时读取已加载的公开命令名。
同步脚本只更新公开说明，不读取密钥或运行数据；不要手工编辑生成标记之间的内容。
人工联调步骤见 [功能验证清单](docs/新功能验证清单.md)。

---

## 四、配置说明

北邮人、B站订阅、微博、知乎和 X 可以通过[浏览器登录脚本](docs/COOKIE_LOGIN.md)
获取登录态，不必手工复制 Cookie；下表的 Cookie 环境变量仍可作为后备。

| 键 | 必填 | 说明 |
|---|---|---|
| `DRIVER` | 是 | FastAPI 驱动：`~fastapi` |
| `HOST` / `PORT` | 按部署 | NoneBot 监听地址/端口；与 NapCat 反向 WebSocket 配置保持一致 |
| `OUTBOUND_PROXY_PRIMARY` / `OUTBOUND_PROXY_FALLBACK` | 否 | 已接入模块的主/备用出站代理，见下文 |
| `STEAM_PROXY` / `STEAM_DIRECT_FALLBACK` | 否 | Steam 后备代理候选 / 代理 API 失败后是否直连，默认不自动回退 |
| `BILIBILI_COOKIE` | 用 B 站订阅时配置 | B 站登录 Cookie，失效或风控时按插件 README 排查 |
| `GPT_SOVITS_DIR` / `GPT_SOVITS_PYTHON` / `GPT_SOVITS_REF_AUDIO_PATH` | 用本地语音时配置 | 独立服务目录、Python 路径和参考音频 |
| `MESSAGE_DASHBOARD_*` | 否 | 仅在目录启用（去掉 `_` 前缀）后生效：自动打开、保留天数/条数、访问令牌等，详见 [_message_dashboard README](src/plugins/_message_dashboard/README.md) |
| `GITHUB_TOKEN` / `GITEE_TOKEN` | 否 | 仓库解析 API 的可选凭证 |
| `X_BEARER_TOKEN` / `X_RSSHUB_BASE` / `X_PROXY` | 否 | X 单帖解析的官方凭证、RSSHub 和代理；无官方密钥时复用 X 登录态按 ID 读取 |
| `BYR_COOKIE` | 否 | 北邮人论坛登录 Cookie；受限帖子需有效登录凭证，配置方法见插件 README |
| `WEIBO_APP_KEY` / `WEIBO_ACCESS_TOKEN` / `WEIBO_COOKIE` / `ZHIHU_COOKIE` | 否 | 社交链接解析的可选凭证 |
| `OCR_API_KEY` / `OCR_BASE_URL` / `OCR_MODEL` | 否 | 图库 OCR 与图片描述的模型覆盖配置。默认复用 `ai_chat/models.json` 的 Grok |
| `STEAM_API_KEY` | 是（用 Steam 插件时） | Steam Web API Key（供 `steam_monitor` 插件用，在 https://steamcommunity.com/dev/apikey 申请） |
| `OOPZ_LOGIN_PHONE` | 是（用 Oopz 插件时） | Oopz 机器人小号登录手机号（供 `oopz_monitor` 插件用） |
| `OOPZ_LOGIN_PASSWORD` | 是（用 Oopz 插件时） | Oopz 机器人小号登录密码（供 `oopz_monitor` 插件用） |

模型连接参数放在 `src/plugins/ai_chat/models.json`，该文件在启动时读取。QQ 中切换普通聊天
模型后，所选命令名保存在 `src/plugins/ai_chat/data/chat_model.json`，保存后即可用于下一次普通聊天。

---

### 管理权限与命令命名

- `src/admin_roles.json`：`ai_memory`、`plugin_manager`、`subscriptions`、`group_settings`
  四种角色，空列表表示无人获权；每次管理员操作重新读取。群主身份不自动获得这些角色。
- `src/command_names.json`：管理 `/adm cmd` 菜单与 `/clrm me` 个人清除入口的名称及别名，不改变业务管理命令，改完手动重启。
- `whitelist/config.json`：普通插件命令白名单，空列表表示开放；不能代替管理员角色授权。
- 监控台使用本机/访问令牌鉴权，独立于 QQ 角色。具体参数与示例见 [COMMANDS.md](docs/COMMANDS.md)。

### 统一出站代理

`src/proxy_access.py` 按 `OUTBOUND_PROXY_PRIMARY`、`OUTBOUND_PROXY_FALLBACK`、插件提供的
旧代理候选顺序探测 TCP 端口，选择首个可连接的地址。未设置统一候选时，使用代码内的
`http://127.0.0.1:12334`、`http://127.0.0.1:7897`；全部不可用则返回空值，由调用方直连。
因此旧 `STEAM_PROXY` 留空不等于强制直连，端口可连接也不等于目标网站可达。

当前 Steam、B 站订阅和 RSSHub launcher 已接入；Twitter 配置模块已有调用，
但还缺少函数导入，限制见其 README。X/Pixiv 等其他插件按各自配置，勿假设全部统一。
修改 `.env.prod` 后重启机器人；已独立运行的 RSSHub 需重启服务才能继承新的代理环境。

---

## 五、目录结构

```
qqbot1/
├── .env.prod                  # 环境变量（含密钥，已被 gitignore）
├── pyproject.toml             # 项目与 NoneBot 配置（插件目录、依赖）
├── README.md                  # 本文档
├── docs/                      # 架构文档与部署指南
│   ├── ARCHITECTURE.md        #   项目架构与模块导航
│   ├── COMMANDS.md            #   管理命令、角色和改名规则
│   └── 新功能验证清单.md       #   测试群人工验证步骤
├── .venv/                     # 虚拟环境（依赖装在这里）
└── src/
    ├── admin_console.py       #   直接管理命令注册、角色校验与分派
    ├── admin_roles.json       #   管理角色名单（本机配置）
    ├── command_registry.py    #   集中命令名读取
    ├── command_names.json     #   管理菜单、个人清除名称与别名
    ├── proxy_access.py        #   统一出站代理选择
    ├── bot_core/              #   无副作用公共层（原子 JSON、后台任务生命周期）
    ├── command_access.py      #   白名单/管理员权限共用工具（帮助菜单用）
    ├── group_settings_access.py # 群设置只读访问（后台推送用）
    └── plugins/               # 本地插件目录
        ├── ai_chat/           #   多模型指令聊天 + 自然对话 + 语音（核心，已拆分 7 模块）
        ├── chat_summary/      #   群聊总结（/总结）
        ├── image_store/       #   图片存取图库（含 OCR + 语义搜索 + 表情制作，已拆分 6 模块）
        ├── bilibili_parser/   #   B 站链接解析（已拆分 3 模块）
        ├── bilibili_monitor/  #   B站 UP主 更新定时推送（已拆分 4 模块）
        ├── douyin_parser/     #   抖音链接解析（已拆分 3 模块）
        ├── video_description_parser/ # QQ 短视频和微信视频号分享简介
        ├── xiaohongshu_parser/#   小红书链接解析（已拆分 3 模块）
        ├── xianyu_parser/     #   闲鱼商品解析（已拆分 3 模块）
        ├── xiaoheihe_parser/  #   小黑盒帖子解析（已拆分 4 模块）
        ├── github_parser/     #   GitHub 仓库解析（已拆分 5 模块）
        ├── gitee_parser/     #   Gitee 仓库解析（已拆分 5 模块）
        ├── x_parser/          #   X / Twitter 单帖解析
        ├── weibo_parser/      #   微博单条内容解析
        ├── zhihu_parser/      #   知乎问题、回答和文章解析
        ├── byr_parser/        #   北邮人论坛帖子解析
        ├── _message_dashboard/#  当前禁用；启用后目录名为 message_dashboard，群消息 Web 监控台
        ├── moji_dict/         #   日语查词与词卡
        ├── pixiv_parser/      #   Pixiv 作品解析与图片转发（已拆分 3 模块）
        ├── twitter_monitor/   #   推特更新定时转发（依赖 RSSHub，已拆分 6 模块）
        ├── steam_monitor/     #   Steam 绑定 + 游戏进出监控（已拆分 5 模块）
        ├── oopz_monitor/      #   Oopz 语音房间进出监控与推送（已拆分 2 模块）
        ├── poke_back/         #   戳一戳回戳
        ├── repeat_machine/    #   复读机
        ├── shut_up/           #   闭嘴撤回/回怼
        ├── rsshub_launcher/   #   启动时自动拉起本地 RSSHub
        ├── gptsovits_launcher/#   启动时自动拉起 GPT-SoVITS 语音 API
        ├── napcat_launcher/   #   NoneBot 就绪后自动拉起 NapCat / QQ
        ├── plugin_manager/    #   插件总开关（/plugin）
        ├── whitelist/         #   分插件命令白名单（/白名单）
        ├── _game_party/       #   当前禁用；启用后目录名为 game_party，开黑组队（/开黑 /加入 /退出 /队伍 /解散）
        ├── reminders/         #   自然语言提醒（/提醒 /我的提醒 /取消提醒）
        ├── group_knowledge/   #   群知识库（/记住 /忘记 /群记忆 /查）
        ├── group_settings/    #   按群设置（/本群设置 /group switch /group quiet）
        └── web_demo/          #   外接 API 练习示例

（同级目录 `rsshub-server/` 是本地 RSSHub 服务，`NapCat.Shell/` 是 QQ 协议端，均不属于机器人 Python 源码。）
```

---

## 六、重要备注

### 1. 插件开关

- 插件开关由 `plugin_manager` 改名实现，重启生效；不要随意重命名被其他插件按固定路径读取配置的目录（尤其 `ai_chat`）。

### 2. 发文件接口（NapCat）

NapCat 使用 OneBot 11 标准接口：

- 私聊发文件：`upload_private_file`
- 群聊发文件：`upload_group_file`

> 注意：NapCat **不支持** `send_private_file` / `send_group_file`（那是 go-cqhttp 的扩展名），会报 `retcode=1404`。

### 3. 安全提醒

请将 `.env.prod`、模型配置、浏览器登录态、语音样本、日志、数据库和导出包留在本机。分享故障信息前请先核对[数据处理与权限](docs/DATA_HANDLING.md)。

---

## 七、踩坑记录（按问题查阅）

1. **NapCat 发文件接口名**：要用 `upload_private_file` / `upload_group_file`，**不要用** `send_private_file` / `send_group_file`（那是 go-cqhttp 的扩展名，NapCat 不支持，会报 `retcode=1404 不支持的Api`）。

2. **装依赖要指定项目 Python**：用 `.venv\Scripts\python.exe -m pip install 包名`，不要直接 `pip install`，否则可能装到全局 Python 而不是项目虚拟环境，导致机器人加载不到。

3. **改代码要重启才生效（或开启热重载）**：`nb run` 默认没有热重载，改完插件代码要 `Ctrl + C` 停掉再 `nb run` 重启。开发时可以直接用 `nb run -r`（`--reload`）启动——它会监听项目里的 `*.py` 和 `pyproject.toml`，文件一变就自动重启机器人（`.venv`、`__pycache__` 等会自动忽略）。

   > 注意：`nb run -r` 的“热重载”其实是**整个进程自动重启**，不是不重启的原地热更新，所以：
   > - 内存里的回戳冷却、上一句 `/think` 的角色台词等会清空。SQLite 中的聊天记忆和已保存的普通聊天模型选择会保留。
   > - 重启瞬间会断开并重连 NapCat，一般 1~2 秒内自动恢复。
   > - 改 `.env.prod` 不会触发重载（它不监听 .env），改配置仍需手动重启。

---

## 八、关于「有没有 UI」

**群消息监控台默认关闭。** 如需记录群消息，先确认[数据范围和访问权限](docs/DATA_HANDLING.md)。维护者需要同时启用插件目录（`/plugin 开 message_dashboard`）并在 `.env.prod` 设置 `MESSAGE_DASHBOARD_ENABLED=true`，再手动重启。启动成功后，可在本机浏览器打开以下地址。

```text
http://127.0.0.1:8081/message-dashboard/
```

上面的 `8081` 是地址示例；实际端口由 `.env.prod` 的 `PORT` 决定，以启动日志打印的入口为准。
自动打开浏览器默认关闭。Windows 桌面用户可在 `.env.prod` 设置 `MESSAGE_DASHBOARD_AUTO_OPEN=true`，保存后重启。

页面可以切换群和 Bot、区分指令与普通消息、按关键字搜索、暂停自动刷新、翻看更早记录；
选择群后还能发送纯文字，图片和合并转发可按需展开；插件管理支持本群即时开关和全局重启后开关。
默认保留最近 7 天、最多 20000 条群消息到本机 SQLite；只记录插件启用以后收到的内容，
不会补回过去的聊天，也不会把“收到指令”当成“执行成功”。语音、视频和文件仍显示摘要。

默认仅本机可访问；从其他设备或反向代理访问，需要设置 `MESSAGE_DASHBOARD_TOKEN`。
令牌同时允许查看记录、发送群消息和管理插件，请妥善保管。
完整操作与配置见 [_message_dashboard 使用说明](src/plugins/_message_dashboard/README.md)。


### 耗时功能的运行控制与健康状态

Steam 支持 `/steamcheck` 查询本群成员和动态头像 GIF 通知；B站/X 使用持久化投递队列。
订阅默认合并 60 秒内同一来源的最多 8 条更新；管理员可用 `/bili digest`、
`/twitter digest` 按群开关。自动分享解析使用统一结果结构和同群成功发送后去重。
引用视频发送 `/转gif 5 3 --宽 480 --文字 示例字幕`，截取第 5 秒起的 3 秒并加字。
各功能允许连续请求和同时处理，统一业务并发与每分钟次数限制已取消；监控台启用时，底部可查看插件实际加载、正在运行的任务和最近业务阶段状态（当前监控台目录禁用则无此页面）。
B站/X 投递失败日志会附带 OneBot `retcode`/`wording`（见 `subscription_queue`）。
配置与边界说明见 [运行控制文档](docs/RUNTIME_CONTROL.md)。

## 2026-11-05 ai_chat 记忆与表情图库改用 SQLite

- 新数据库：`data/ai_chat.db`（标准库 sqlite3，WAL 模式；`src/plugins/ai_chat/db.py` 提供共用连接、可重入锁和 `transaction()` 事务）。
- 表：
  - `topics` / `topic_pending`：群话题（键 `g<群号>`）和私聊话题（键 `p<QQ>`）的摘要与待摘要消息缓冲。
  - `user_profiles` / `user_pending`：个人档案和待更新消息。
  - `stickers`：图库元数据，`hash` 唯一，`scene` 列存适用场景，`data` 列存完整条目 JSON。
  - `sticker_tags`：标签。
  - `sticker_usage`：发送次数、最后使用时间和最后使用的群或私聊。
- 图片文件仍在 `data/contextual_stickers/images/`。BM25 选图逻辑不变：启动时把 `stickers` 表读进内存再算。
- 迁移只做一次：库里对应表为空、且旧文件存在时，导入 `data/ai_chat_memory.json` 和 `data/contextual_stickers/index.json`，然后把旧文件改名为 `*.json.migrated`。旧文件不会被删除。
- 写入：
  - 记消息时只追加一行，超过 120 条的旧行会被裁掉。
  - 摘要更新和图库改动用事务写入。
  - 所有读写都经过 db.py 的锁，事件循环内和 `asyncio.to_thread` 中调用都安全。
### 对话历史、群近日摘要与高频梗

对话历史、群近日摘要和高频梗也保存在 `data/ai_chat.db`。旧的 `chat_history.json`、
`data/group_diary.json` 和 `data/group_memes.json` 只用于一次性迁移，成功导入后保留为
`*.json.migrated`。SQLite 的实现位于 `src/bot_core/sqlite_store.py`，测试可用 `AI_CHAT_DB` 指定临时库。

`models.json`、`qq_face_catalog.json` 和普通聊天的模型选择仍各自保存为 JSON。

## 配置与运维补充（优化批次）

### 环境变量模板

仓库根目录提供 `.env.example`（按功能分块、含推荐默认）。复制为 `.env.prod` 后填真实 Key；**不要**把密钥提交进 git。现有 `.env.prod` 无需改名即可继续用。

### 健康检查

- `/botinfo`：延迟、插件数、人设
- `/botstatus`（管理员）：再查 NapCat、DeepSeek、语音、SQLite
- 启动时有一次软检查，只写日志


### 数据备份

- 命令：`/botbackup`（管理员）或脚本 `python scripts/backup_ai_chat.py`
- 备份目录：`data/backups/<时间戳>/`，默认保留最近 7 份（`AI_CHAT_BACKUP_KEEP`）
- 在线备份使用 SQLite 快照，包含写入日志中已提交的记录。完成完整性检查和可选的图片复制后才显示正式目录，同一秒的多次备份分别保存。
- 恢复前先停 Bot，另存当前数据库及同名 `-wal`、`-shm` 文件。新快照只需复制其中的 `ai_chat.db` 到 `data/ai_chat.db`。旧版备份可能还依赖同目录下的写入日志，需一起核对。旧 JSON 的迁移副本保存在 `*.migrated`。

### 匹配器优先级

见 [docs/matcher_priorities.md](docs/matcher_priorities.md)。nbnhhsh 已改为仅命令触发。

### 记忆质量

写入个人/话题记忆前会过滤手机号、邮箱、身份证号等明显 PII；摘要失败时保留旧摘要并打日志。
