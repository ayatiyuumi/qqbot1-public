# 插件开发与目录约定

源码总览见 [架构导航](ARCHITECTURE.md)，具体函数见 [源码索引](SOURCE_INDEX.md)。
本页说明新增插件时如何选择模块职责，以及插件管理功能应该复用哪些公共接口。

## 1. 插件目录保持一层

NoneBot 从 `src/plugins` 扫描插件，目录开关通过加/去一个 `_` 前缀实现。
插件放在这一层，按功能分类阅读可以使用 [命令分类](COMMAND_REFERENCE.md) 和架构导航。
启用目录必须有 `__init__.py`；每个插件另提供 README，先介绍功能、命令、配置、依赖和数据文件。

```text
src/
├─ bot_core/                     插件公共能力
│  ├─ plugin_catalog.py          本地目录发现、名称与目录开关
│  ├─ json_store.py              JSON 读取与原子保存
│  └─ background.py              长期后台任务生命周期
├─ command_catalog.py            命令说明的公共清单
├─ admin_console.py              管理命令注册与角色权限
└─ plugins/
   └─ example_plugin/
      ├─ README.md               功能、命令、配置、数据与阅读入口
      ├─ __init__.py              加载入口
      ├─ handlers.py             消息/命令注册、参数和回复
      ├─ config.py               确有需要时放配置与状态读写
      └─ client.py               确有需要时放外部接口访问
```

上面的 `example_plugin` 是结构示意。模块按实际职责增设，简单插件可以保持单文件；
解析功能可以使用 `parser.py`，绘图功能可以使用 `card.py`，定时轮询可以使用 `monitor.py`。
沿用项目逐段解释的注释风格，让没有学过 Python 的读者也能顺着输入、处理、输出阅读。

## 2. 入口和业务的边界

拆分后的 `__init__.py` 保留模块说明、必要元信息和相对导入。导入 `handlers.py`
会注册命令及事件；入口按依赖顺序导入，避免同一响应器在多个模块重复注册。
`plugin_manager` 是当前的简单示例：入口只导入 `handlers`，命令模块调用公共目录表。

处理函数负责从 QQ 事件取参数、检查业务条件、调用功能并回复。网络、绘图、持久化等
逻辑放在承担相应职责的模块中，便于单独验证。相对导入用于同一插件内的协作。

跨插件复用优先放在 `src/bot_core/`，公共模块提供普通 Python 函数和数据结构，
不在导入时注册响应器、启动服务或读取其它插件的密钥。调用时确有需要才读取配置。
依赖另一个插件的运行时接口时，要说明它必须已加载；直接导入插件入口可能触发注册，
不能把这种调用当成没有副作用的公共工具。

## 3. 插件目录管理的公共接口

目录表位于 `src/bot_core/plugin_catalog.py`，只依赖 Python 标准库。

| 接口 | 用途 |
|---|---|
| `iter_plugin_dirs()` | 只列第一层有入口的本地插件，返回逻辑名称、真实路径及下次加载状态 |
| `canonical_plugin_name(name)` | 规范首尾空白、一个禁用前缀和历史名称；拒绝路径写法 |
| `resolve_plugin_name(name)` | 核对是否安装了真实插件，未知名称返回 `None` |
| `plugin_directory_enabled(name)` | 返回本地目录开关；无本地目录返回 `None` |
| `set_plugin_directory_enabled(name, enabled, protected=...)` | 原子处理进程内的检查与改名，返回是否改名 |

这些接口都可以显式传入 `plugins_dir`，检查脚本和测试因此可以使用隔离目录。
目录扫描只读目录身份，不读插件配置或运行数据；全局开关不表示当前进程已卸载或加载成功。
改目录后仍需手动重启机器人。

内置 `echo` 没有本地目录；群设置通过 `builtin_plugins=BUILTIN_PLUGINS` 明确允许它，
全局目录开关只能修改本地插件。旧名 `oopz_voice_push` 的映射在公共目录表
中维护，白名单和群设置复用映射，各自保持原有的数据迁移及写盘规则。

权限和保护范围由入口决定：QQ `/plugin` 仍只保护自身，监控台还保护
`message_dashboard`、`group_settings`、`whitelist`。本群开关的即时拦截由 `group_settings`
管理，不能用目录改名接口替代。帮助菜单的可见性也不能代替执行时的权限检查。

## 4. 修改后怎样核对

在 `src/command_catalog.py` 中，每个插件只填写一次显示名。例如 `PluginHelp("weather", "天气查询", ...)`。

- `name` 是稳定的英文 ID，用于目录、权限、开关和配置。更换显示名时保留 ID 和已注册命令。
- `title` 是用户看到的短名称。普通菜单、管理菜单和文档共用它，因此名称不应暗示用户有权使用受限命令。
- 同类功能统一用词，例如平台加“作品解析”“动态订阅”，或服务名加“启动器”。改名前将旧标题放进 `terms`，核对原有查询不会指向别的插件。
- `plugin_title(name)` 只取显示名，`plugin_label(name)` 同时列出显示名和英文 ID。后者适用于开关列表和文档标题。
- `CATEGORIES` 负责菜单分类。新插件加入一个分类，确认用显示名和 ID 查询时都只会选中它。

文档脚本会同步插件 README 的一级标题、主文档中的插件名链接和命令区。配置、限制和示例请写在生成区以外的正文。

添加或修改命令时，维护 `src/command_catalog.py`，再执行：

```powershell
.\.venv\Scripts\python.exe scripts/check_command_catalog.py
.\.venv\Scripts\python.exe scripts/sync_command_docs.py
.\.venv\Scripts\python.exe scripts/build_source_index.py
```

仅核对文档时，后两个脚本可以加 `--check`；检查过程不会加载业务插件。
增加会改名、落盘或改变权限边界的公共功能时，用临时目录验证，保留原有命令与保护规则。
本次目录表和 QQ/Web 开关的具体回归见 `tests/test_plugin_catalog.py`。

直接导入业务插件会触发注册。使用隔离源码副本和项目虚拟环境的解释器，由用例准备测试数据。
真实环境文件、模型配置、角色、订阅、历史和数据库留在原项目。

按改动范围分模块回归，保留 `-t .` 以免重复导入。开发和验证可直接实测 Grok API，隔离其他模型回退。
真实 QQ 发送与外部服务登录须另有授权。模块选择、超时和示例见[测试说明](../tests/README.md)。
