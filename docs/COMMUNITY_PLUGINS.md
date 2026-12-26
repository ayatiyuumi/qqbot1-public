# 社区插件接入与验证

接入日期：2026-10-03，2026-10-04 新增 emojimix 和 comment_analysis，2026-10-13 新增 fortune / who_at_me / antirecall / follow_withdraw / tarot。十个包通过 `src/plugins/` 下的本地目录加载，上游数据与绘图实现由发布包提供。不要再在 `pyproject.toml` 添加它们的第二份加载声明，否则可能绕过本地管理或重复注册。

| 管理名 | 发布包与版本 | 常用入口 |
|---|---|---|
| anime_trace | nonebot-plugin-anime-trace 0.2.3 | `/识别角色 [gal]` + 图片 |
| pic_search | YetAnotherPicSearch 2.0.10 | `/搜源` + 图片，需 SauceNAO Key |
| wordcloud | nonebot-plugin-wordcloud 0.11.1 | `/今日词云`、`/我的今日词云` |
| memes | nonebot-plugin-memes 0.8.1 | `/表情包制作`、`/摸 自己` |
| elf_rss | ELF-RSS 2.6.25+qqbot1.1 | `@机器人 /add 名称 RSS地址` |
| emojimix | nonebot-plugin-emojimix 0.4.1 | `😎+😁`、`/emojimix 😎 😁` |
| comment_analysis | nonebot-plugin-comment-analysis 0.2.3 | `/b站分析 BV号`、`/b站热评 BV号` |

## 安装与首次初始化

在项目目录执行：

全新环境需安装 Git。第二条命令按项目安装脚本的要求构建 pyncm，已有对应 wheel 时可以跳过。

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip wheel --no-deps -w .community-wheels "pyncm @ git+https://github.com/Code-MonkeyZhang/pyncm.git"
.\.venv\Scripts\python.exe scripts/install_community_plugins.py
.\.venv\Scripts\python.exe scripts/check_community_plugins.py --initialize-database
```

已有 `.venv` 时跳过第一行。安装脚本会下载、校验并构建两份元数据兼容 wheel，然后安装整个项目并运行 `pip check`。兼容包带 `+qqbot1.1`，不能仅用普通 PyPI 的 `pip install -e .` 从零重建，应使用此安装脚本。

初始化脚本只加载社区接入目录（当前十个），使用空环境文件，不连接 QQ，不加载外部服务 launcher。它升级项目默认的 LocalStore SQLite 数据库并验证迁移，无须在生产配置中关闭启动检查。若以后配置自定义数据库 URL，应在该配置下用 ORM 的正常迁移流程处理，不能让此脚本代替自定义库迁移。

词云的历史迁移脚本会尝试查找旧 datastore 插件；新安装未装旧插件时，可能打印一次导入失败日志后跳过旧数据搬迁。这不是必需依赖缺失，以脚本后续 `DATABASE_MIGRATIONS_OK` 为迁移核验结果。

`.env.prod` 的 DRIVER 应包含 HTTPX：

```dotenv
DRIVER=~fastapi+~httpx
# 如需网络搜源，在本机填写真实值，不要上传密钥。
SAUCENAO_API_KEY=
```

其他默认项由本地入口补充，环境文件已有配置优先。重启整个机器人后生效。

## 为什么有兼容 wheel

当前环境是 Python 3.14、NoneBot 2.5、Pydantic 2、Pillow 12。PicImageSearch 3.12.11 的 lxml 上限不允许具有 Python 3.14 wheel 的 lxml 6；ELF-RSS 2.6.25 的 Pillow/tenacity 上限与搜图插件的要求冲突。安装脚本只调整三项依赖声明：

- PicImageSearch：`lxml>=5.4,<7`。
- ELF-RSS：`Pillow>=10.4,<13`、`tenacity>=9.1.2,<10`。

上述仅调整依赖声明的包保留原有 Python 源码和许可证，脚本重新计算 wheel RECORD。每个包的 PyPI 下载地址、原始 SHA256 和变更记录位于 `.community-wheels/*-provenance.json`。这属于项目兼容接入，不代表上游官方已经声明支持所有这些版本。

## 管理方式

`src/community_plugins.py` 把上游响应器名映射到上述管理名。因此 `/plugin`、`/group switch`、白名单和监控台继续使用本地目录名，例如 `/group switch 关 elf_rss`。实际管理命令直接发送，内部检查相应角色；`/adm cmd` 只查询管理菜单。全局目录开关改后重启，本群开关立即生效。

定时词云和 RSS 群推送额外检查安静模式/本群禁用。词云的被动消息记录仍继续；RSS 静音期间跳过的更新不补发。社区插件内部的管理员权限仍遵从它们各自的群管理员、群主、SUPERUSERS 规则，不能由本项目管理角色替代。

## 离线验证

```powershell
.\.venv\Scripts\python.exe scripts/check_community_plugins.py --check-search --render
.\.venv\Scripts\python.exe scripts/check_command_catalog.py
.\.venv\Scripts\python.exe scripts/sync_command_docs.py --check
```

第一条使用隔离目录、离线测试 Key 字符串，核对真实响应器注册、SQLite 迁移、定时发送拦截、角色命令边界，以及词云与表情的实际渲染。不会使用该测试字符串访问搜索引擎，也不会发送 QQ 消息。图片输出在 `.community-check/`，生产配置中不写入测试 Key。

网络角色识别、真实搜图结果、具体 RSS 源的可用性和 QQ 收发需重启后联调；离线加载通过不等于外部接口已全部联通。

2026-10-03 的历史验证：五个包加载、社区主命令注册、数据库升级与正常启动模式检查、群开关/白名单、定时词云上下文清理及 RSS 静音不积压均通过；词云 1920×1200 与一个文字表情实际生成成功，表情引擎发现 300 个模板。相关回归 55 项通过。扩大到全项目时 201 项中 198 项通过，3 项北邮人登录提示断言仍要求旧 `BYR_COOKIE` 文案，当前实现已改为 `login_cookies.py` 提示；该插件及测试不在本次修改范围。

## 新增插件的本地接入

抽签插件的兼容安装包使用修改过的 `config.py`。原作者信息、修改说明及 MIT 许可见[第三方代码声明](../THIRD_PARTY_NOTICES.md)。

2026-10-04 边界收尾：完整结果缓存可在视频详情先过期后直接按 BV/av 返回；
评论/弹幕词云独立记录状态并区分失败原因；Emoji PNG 入缓存前验证结构、像素解码和尺寸。
监控台展示耗时查询数、类别工作数和缓存累计命中；AI 合并重复句子并保留样本内频次，
只有刷屏/简单应声且有效内容不足时正常跳过，词云原始频次不变。
新增 `tests.test_community_boundaries` 的16项回归，连同相关测试共135项通过；
`node tests/test_dashboard_health.cjs` 验证实际前端脚本的指标、词云失败保留与鉴权清理；当前为7列，统一业务限流的受限阶段列已移除。
测试使用空环境文件和模拟接口，未调用真实模型、未发送QQ消息。

`emojimix` 复用上游 emoji 数据与组合 URL 算法，本地负责触发、统一代理、30 秒总超时、1 MiB 图片上限和 32 组一天缓存。并发查询同一组合只下载一次，确认不存在的组合另缓存 5 分钟（最多 32 组），网络失败不缓存。直接输入 `😎+😁` 也接受该插件的普通命令白名单检查，并记录图片下载与校验阶段的运行数量。

`comment_analysis` 复用上游词云绘图和字体，移除上游自动解析响应器，避免与现有 B站解析重复回复。只通过 `/b站分析`、`/b站热评` 主动抓取，可引用视频卡片；完整分析支持 `--no-ai`。评论最多 100 条、弹幕最多均匀选取 500 条，支持分P；成功的抓取阶段缓存五分钟，部分接口失败保留已取得的结果并单独重试失败阶段。BV/av、查询模式和分P按实际内容身份复用数据；词云与 AI 成功结果也有容量和有效期上限，见插件 README。

评论分析复用现有 AI 模型配置与 B站登录信息，按实际阶段使用 parser/memes/ai 容量；查询入口仍限流且全程保留用户占位。Emoji 合成仅在实际下载时占 memes 容量，缓存命中也遵守查询次数限制。两个插件都支持本群开关、安静模式和 Web 健康监控；无需额外启用上游自动视频下载或单独配置上游 AI Key。具体参数见各自 README。

新增接入专项回归：`.\.venv\Scripts\python.exe -m unittest tests.test_new_community_plugins -q`，覆盖真实词云绘图、请求体积和样本限制、错误提示、短链边界、缓存、群设置与白名单。

按阶段占位验证：`tests.test_phased_workload` 的 13 项测试覆盖 AI 忙时热评/无AI查询可用、抓取/绘图/模型占位转换、缓存命中、每类别仅扣一次额度、线程取消、共享任务取消、资源拒绝的健康记录和 NoneBot 用户占位回收；包含其它相关回归共 119 项通过。真实模型和 QQ 投递未用于测试。

第二轮优化（2026-10-04）：新增 `tests.test_community_optimizations` 的 23 项行为测试，覆盖请求合并与取消清理、分阶段线路回退、BV/av 和分P缓存复用、缓存到期与容量、登录/模型变化、正常跳过与真实绘图故障，以及 AI 输入的均匀选样。含现有运行控制、B站解析、命令清单和监控台的相关回归共 106 项通过；真实 Emoji/B站接口再次成功，公开视频取得 10 条评论、500 条弹幕。AI 使用模拟接口验证，没有使用真实模型凭据或发送 QQ 消息。

2026-10-04 验证：七个包隔离加载、社区命令核对、数据库迁移检查及旧词云/表情绘图通过；新增专项与相关回归共 52 项通过。真实 Emoji Kitchen 请求得到 534×534 PNG；未使用 Cookie 的公开 B站视频测试取得 10 条评论、500 条弹幕，无接口警告。评论分析优先直连，避免当前代理出口对视频详情返回 HTTP 412。新增词云实际绘图为 1000×800。AI 请求使用模拟接口验证，真实模型调用与 QQ 投递仍需启动后使用命令验证。


## 2026-10-12 added

| fortune | nonebot-plugin-fortune 0.4.12+qqbot1.1 | `/今日运势`、`原神抽签` |
| tarot | nonebot-plugin-tarot 0.4.0.post4+qqbot1.1 | `/占卜`、`/塔罗牌`；资源 `data/tarot` |
| who_at_me | nonebot-plugin-who-at-me 0.3.3+qqbot1.1 | `谁艾特我`、`/清除数据库` |
| antirecall | nonebot-plugin-antirecall 0.1.4 | `/group switch 开 antirecall`（默认全关） |
| follow_withdraw | nonebot-plugin-follow-withdraw 0.2.0 | 用户撤命令消息时 Bot 跟随撤回回复；`清除消息记录` |



> `antirecall` 默认所有群关闭，需本群显式开启。

## 2026-10-16 added

| flo_luck | nonebot-plugin-flo-luck 0.2.1 | `/jrrp`、`/jrrp.rank` |
| nbnhhsh | nonebot-plugin-nbnhhsh 0.2.3 | `/nbnhhsh`、`/好好说话`（仅命令） |
| boardgame | nonebot-plugin-boardgame 0.4.1 | @机器人 + 五子棋/围棋/黑白棋；依赖 htmlrender 0.4.0 |

`flo_luck` / `nbnhhsh` / `boardgame` 默认常开（非 OPT_IN）。棋类需 Playwright Chromium。nbnhhsh 只响应命令，不再旁听疑问句，也不做自动划词。

| multincm | nonebot-plugin-multincm 1.3.1.post1+qqbot1.1 | /点歌、/歌词；默认卡片+语音 |

multincm 默认常开。兼容 wheel 放宽 htmlrender（复用 0.4.0）与 cachetools（兼容 ELF-RSS）。pyncm 用 .community-wheels 中的 Code-MonkeyZhang fork wheel。语音依赖 silk-python + imageio-ffmpeg 自带 ffmpeg。NapCat 音卡签名一般不必配 NCM_CARD_SIGN_URL。兼容包去掉了上游 /get 别名（避免与 image_store 冲突）。

| what2eat | nonebot-plugin-what2eat 0.3.6+qqbot1.1 | 今天吃/喝什么；资源 `data/what2eat` |

`what2eat` 默认常开。兼容 wheel 放宽 httpx/aiofiles/apscheduler，配置改用 pydantic.v1，并把 `apscheduler` 的 `require` 挪到 import 之前（否则 NoneBot 2.5 会加载失败）；群菜单改为 `/群菜单`（避让 help）。吃饭小助手默认关（`GREETING_GROUPS_ID` 空），群管开启后才会定时问候。`WHAT2EAT_AUTO_UPDATE` 默认关。
