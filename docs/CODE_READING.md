# 从零开始读这台机器人的代码

第一次读 Python，可以先跟着第 1 节走完一条消息，再看第 4 节的天气命令。
遇到陌生写法查第 3 节，常见参数和发送方式见第 11 节。

逐文件职责、源码和测试模块数量见[完整源码索引](SOURCE_INDEX.md)。文件数和测试用例数分开统计。
本地插件目录及启用情况见[插件与命令](../README.md#三插件与命令)。社区包接入层包括 fortune、who_at_me、antirecall、fabing 等，antirecall 默认全关。查询类入口（天气、油价、金价、限行、假期、热搜、翻译、汇率等）走各自插件命令，`/help` 归在「群聊工具」和「互动与工具」。
插件功能和配置见对应目录的 README。
虚拟环境、NapCat 运行时、图片、聊天记录、Cookie 和密钥不是本地源码阅读范围。

当前项目要求 Python **3.11 及以上、低于 4.0**，以 `pyproject.toml` 为准；媒体处理已经
使用 `asyncio.timeout`。阅读源码无需先运行机器人；直接导入插件却可能读配置、注册响应器。

## 1. 一条消息到底怎么变成回复

```text
你在 QQ 发消息
  ↓
NapCat 把 QQ 消息转换成机器人能接收的 OneBot 事件
  ↓
NoneBot 把事件交给符合规则的响应器
  ↓
运行前检查：用户是否允许使用、本群是否开启、是否重复分享
  ↓
插件处理函数：读参数、查数据、绘图或调用模型
  ↓
机器人通过 OneBot 接口把文字、图片或文件发回 QQ
  ↓
运行后记录：耗时、成功/失败，并结束本次任务计数
```

“响应器”就是框架为某种消息准备的处理入口。“规则”决定是否匹配，例如消息是否包含
B站链接。“处理函数”才执行具体工作。文件被导入时会注册入口，收到消息后才执行工作。

上图是普通消息处理的主线，不表示每个入口都有相同检查。戳一戳属于 notice 通知，
后台监控和提醒由定时任务触发，浏览器发送由 HTTP 请求触发，要顺着各自入口阅读。
共同的权限检查与耗时任务观测在 `src/runtime_control.py`，由 `whitelist` 安装；具体工作类别和
阶段计数在 `src/bot_core/workload.py`。群开关与安静模式还要看入口自己的检查范围。

启用监控台后，它在消息预处理阶段保存副本，所以被白名单拦下的命令也可能出现在消息列表里。
这表示机器人收到了消息，不表示对应功能执行成功。

## 2. 先打开哪些文件

| 想了解或修改什么 | 先看哪里 | 接着看哪里 |
|---|---|---|
| 某个插件的功能、命令和配置 | 插件目录里的 `README.md` | 同目录的 `__init__.py` 导入列表 |
| 命令收到以后做什么 | `handlers.py`；没有这个文件时看 `__init__.py` | 处理函数调用的模块 |
| 链接里怎么识别作品编号 | `parser.py` 或 `handlers.py` 的识别函数 | `fetch` / `_fetch` 请求函数 |
| 快手、AcFun、YouTube 为什么共用处理代码 | 对应插件的 `handlers.py` | `src/bot_core/platform_handlers.py`、`platform_media.py` |
| 视频怎样截取成 GIF | `video_gif/README.md`、`handlers.py` | `src/bot_core/video_gif.py`、`hls_clip.py`、`media_process.py` |
| 网络请求为什么失败 | `api.py`、`client.py` 或 `parser.py` | 代理选择、超时和回退分支 |
| 图片、词卡或词云怎么画 | `card.py`、`animation.py`、`analysis.py` | 字体、布局、尺寸与缓存 |
| 附图怎样反查作品来源 | `pixiv_parser` 的 README 与命令处理模块 | `image_search.py`；和文字检索分开读 |
| 图库怎样生成和搜索向量 | `image_store/indexing.py` 写入索引，`search.py` 排序 | `embeddings.py`、`src/bot_core/vector_store.py`、`vamana.py` |
| 配置在哪里读取、改后何时生效 | `config.py` 与插件 README | 请求时读取还是启动时读取 |
| AI 聊天记录怎样保存 | `ai_chat/handlers.py` 的 `_generate_reply` | `config.py` 的 `save_history` → `history_format.py` 整理内容 → `history_store.py` 写库 |
| 群里发的图片与引用如何选择 | `ai_chat/message_parser.py` → `message_forward.py`、`message_images.py` | `src/bot_core/qq_segments.py` 统一读取消息段 |
| 防撤回怎样找到原消息 | `antirecall/handlers.py` | `settings.py` 核对群开关，`segments.py` 处理可复发部分 |
| 猜群友的题目从哪里来 | `quote_quiz/handlers.py` 与 `history.py` | `questions.py` 选题，`game.py` 管理一局游戏 |
| 提醒怎样保存、触发和取消 | `reminders/time_parser.py`、`handlers.py` | `config.py` 的 `_save`、`is_current_reminder`、`mark_fired` |
| 聊天里谁能用命令 | `src/command_access.py` | `whitelist` 与 `runtime_control.py` |
| 管理员权限怎么判断 | `src/admin_console.py` | 对应插件注册的管理员路由 |
| 全局插件开关怎样改目录名 | `plugin_manager/handlers.py` | `src/bot_core/plugin_catalog.py`；QQ 与监控台共用 |
| 本群禁用和安静模式怎样判断 | `group_settings/handlers.py`、`config.py` | `src/bot_core/group_policy.py` 共用规则，后台入口见 `src/group_settings_access.py` |
| 连续请求与任务观测 | `src/runtime_control.py` | `src/bot_core/workload.py` |
| 为什么同一分享不再重复回复 | `src/bot_core/parsed_share.py` | 插件的去重装饰器与发送位置 |
| 后台更新怎样逐群发送 | 监控插件的 `handlers.py` / `monitor.py` | `subscription_queue.py` 与 `subscription_digest.py` |
| 浏览器监控台如何工作（当前禁用） | `_message_dashboard/README.md` | `recorder.py`、`web.py`、`store.py`、`static/` |
| 网页发送为什么不能直接重试 | `_message_dashboard/sending.py` 的 `GroupSender.send` | `store.py` 的占位与回执，前端 `features.js` 的回执查询 |
| 命令说明和帮助菜单 | `src/command_catalog.py` | `scripts/sync_command_docs.py` |
| 帮助图片字体、分类卡片、表格与分页 | `src/bot_core/help_menu.py` | `src/bot_core/help_image.py`、`scripts/preview_help_menus.py` |
| 某项行为如何被测试保证 | `tests/README.md` | 对应 `test_*.py` / `test_*.cjs` |

文件名只是常见约定，不是 Python 自动规则。比如 `handlers.py` 不会因为这个名字就被执行，
仍要由插件入口导入并向 NoneBot 注册响应器。完整索引列出了本项目每个文件的真实职责。

同名文件要连目录一起看：插件的 `video_gif/handlers.py` 是 QQ 入口，共享层的
`bot_core/video_gif.py` 是下载与转换工具。`config.py` 也可能保存运行状态，并非只有常量。

## 3. Python 里常见符号是什么意思

| 写法 | 通俗解释 | 在本项目里怎么理解 |
|---|---|---|
| `import` / `from ... import ...` | 使用另一个模块提供的内容 | 顺着导入列表找到辅助函数；有些插件导入时还会注册入口 |
| `from .client import ...` | 从当前插件包里导入模块内容 | `.` 是相对导入；`src.bot_core...` 则指项目共享模块 |
| `def` | 定义一个函数 | 此处只准备工作步骤，调用这个函数时才执行 |
| `async def` / `await` | 定义可等待异步工作的函数 / 等待异步结果 | 真正等待时让事件循环处理其它工作；不会自动把普通读文件或绘图放到线程里 |
| `class` | 把一类数据和相关操作放在一起 | 例如消息数据库、资源管理器、一次分析结果 |
| `self` | 当前这个对象自己 | `self.images` 是该对象保存的图片索引，不是全局变量 |
| `@...` | 给函数增加一层处理，或把它注册给框架 | `@xxx.handle()` 注册处理函数；去重装饰器包住整个业务流程 |
| `if` / `elif` / `else` | 根据条件选择一条分支 | 例如有缓存直接返回，无缓存才请求网络 |
| `for` | 逐个处理一组内容 | 例如逐条评论、逐个群或逐张图片 |
| `return` | 把结果交回调用者，并结束这个函数 | 返回图片字节不等于已经发送 QQ 消息 |
| `try` / `except` | 执行工作，发生指定异常时处理 | 网络失败可能变成可读提示，也可能向外继续抛出 |
| `finally` | 退出时仍要执行的清理 | 取消、失败和正常结束都要关闭连接、释放名额 |
| `with` / `async with` | 进入一段需要配对清理的工作范围 | 打开文件/连接、取得资源名额，离开时回收 |
| `yield` | 暂时交出结果，稍后继续执行剩余部分 | 本项目的生成器依赖用它把占位交给框架管理，结束后继续清理 |
| `None` | 没有值 | 不能随意等同于失败；有时代表没有样本或没有命中缓存 |
| `==` / `is` | 内容是否相等 / 是否就是同一个对象 | 提醒编号可能重复使用；确认原提醒要核对对象身份，不能只比编号 |
| `str` / `bytes` | 字符串 / 原始字节 | 群里文字通常是 `str`，下载或绘图结果通常是 `bytes` |
| `list` / `dict` / `set` | 有顺序的列表 / 按名称查值的字典 / 不重复的集合 | 评论列表、配置字段、已处理的链接编号 |
| `dict[str, ...]`、`-> ...` | 类型说明 | 提醒读者输入输出的形状，不是发送动作，也不是完整运行验证 |
| `_name` | 按约定给内部辅助内容加下划线 | Python 仍可访问它；只表示通常不应当把它当作插件公共入口 |
| `f"...{value}..."` | 在文字中填入变量 | 生成标题、链接和用户提示时常见 |
| `a if condition else b` | 在两个值中选一个 | 是简短条件表达式；复杂分支不要继续堆在同一行 |
| `value or fallback` | 当左侧是假值时取后备值 | 空字符串、空列表、零和 `None` 都可能触发后备值 |
| `getattr(obj, name, default)` / `data.get(key)` | 有字段就读取，没有则取默认值 | 常用于兼容 QQ 事件或接口缺少可选字段的情况 |
| `asyncio.timeout(...)` | 给一段异步工作设置等待期限 | 超时要看包住的范围；图库 QQ 接口的 15 秒不是整次取图的总时限 |
| `asyncio.shield(task)` | 调用者取消时，不把这次取消直接传给子任务 | 调用者仍会收到取消；监控台要继续等待占位任务并完成收尾 |

遇到看不懂的表达式，先把它拆成“输入是什么、判断什么、输出到哪里”三句。
再看周围的分段注释，不必把语法名称全部背下来。
例如 MOJi 词卡在处理函数中直接绘图，帮助图片则用 `asyncio.to_thread` 在线程中绘制；
两处都由异步处理函数调用，不能只看 `async def` 就判断绘图是否会阻塞。
`_name` 的内部命名约定，与 `_game_party` 目录表示禁用的项目规则也是两件事。

## 4. 先读一个简单例子，再读复杂插件

初学时可用前四步建立基本概念，读懂异步和状态后再看后两步。已知目标时直接查表，功能或配置不清楚时参照对应插件的 README。

| 顺序 | 阅读入口（相对 `src/plugins/`） | 这一步要看懂什么 |
|---|---|---|
| 1 | [web_demo/README.md](../src/plugins/web_demo/README.md) → `__init__.py` | 命令参数怎样取出，怎样请求接口，再回文字或图片 |
| 2 | [repeat_machine/README.md](../src/plugins/repeat_machine/README.md) → `__init__.py` | 普通群消息怎样匹配；状态怎样累计，为什么每轮只复读一次 |
| 3 | [poke_back/README.md](../src/plugins/poke_back/README.md) → `__init__.py` | notice 和普通消息字段不同，回戳调用的是另一种 QQ 接口 |
| 4 | [moji_dict/README.md](../src/plugins/moji_dict/README.md) → `__init__.py` → `client.py` → `card.py` | `handle_moji` 组织查询；`lookup` / `fetch_examples` 取数据；`render_word_card` 画词卡；`words.py` 是随机词表 |
| 5 | [reminders/README.md](../src/plugins/reminders/README.md) → `time_parser.py` → `handlers.py` → `config.py` | 命令参数怎样变成提醒，定时任务怎样发送，写盘失败与取消怎样处理 |
| 6 | [comment_analysis/README.md](../src/plugins/comment_analysis/README.md) → `__init__.py` → `handlers.py` → `client.py` / `sampling.py` / `analysis.py` | 上游包接入与本地入口怎样衔接；抓取、采样、词云、模型怎样分阶段执行 |

`moji_dict` 当前把命令处理保留在 `__init__.py`，并没有 `handlers.py`。
`comment_analysis` 则先加载社区包、停用上游自动视频响应器，再注册本地主动查询流程；
它不是一个只转发给社区包的空壳，也比 MOJi 例子复杂。

一个示意处理函数可以这样读：

```python
from nonebot.adapters.onebot.v11 import Message
from nonebot.matcher import Matcher
from nonebot.params import CommandArg


async def handle_query(matcher: Matcher, args: Message = CommandArg()):
    # 第一步：取出命令后面的内容；args 已经去掉命令名。
    query = args.extract_plain_text().strip()

    # 第二步：等待数据请求完成；结果仍只是 Python 数据。
    result = await fetch_data(query)

    # 第三步：把数据整理成用户能看懂的文字，再发到 QQ。
    reply = format_result(result)
    await matcher.finish(reply)
```

这段只是阅读示意，`fetch_data` 和 `format_result` 不是本项目的统一接口。
处理函数声明了哪些参数，NoneBot 就按类型和标记把相应的值传进来。这个过程叫依赖注入。
例如发送 `/查询 天气`，`event.get_plaintext()` 可以读取整条消息，`CommandArg()` 只取命令后面的“天气”。

`matcher.finish()` 通过异常通知框架结束。把它放进宽泛的 `except Exception` 里，可能会把正常结束当成报错。
简单插件通常先算出结果，再统一发送。

### 用天气查询读懂共用函数

看 [天气命令](../src/plugins/weather/handlers.py) 和 [查询会话](../src/bot_core/query_session.py) 时，可以把群聊里发的一条 `/天气 上海` 代入下面几行。

```python
key = _session_key(event)
raw = args.extract_plain_text().strip()
city = client.clip_city(raw or config.get_last_city(key))
```

1. `_session_key` 是导入 `session_key` 时取的别名。`=` 把当前会话的标识存进 `key`，群聊和私聊分开记。
2. `strip()` 去掉两端空白，`raw` 就是“上海”。只发 `/天气` 时，`raw` 是空字符串。
3. `or` 先看左边的 `raw`，为空时才到右边查这个会话上次成功查询的城市。`clip_city` 整理城市名。没有城市时，机器人会发用法提示。

```python
query = await CardQuery.start(matcher, key, _last_used, config.COOLDOWN_SECONDS, "天气")
text = await client.fetch_weather(city)
await query.finish(text, "【天气", remember=lambda: config.set_last_city(key, city))
```

`await` 等这一项工作结束，等待期间机器人还可以处理其他消息。
`start` 先检查这次查询和上次是否隔得太近。通过后，`fetch_weather` 才去查天气。
最后的 `lambda` 把保存城市的动作交给 `finish`。如果本次查询失败，它不会记下失败的城市。
天气和油价复用了这段流程，各自维护自己的记录。

## 5. 缓存、共享工作、任务观测分别是什么

缓存是把完成的结果短暂保存下来。下一次查同一内容时，结果仍有效就直接返回。
TTL 是有效期。`TTLCache` 记住最早到期的时间，没到时就省去逐条检查。刚读过的项目会排到队尾，但到期时间不变。容量限制决定最多保留多少条，有的图片缓存还限制总字节数。
缓存命中不代表网络接口刚刚连通，只代表已有结果可复用。

共享工作处理的是“几个人同时查同一内容”。第一个请求负责计算，后来的人等待同一结果。
它与“几分钟后再查询时使用缓存”是两回事。一个人取消不该影响其它等待者；全部人都取消
时才清理任务。线程中的绘图不能强制杀掉，因此清理要等实际线程结束。

任务观测记录“现在有多少条查询”和“哪些阶段正在计算”，不限制执行数量或分钟次数。
阶段可以先结束，但整个查询还在等待或发送回复；这就是监控台把查询数与阶段数分开的原因。
旧的统一并发和频率拒绝已取消，连续不同分享可以同时解析。

向量索引又是另一件事：`image_store/embeddings.py` 把图片已有的描述、标签等文字，以及
搜索语句，变成数字特征；此处不上传图片。
`vector_store.py` 保存和检索这些特征，`vamana.py` 只负责内存中的近邻图计算。
当前有效图至少有 64 个节点、且未按记录所属人（owner）过滤时可用近似检索，
其余情况精确扫描；图过期或损坏可以回退。
它们不负责 QQ 回复，构造数据库对象和更新索引也会写文件，读源码时不要顺手执行构造函数。

评论分析的完整路径是：

```text
入口权限检查和查询记录
  → 识别视频、分P和登录态
  → 优先复用有效结果；缺少的阶段再请求 B站
  → 评论/弹幕分别保留成功数据
  → 两份词云各自记录结果
  → 合并重复模型输入、保留样本内频次，再做可选 AI 分析
  → 发送回复、结束查询记录
```

某个阶段失败不一定让所有结果作废。看到 `warnings`，先看它记的是哪个阶段；
看到 `skip`，先看它是不是“没有词语”“用户跳过”等正常结束。

## 6. 后台监控不是普通命令

Steam、B站、X 和 Oopz 有独立的轮询或事件监听流程。收到一条用户消息，不是每次轮询的起点。
启动回调准备后台任务，长期任务读取平台状态，投递流程再决定要向哪些群发送。
提醒也由后台任务寻找已到期记录，再调用 `_fire_reminder`，不需要用户再发一条消息。

队列里“已抓到更新”“已经向某个群发成功”“已经把成功确认写到磁盘”是三个不同步骤。
逐群确认避免一个群失败时让其它群重复收到；摘要把一段时间的多条更新合成一份。
关闭群推送、退订、重启和接口失败的处理，在队列和对应监控模块的分段说明里分别解释。

后台群推送在 `src/group_settings_access.py` 使用明确的 UTC+8 判断夜间，不依赖服务器
本地时区；同一群的一次合并检查只读一份设置。提醒单独检查本群是否禁用，**不按安静模式
拦截**，不能把所有后台流程的规则写成一样。

长期任务的生命周期读 `src/bot_core/background.py`：`start` 防止重复启动，`stop` 发出
取消后仍等待旧任务的 `finally` 清理结束，之后才允许再次启动。开始停止与已经停止是两步。

NapCat、RSSHub、GPT-SoVITS 是外部服务。启动器管理的是进程和就绪检查，不是业务解析。
“进程还在”不能说明“已经登录”“API 已就绪”或“机器人已经连上”，所以状态要分开看。

## 7. 浏览器代码怎么读

| 文件 | 看什么 |
|---|---|
| `_message_dashboard/static/index.html` | 页面分区与元素 `id`；脚本靠这些名称找到按钮和列表 |
| `app.css` | 颜色、间距、布局和手机端规则，不负责接口请求 |
| `app.js` | 页面状态、访问令牌、群筛选、消息轮询和历史翻页 |
| `features.js` | 发送回执、附件展开、插件开关；使用 `app.js` 提供的接口入口 |
| `health.js` | 健康接口读取、阶段状态、缓存计数、查询数和阶段数显示 |

`const` / `let` 定义变量，`function` 定义函数，`addEventListener` 把函数接到按钮或页面事件。
`async` / `await` 和 Python 一样用于等待工作。`fetch` 发送 HTTP 请求，`textContent`
把外部内容当普通文字放到页面；不能把群消息直接交给 `innerHTML`。

页面无需前端构建，由 NoneBot 的 FastAPI 提供静态文件。`index.html` 中三个 `defer`
脚本按顺序执行：`app.js` 先提供 `window.dashboard`，其余两个脚本再使用共享请求接口。
`features.js` 同时管理全局目录开关和本群即时开关，后端 `plugin_control.py` / `web.py`
再连接公共目录表与群设置。`health.js` 的缓存数量是最近业务操作留下的观测，不是持续扫描。

前端的 `generation` 是请求版本号：切换筛选条件后，旧请求晚返回也不能覆盖新列表。
`busy` 防止同一个功能重复发起请求；`finally` 恢复按钮状态。发送编号在结果未知时保留，
后续查询回执而不是自动重新发一条消息。

这条前端规则要结合 `web.py` → `sending.py` → `store.py` 阅读。发送前先在 SQLite 保存
唯一请求编号，同一编号重复请求会返回原回执。界面状态与后端回执不是同一个对象：

| 回执状态 | 怎么理解 |
|---|---|
| `pending` | 已占位，结果还没确定；不能当成已经发送 |
| `sent` | QQ 接口返回了消息 ID，后端记录了确认结果 |
| `failed` | 已记录明确失败；例如本请求在调用 QQ 前取消，未发送 |
| `unknown` | 发送结果未确认，或启动时发现上次遗留的占位；应查回执和目标群，不能自动重发，也不能据此反推 QQ 接口一定已调用 |

占位在线程中写数据库。网页请求被取消，线程仍可能继续写入；`sending.py` 会等待普通
占位取消的收尾，且只把本请求新建的编号记为未发送失败，不能改掉另一请求的发送结果。
全局停机若连收尾任务一起取消，仍可能留下 `pending`，下次初始化再转为 `unknown`。

## 8. 哪些文件可以改，哪些不要当源码改

| 文件类型 | 改动方式 |
|---|---|
| Python、JavaScript、CSS、HTML | 先看模块说明，改对应职责，再运行相关检查 |
| 插件 README 与本文 | 手写说明可修改；命令生成标记中的内容由清单生成 |
| `command_catalog.py` | 修改命令描述后同步文档，不直接修改生成结果 |
| 环境配置与模型配置 | 含真实凭据，只在本机配置；不要复制到注释、示例或报告 |
| 聊天历史、绑定、订阅、队列、SQLite数据库 | 运行数据；不为“整理代码”清空或批量重写 |
| `.venv`、`node_modules`、NapCat运行目录 | 依赖或外部运行时，不属于本地插件重构范围 |

配置何时生效，要看读取位置。请求时读取可以下次请求生效；启动时读取通常需要重启。
`nb run -r` 是重启整个进程，不是让所有 JSON 配置自动热更新。

## 9. 后续代码按这个标准写

1. 模块顶部说明“负责什么、从哪里读起、交给谁继续处理”。
2. 主要函数说明输入、输出和关键副作用；例如会发网络请求、写文件或注册响应器。
3. 复杂流程按阶段分段，每段说明目的和容易误判的条件，不重复翻译每行代码。
4. 变量优先使用完整含义；不要把多个判断、状态修改和清理动作挤在同一行。
5. 明确区分未取得数据、正常空结果、资源繁忙和业务失败。
6. 注释与实际实现一起维护；行为改了，旧注释也要更新。

## 10. 帮助菜单如何从权限变成图片

普通 `/cmd` 与 `/adm cmd` 走同一份命令清单，通过不同的筛选条件选择可见入口：

```text
用户身份、群聊/私聊、查询主题
  ↓
command_catalog：检查全局目录开关、普通白名单或管理角色
  ↓
HelpMenu：固定这一份菜单的分类、插件、参数、备注与导航
  ├─ text：完整文字，供显式文字模式与发送失败时回退
  └─ help_image：字体测量 → 换行 → 卡片/表格布局 → 分页 PNG
                                  ↓
                     ai_chat.handlers：逐页发送，失败页补文字
```

`HelpMenu` 不授予权限，`help_image.py` 也不读取角色文件。权限应在生成菜单数据前判断，
随后图片与文字使用同一份内容。管理员角色内置到业务路由，`/adm cmd` 只查询管理帮助。

目录开启表示下次启动可扫描，不表示当前进程已经加载成功。菜单按全局目录状态和用户权限
展示入口，不按每个群的即时开关隐藏；真正执行时仍要检查本群禁用与安静模式。
`/help`、`/cmd`、`/adm cmd` 是公开查询入口，查询管理菜单也不会授予管理权限。

| 控制方式 | 读哪里 | 对学习代码的影响 |
|---|---|---|
| QQ 普通命令白名单 | `src/command_access.py` | 对应名单缺失或为空时开放；不能用来代替管理角色 |
| QQ 管理角色 | `src/admin_console.py` | 角色名单为空时无人获权，执行管理操作时复核 |
| 网页访问令牌 | `_message_dashboard/config.py`、`web.py` | 独立于 QQ 名单，授权网页查询、发送和插件管理；默认无令牌只接受本机直连 |
| 全局目录开关 | `src/bot_core/plugin_catalog.py` | 加/去目录名的 `_` 前缀，重启生效；不会立即卸载旧插件 |
| 本群即时开关 | `group_settings/config.py`、`handlers.py` | 暂停后续符合范围的响应或推送，不卸载模块，也不自动撤回在途发送 |

绘图的宽、高、留白、字号都以像素为单位。中文字宽、英文字宽、emoji 字宽可能不同，
因此换行按实际字体测量，而不是规定“一行只能放多少字”。同一段内容的测量与绘制必须
采用相同字体。导航条按实际字形上下边界计算位置，字号不能直接当成文字的可见高度。

参数表格里，语法、用途、别名分别拥有自己的列宽；单元格可以多行，并决定整行高度。
超长行会拆成续页，同时保留标准原文和可读的续页回退片段。PNG 生成成功与 QQ 发送成功
是不同步骤，发送层只补失败页的文字，已发成功的页无需再发。

## 11. 注释中几种约定怎样理解

| 常见写法 | 在一次对话里做什么 |
|---|---|
| `event`、`args` | `event` 是收到的事件，`args` 通常是去掉命令后的内容 |
| `bot`、`matcher` | `bot` 调用 QQ 接口，`matcher` 管理这次命中的处理流程 |
| `state` | 多个处理步骤传递临时信息用的字典 |
| `Message`、`MessageSegment` | 一条消息可以由多段组成，例如一段文字、一张图片和一次 @ |
| `on_message`、`logger` | 前者注册消息响应器，后者记录运行信息 |
| `return`、`await matcher.send(...)` | 前者把结果交给调用方，后者尝试发到会话里，发送后还可以继续处理 |
| `await matcher.finish(...)`、`await matcher.reject(...)` | 前者结束本次处理，后者等待用户补充，随后重试当前步骤 |

同样是空结果，也要看函数的约定。例如 [截图字段解析](../src/plugins/image_store/ocr.py) 的 `vision_fields` 返回 `None` 时，仍可把普通文字当标题。返回空字典 `{}` 时，调用方会跳过无效字段。用 `is None` 能分清这两种情况。

读配置时，有的函数直接返回内存里的字典。改它会影响正在运行的程序，保存到磁盘还要调用专用的写入函数。`frozen=True` 只阻止重新给字段赋值，权限和值仍需单独检查。

取消等待后，后台线程可能还在运行。`run_blocking` 等实际工作结束再清理文件。多人共用一个请求时，还要看有多少人在等。`shield` 能挡住调用者传来的取消，调用者仍需收尾，事件循环关闭时子任务也可能被取消。

测试用 `patch` 临时替换依赖，退出时自动恢复。`AsyncMock` 记录异步调用，临时目录隔离真实数据。受控时钟能跳过等待，手动完成 Promise 能重现先发的请求后返回。实际服务是否可用，还要单独验证。

## 12. 最近改动怎样从源码看懂

下面的例子涉及并行工作、写盘、取消，以及配置和外部文字的读取边界。下表可以
作为读完简单插件后的练习；先找函数，再标出数据从哪里进入、在哪里校验、何时提交。

| 例子 | 阅读路径 | 当前要保留的行为 |
|---|---|---|
| 两个用户同时聊天 | `ai_chat/handlers.py:_generate_reply` → `config.py:save_history` | 同会话排队，不同会话可并行；另做规范化写盘快照，保留其他在途会话的对象引用 |
| 切换普通聊天模型 | `ai_chat/handlers.py:_admin_switch_chat_model` → `config.py:save_chat_model` → `model_routing.py:natural_chat_models` | 校验权限后保存模型命令名，之后普通聊天继续沿用原有会话记忆 |
| `/grok` 每次独立提问 | `ai_chat/handlers.py` 动态注册 → `message_parser.py:collect_model_command_input` → `llm.py:call_model` | `CommandArg()` 提供本条参数，直接请求选定的模型，不走普通聊天的上下文拼接 |
| `/think` 显示角色台词 | `ai_chat/llm.py:split_think_marker` → `handlers.py:_generate_reply` → `handle_think` | 从最终正文取出角色台词，按会话暂存。查看时直接发台词，接口内部推理不会进入此路径 |
| 添加、取消或推进周期提醒 | `reminders/config.py:_save`、`remove_fired_older_than` | 准备候选状态，写盘成功才替换内存；周期推进即使没删除记录也要保存 |
| 提醒取消后复用编号 | `reminders/handlers.py:_fire_reminder` → `config.py:is_current_reminder` / `mark_fired` | 发送前确认还是原对象，完成时带原对象条件；旧发送不能把同号新提醒标成完成 |
| `/f` 模糊找图 | `image_store/handlers.py:_list_by_keyword` → `storage.py:_search_fuzzy` | 先查同一会话里的文字，必要时才拆词比较。`run_blocking` 把比较交给工作线程，等待时还能处理其他消息。`lru_cache` 在本次搜索内记住比过的词对 |
| B 站或 X 订阅收到图片链接 | `bot_core/qq_image.py:download_push_image` → `_read_image` | 看返回的内容类型，再分块读取。登录页即使返回 200 也不能作为图片发送。B 站可尝试直连，X 使用指定线路 |
| QQ 图片段已有图片资料 | `image_store/storage.py:_get_image_bytes` → `src/bot_core/qq_image.py:image_bytes` | 先尝试消息里的 `file` / `url`，重复引用只试一次，失败后再回退到 `get_image`；QQ 接口等待最多 15 秒。消息原文中的本地路径不直接读取 |
| 网页发送在占位时取消 | `_message_dashboard/sending.py:GroupSender.send` → `_finish_cancelled_reservation` | 等待数据库占位完成，只更新本请求新建的回执；发送接口已开始而结果不明时记 `unknown` |
| 后台任务在退出时做清理 | `src/bot_core/background.py:BackgroundTask.stop` | 保留旧任务引用直到真正结束，并发停止只发送一次取消，避免第二份后台任务提前启动 |
| 连续发帖或同时使用多个功能 | `src/runtime_control.py` → `src/bot_core/workload.py:Gate.acquire` | 只记录运行数量，不再拒绝同一用户/同一群的并发或分钟频率；单帖去重、权限和文件收尾各自保留 |
| 图片搜索配置写好了仍提示未配置 | `pixiv_parser/image_search.py:require_api_key` | 系统环境有非空密钥时优先使用，否则读取 NoneBot 的配置对象；启动时加载的 dotenv 不会自动变成系统环境变量 |
| 群消息的 @ 怎样确定具体账号 | `bot_core/qq_mentions.py`、`ai_chat/message_parser.py:collect_chat_text`、`group_context.py` | @ 是独立消息段，不能只取纯文字；原始消息与命令参数保留 QQ 号，按需补名片，旁听和引用/转发也保留发送者账号 |
| 推文含半个 Unicode 字符 | `twitter_monitor/feed.py:_normalize_unicode` → `parse_feed` | 外部文字进入队列前处理：完整代理对恢复原字符，无法配对的字符换成 `�`；正常中文和 emoji 保留 |

“另做快照”不等于把活跃对象整体换掉。AI 处理函数等待模型期间，仍持有自己的会话字典；
如果 A 保存时把 B 的字典换成新对象，B 回来后可能写进已经不再属于历史表的旧字典。
当前 `save_history` 把清理后的数据交给写盘函数，避免这种引用断开。

“原子写盘”表示完整新文件替换旧文件，避免读到半截 JSON；它不会自动把所有内存修改也
变成事务。提醒是在保存成功后替换内存，AI 则先提交成对问答再保存快照，两者要分别读。
不要因为共用 `atomic_write_json` 就推断每个插件的失败处理完全相同。

例如旧提醒 `#1` 被取消后，新提醒也可能叫 `#1`。编号相等不能证明它还是旧提醒，
所以处理器核对 `is` 身份，并把原对象传给完成标记。若旧发送已经交给 QQ，取消不能
保证旧消息不会送达；此处保证的是旧发送不会误标新提醒完成。

## 13. 项目再更新时，怎样同步学习资料

2026-10-08 的逐插件检查可以按两个具体例子继续阅读：

1. **磁盘满时存图**：读 `image_store/handlers.py:handle_save`，图片先写入独立文件，
   OCR后构造候选记录；`storage.py:_save_index` 先写JSON，成功才替换共享索引。失败时
   `finally` 删除本次未保存的新图，旧记录不变。知识、组队、群设置也使用先保存候选的顺序。
2. **正在停机时再次启动**：读 `bot_core/external_service.py:ExternalService.start`，运行中
   直接拒绝启动，停止标记保留；读 `oopz_monitor/client.py:_stop_oopz`，清理结束前保留旧任务，
   第二个停止调用者只等待，不再次取消清理。

其余卡片、时间、缓存和临时文件输入→校验→输出流程见
48个插件逐项审查记录（本地报告，未随源码发布）。

新增、拆分或移动模块后，按下面顺序维护，不要只修改文首的文件数量：

1. 更新插件 README 和模块顶部说明，写清真实入口与导入关系。
2. 更新本文的阅读路线、行为说明，以及 [架构导航](ARCHITECTURE.md) 中的模块职责。
3. 在 `qqbot1/` 运行 `scripts/build_source_index.py` 重新生成逐文件索引；它只解析本地源码，
   不加载业务插件。然后核对本文和 [测试阅读说明](../tests/README.md) 的统计及新增测试入口。
4. 如果命令发生变化，再运行命令清单检查与文档同步脚本；命令生成标记中的内容交给脚本维护。
5. 功能改动按相关测试验证，完整回归使用隔离副本；文档路径核对不能证明平台接口或 QQ 发送成功。

在 `qqbot1/` 中更新和只读核对索引：

```powershell
# 更新生成的源码索引。
.\.venv\Scripts\python.exe -X utf8 scripts/build_source_index.py

# 只核对是否同步，不改文件。
.\.venv\Scripts\python.exe -X utf8 scripts/build_source_index.py --check
```

学习资料本身通过文件、函数入口和链接核对；业务代码的回归范围需要按对应报告阅读，
不能仅凭文档中的模块数量判断。需要查实际跑了什么，按对应日期读报告：

| 历史核对 | 报告记录的范围 |
|---|---|
| 2026-10-07 图片搜索配置与推特编码修复（本地报告，未随源码发布） | 用旧源码复现 dotenv 密钥读取失败和推特队列 UTF-8 写盘错误；修复后隔离副本中 537 项 Python 用例通过 |
| 2026-10-07 项目优化（本地报告，未随源码发布） | 隔离副本中 527 项 Python 用例通过，285 个 Python 文件语法检查通过；记录了并发、持久化和取消修复 |
| 2026-10-06 插件结构整理（本地报告，未随源码发布） | 492 项 Python 用例和两组前端回归通过，包含目录表与 QQ/Web 开关检查 |
| 2026-10-05 注释核对（本地报告，未随源码发布） | 271 个 Python 文件的语法树与执行 token 核对，433 项 Python 用例和两组前端回归通过；只说明当时的补注范围 |

以上数字属于各轮报告，不是模块数量，也不能当作下一次代码改动后的保证。
历史问题和修复记录另见 [代码审阅记录](CODE_REVIEW_NOTES.md)。
