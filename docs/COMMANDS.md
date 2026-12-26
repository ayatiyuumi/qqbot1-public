# 命令菜单与内置管理权限

## 1. 三个菜单分别显示什么

菜单和文档共用一套显示名。例如“天气查询（`weather`）”可以用 `/cmd 天气查询` 或 `/cmd weather` 查看。
管理插件时，`/plugin` 和 `/group switch` 仍使用括号内的英文 ID。显示名不会改变已有命令、角色或群设置。

| 菜单 | 展示内容 | 查询示例 |
|---|---|---|
| `/help` | 当前可用功能的分类卡片，以及普通、管理菜单的使用说明 | `/help`、`/help 文字` |
| `/cmd` | 普通入口的分类目录；指定分类查看插件导航，指定插件展开帮助卡片与参数表格 | `/cmd`、`/cmd 图片`、`/cmd image_store`、`/cmd 全部` |
| `/adm cmd` | 已获角色权限的管理分类；指定插件后列出参数、操作范围和角色 | `/adm cmd`、`/adm cmd 订阅`、`/adm cmd twitter` |

**`/adm cmd` 只查询管理菜单，不执行管理操作，也不会授予权限。**
普通菜单不混入管理操作；管理菜单不混入普通命令。未获权、目录已关闭的命令会隐藏；
私聊菜单隐藏只能在群聊执行的入口。没有可用管理命令时会明确提示。
`/cmd 可用` 显示分类目录；`/cmd 全部` 直接展开完整帮助卡片与表格，两者与 `/cmd` 一样按当前普通权限筛选。
`/adm cmd 全部` 同样可展开全部获权管理入口；旧 `/cmd 管理员` 会引导到 `/adm cmd`。

菜单分为聊天与识图、图片与创作、链接解析、订阅与提醒、群聊工具、互动与工具、系统管理七类。
「群聊工具」含早报、天气、油价、金价、限行、假期、语录、[猜群友](../src/plugins/quote_quiz/README.md)、抽人、热搜等；
「互动与工具」含一言、答案之书、汇率、翻译等。空分类自动隐藏。
分类名是实际查询参数，例如 `/cmd 图片与创作`、`/cmd 链接解析`、`/cmd 群聊工具`、`/adm cmd 系统管理`；
也可用短名 `/cmd 图片`、`/cmd 链接`、`/cmd 群工具`、`/adm cmd 订阅`。插件查询保留原有名称与别名，
例如 `/cmd 图库` 仍只查看 image_store，`/cmd 天气` 只查看天气。图片里的导航文字需作为指令发送，图片本身没有点击交互。

三个菜单默认渲染为图片，长清单按高度分页并附页码。末尾加 `文字` 可取得便于复制的
文字版；渲染失败回退文字，某一页发送图片失败时仅回退该页。`/help`、`/cmd`、`/adm cmd`
的查看入口对所有人开放，实际内容仍按权限筛选。插件目录启用不保证已经加载成功，
本群开关和安静模式仍可能暂停业务响应，实际情况以加载日志为准。

离线 [完整命令参考](COMMAND_REFERENCE.md) 保留所有入口及授权条件，供维护者查看。

## 2. 管理命令直接发送

实际管理操作已去掉 `/adm` 前缀，机器人在内部检查角色；知道命令名并不表示可以执行。
例如原 `/adm plugin` 现在是 `/plugin`，原 `/adm twitter sub @账号名` 现在是 `/twitter sub @账号名`。
旧 `/adm ...` 业务格式不再执行操作，会提示 `/adm cmd` 的菜单用法。

### 中文命令与旧格式迁移

| 以前的写法 | 现在的写法 | 说明 |
|---|---|---|
| `/推特测试 博主名 [群号]` | `/twitter test 博主名 [群号]` | 旧中文入口已停用；测试需 `subscriptions` 角色，会实际向目标群发消息 |
| `/推特订阅 @账号名 [群号]` | `/twitter sub @账号名 [群号]` | 有 @ 直接订阅；无 @ 搜索昵称候选，选好后再用 @账号名确认 |
| `/推特取消 昵称或@账号名 [群号]` | `/twitter unsub 昵称或@账号名 [群号]` | 取消目标群的订阅，需 `subscriptions` 角色 |
| `/adm plugin`、`/adm group quiet ...` 等业务格式 | `/plugin`、`/group quiet ...` 等直接业务命令 | 去掉 `/adm` 前缀；查看管理菜单仍用 `/adm cmd` |

英文命令按文档使用小写，并保留命令与参数之间的空格，例如 `/twitter test @账号名`，
不要写成 `/Twitter test` 或 `/twittertest`。`/推特列表`、`/xlist`、`/推特` 仍是有效的列表入口。
B站的 `/b站测试` 及 `/B站测试`、`/bili测试`、`/btest` 别名也仍有效；当前没有 `/bili test` 入口。
B站测试按 `bilibili_monitor` 普通白名单控制，Twitter 测试按 `subscriptions` 角色控制，
两者都会实际发送群消息；使用英文不改变授权规则。

### 当前管理操作

| 命令 | 所需角色 | 作用与范围 |
|---|---|---|
| `/聊天模型 切换 模型名` | `ai_memory` | 立即切换全局普通聊天，选择在重启后保留 |
| `/聊天模型 切换 默认` | `ai_memory` | 恢复内置模型顺序 `grok → wbflash → deepseek` |
| `/clrm QQ号 [群号]` | `ai_memory` | 清除指定成员在当前群/指定群的长期 AI 记忆 |
| `/clrm ctx [群号]` | `ai_memory` | 只清除当前群/指定群的近期 AI 群聊上下文 |
| `/clrm group [群号]` | `ai_memory` | 清除当前群/指定群全部成员长期记忆和近期上下文 |
| `/plugin`、`/plugin 列表` | `plugin_manager` | 查看全局插件目录开关状态 |
| `/plugin 关 名字...`、`/plugin 开 名字...` | `plugin_manager` | 改目录名，手动重启后生效；多个插件以空格隔开 |
| `/plugin 全部关`、`/plugin 全部开` | `plugin_manager` | 批量调整；本入口只保护 `plugin_manager` 自身 |
| `/bili sub UID或UP主名 [群号]`、`/bili unsub UID或UP主名 [群号]` | `subscriptions` | 添加/取消 B站订阅；私聊必须提供群号 |
| `/twitter sub @账号名或昵称 [群号]`、`/twitter unsub 昵称或@账号名 [群号]` | `subscriptions` | 有 @ 直接订阅，无 @ 搜索候选后确认；取消只查已有订阅，私聊必须提供群号 |
| `/twitter test 博主名 [群号]` | `subscriptions` | 抓取最新推文并实际发送到目标群；私聊必须提供群号 |
| `/bili digest 开\|关\|状态 [群号]`、`/twitter digest 开\|关\|状态 [群号]` | `subscriptions` | 按群设置订阅摘要，默认合并 60 秒内同一来源的最多 8 条更新 |
| `/steam library 开\|关\|状态 [群号]` | `subscriptions` | 按群管理 Steam 游戏库新增播报；私聊必须提供群号 |
| `/group switch 关 插件名`、`/group switch 开 插件名`、`/group switch 列表` | `group_settings` | 仅在群聊中管理当前群插件开关，立即生效 |
| `/group quiet [时长]`、`/group quiet 夜间`、`/group quiet cancel` | `group_settings` | 仅群聊查看/设置安静模式，如 30分钟、2小时、23:00–07:00 夜间安静或取消 |

`/clrm me` 仍是普通入口，只清除自己在当前私聊或当前群的长期 AI 记忆，遵循 `ai_chat`
普通白名单；不会清除别人的记忆或近期群上下文。其它 `/clrm` 参数交给内部管理路由，
先检查 `ai_memory` 角色。自然对话的长期记忆按会话保存，切换普通聊天模型后可以接着聊。
`ctx` 不清除 `chat_summary` 的独立缓存或监控台 SQLite 记录。

`/聊天模型` 和 `/聊天模型 列表` 走 `ai_chat` 普通命令白名单，用来查当前选择和可选项。需要
单独问指定模型时用 `/grok 消息` 或 `/gemini 消息`，每次只提交本条文字与直接附图。
单发 `/think` 可看上一轮的角色台词，显示时无前缀。带问题的 `/think` 有角色台词就先发，
随后发送答案。详细行为见 [AI 聊天说明](../src/plugins/ai_chat/README.md)。

## 3. 角色配置

编辑项目的 `src/admin_roles.json`。下面仅为格式示例，QQ 号是占位；合并到现有配置，
不要用示例覆盖其它角色成员。

```json
{
  "roles": {
    "ai_memory": [123456789],
    "plugin_manager": [123456789],
    "subscriptions": [],
    "group_settings": [123456789]
  }
}
```

- 四个角色相互独立，获得一种角色不会自动获得其它权限。
- 数字或数字字符串均可；空列表、角色缺失或配置损坏都表示没有授权。
- 每次检查重新读角色文件，保存后下一次命令生效，不用重启。
- 群聊和私聊都检查角色，QQ 群主/群管理员身份不会自动获得这些项目角色。
- 旧插件 `config.json` 的 `admins` 字段不再决定这些管理操作的权限。
- 普通白名单不会阻止角色已授权的管理入口；管理员身份也不会自动绕过普通白名单。

路由、角色检查集中在 `src/admin_console.py`。业务插件加载时登记直接命令，插件未加载时
相应入口不可用。普通白名单和运行控制按响应器身份识别管理操作，不能靠输入一个命令
名字绕过授权；本群禁用与安静模式仍按所属业务插件判断。

## 4. 改菜单名与个人清除命令名

集中命名文件是 `src/command_names.json`，当前接入两个配置键。

| 配置键 | 默认用法 | 影响范围 |
|---|---|---|
| `ai_chat.clear_personal` | `/clrm me` | 普通用户个人记忆清除入口 |
| `admin.root` | `/adm cmd` | 仅管理菜单的名称/别名；不再给实际管理命令添加前缀 |

例如把管理菜单改为 `/manage cmd`，同时保留 `/adm cmd`：

```json
{
  "admin.root": {
    "name": "manage",
    "aliases": ["adm"]
  }
}
```

只修改对应条目，保留其它配置。`name` 不写 `/`，不含空白；`aliases` 是可选字符串数组。
自行避免与其它入口重名。格式错误按字段回退默认值或忽略无效别名。
保存后**手动重启机器人**；`nb run -r` 不保证监听 JSON 改动。
改管理菜单名不会改变 `/plugin`、`/twitter sub` 等实际管理命令；改个人清除名也不会改变
固定的管理入口 `/clrm QQ号`、`/clrm ctx` 和 `/clrm group`。
其它普通命令由各插件注册，动态模型命令来自模型配置的公开 `command` 名称。

## 5. 图片菜单的实现与参考

`src/bot_core/help_menu.py` 保存分类、插件与命令表格的数据结构；`command_catalog.py` 完成权限筛选后
生成同一份图片和文字内容。`/help` 使用两列分类卡片，`/cmd` 和 `/adm cmd` 使用含插件导航的分类目录，
指定分类查看插件导航，指定插件后展开帮助卡片。表格按“指令与参数 / 用途与范围 / 使用权限”排列，别名、自动触发与注意事项附在卡片内。

`src/bot_core/help_image.py` 使用现有 Pillow 本地绘制 PNG，中文与长英文参数按实际像素宽度换行，
长卡片分页后重复卡片名称；表格续页重复表头，超长单元格也会分割，不裁切参数。
每页同时保留对应原文与续页回退内容。`ai_chat/handlers.py` 在后台线程中
绘制，最多同时处理两份菜单；不会启动额外浏览器或在线调用渲染服务，也不会缓存跨用户
共用的权限菜单。Windows 优先使用已安装的阿里巴巴普惠体 3.0（常规正文、粗体标题），
其次尝试 Noto Sans SC，再回退微软雅黑；标题与小字也使用不同字号。
其它机器可通过进程环境变量 `HELP_MENU_FONT` 指定中文字体文件，
`HELP_MENU_FONT_BOLD` 可单独指定同家族的标题粗体；可变字体会按用途设置常规/粗体字重，
找不到中文字体时回退文字。修改进程环境变量后请重启机器人。

可以参考这些 GitHub 项目进一步设计模板：

- [nonebot-plugin-picmenu-next](https://github.com/lgc-NB2Dev/nonebot-plugin-picmenu-next)：图片菜单、插件详情、功能详情、自定义模板与隐藏控制。
- [nonebot-plugin-htmlrender](https://github.com/kexue-z/nonebot-plugin-htmlrender)：统一的文字、Markdown、HTML 和模板渲染 API，支持不同渲染后端。
- [nonebot-plugin-cardimg](https://github.com/youlanan/nonebot-plugin-cardimg)：包含 help、table 等预制图片模板，可参考帮助卡片的排版。

当前实现复用项目自己的命令清单和角色模型，上述仓库是设计参考，没有直接复制代码或
接入另一套帮助命令。

在项目目录运行 `python scripts/preview_help_menus.py` 可生成演示图片与缩略总览，
使用脚本内的演示模型和角色，不读取真实角色、白名单或模型密钥，也不会发送 QQ 消息。

## 6. 清单检查与文档同步

公开说明集中在 `src/command_catalog.py`，同时供菜单和离线文档使用。新增命令、别名或
角色路由时更新清单，再在项目目录运行：

```powershell
& .\.venv\Scripts\python.exe scripts/check_command_catalog.py
& .\.venv\Scripts\python.exe scripts/sync_command_docs.py
& .\.venv\Scripts\python.exe scripts/sync_command_docs.py --check
```

这些脚本不会启动机器人或向 QQ 发消息；生成标记内的文档不要手工修改。
命令检查还会核对启用插件的主名、别名、管理路由根名，以及 `command_names.json` 中的公开改名配置，
发现重名时退出失败。禁用目录不参与当前入口冲突检查，重新启用后应再次运行。
脚本不读取含密钥的 `models.json`；要核对模型入口，可显式提供公开命令名，例如
`python scripts/check_command_catalog.py --model-command deepseek --model-command gemini`。
离线测试覆盖菜单权限过滤、直接管理路由、普通/管理清除分流、图片分页及文字回退。
