# 源码导航

## 启动与配置

- 入口为 [bot.py](../bot.py)，适配器和插件目录由 [pyproject.toml](../pyproject.toml) 声明。
- 请参照 [README](../README.md#2-创建本地配置) 创建本地配置。管理角色按用途分别授权，锋刃控制者和快捷复读名单也需单独指定。
- 模型密钥保存在本地 `src/plugins/ai_chat/models.json`。向量检索、语音和外部工具需按部署环境另行配置。

## 定位模块

- [项目架构](ARCHITECTURE.md) 介绍消息流、模块职责和启动顺序。
- [阅读指南](CODE_READING.md) 和 [源码索引](SOURCE_INDEX.md) 可用于定位具体文件。
- `src/command_catalog.py` 的 `PluginHelp.title` 统一菜单和文档显示名。权限、配置和开关使用原有英文 ID。
- [命令与权限](COMMANDS.md) 和 [命令参考](COMMAND_REFERENCE.md) 介绍触发方式与权限。
- [测试说明](../tests/README.md) 按功能列出离线测试入口。

这里不记录个人设备、运行账号、会话、服务日志及本地联调结果。
