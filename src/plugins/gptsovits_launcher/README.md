# GPT-SoVITS 启动器（gptsovits_launcher）

启动机器人时，自动拉起 GPT-SoVITS API（千花语音，供 `ai_chat` 的 `/voice` 使用）。

<!-- command-catalog:start -->
## 命令与触发

本节由 `src/command_catalog.py` 生成。运行中 `/cmd gptsovits_launcher` 显示自己可用的普通入口；`/adm cmd gptsovits_launcher` 显示自己有角色权限的管理入口。菜单默认渲染为分页图片，末尾加 `文字` 可复制命令。`[参数]` 可省略，`a|b` 表示择一。

本插件没有 QQ 斜杠命令。

触发或后台行为：

- 随启动拉起或复用已配置的语音 API；未配置时跳过，无 QQ 命令。
<!-- command-catalog:end -->

## 效果

- 只需 `nb run`，就会同时启动「机器人 + GPT-SoVITS API」。
- API 身份检查通过时复用；端口被其他服务占用时显示冲突，不重复启动。

## 配置（`.env.prod`）

| 常量 | 含义 | 默认 |
|---|---|---|
| `GPT_SOVITS_DIR` | GPT-SoVITS 整合包目录 | 无；未设置则跳过自动启动 |
| `GPT_SOVITS_PYTHON` | GPT-SoVITS 专用 Python 的绝对路径 | 未设置时使用 `<GPT_SOVITS_DIR>/runtime/python.exe`（整合包兼容） |
| `GPT_SOVITS_REF_AUDIO_PATH` | ai_chat 使用的参考音频绝对路径 | 无 |

示例（Windows 路径请使用 `/`）：

```env
GPT_SOVITS_DIR=C:/example/GPT-SoVITS/GPT-SoVITS-v2pro-20250604
GPT_SOVITS_REF_AUDIO_PATH=C:/example/GPT-SoVITS/GPT-SoVITS-v2pro-20250604/ref/reference.wav
```

若使用官方源码 + Conda，而不是旧式整合包，还应补充：

```env
GPT_SOVITS_DIR=C:/example/GPT-SoVITS
GPT_SOVITS_PYTHON=C:/example/tts-env/python.exe
GPT_SOVITS_REF_AUDIO_PATH=C:/example/qqbot1/voice_ref/reference.wav
```

## 说明

- 在 `GPT_SOVITS_DIR` 中用选定的 Python 执行 `api_v2.py -a 127.0.0.1 -p 9880 -c GPT_SoVITS/configs/tts_infer.yaml`；未显式指定 Python 才使用 `runtime/python.exe`。
- CPU 加载模型约 1~3 分钟，日志见 `logs/api.log`。
- 没有安装 GPT-SoVITS 时不需要关闭插件：它会记录一条提示并安全跳过。
- 无命令，随 `driver.on_startup` 执行。
- 搭建指南见项目 `docs/GPT-SoVITS搭建指南.md`。
- 服务配置兼容系统环境变量和 NoneBot 已加载的配置，不自行打开 `.env.prod`。
- 启动钩子只创建后台任务，模型加载不阻塞 QQ 连接。最长等待 300 秒就绪，
  之后每 30 秒读取 `/openapi.json`，核对 `/tts`、两种权重设置的特征路由；
  不合成语音、不切换模型。官方 API 在初始化 TTS 管线后才开始监听，检查表示
  API 可用，不代表验证过每一种声音或参考音频。
- 独立日志转发器与跨进程锁负责启动，每份日志最多 2 MiB、三份备份；机器人
  关闭只停止观测。旧方式已经启动的服务继续运行，下次服务重启才启用轮换。
- Web 监控台展示模型 / 服务加载中、已就绪、启动失败、端口冲突和未配置跳过。
- 同一个机器人可迁移到 CPU 与 NVIDIA GPU 机器；不要复制 Python 环境或模型目录，
  请按搭建指南在目标机器重新创建对应环境后，只调整上述三个环境变量。

## 依赖

- 本地已装好可运行的 GPT-SoVITS（整合包或独立的源码/Conda 环境）。

## 源码阅读

第一次看代码可先读 [从零开始读代码](../../../docs/CODE_READING.md)，再看 [本插件的完整模块索引](../../../docs/SOURCE_INDEX.md#plugin-gptsovits-launcher)。入口、配置、网络请求和处理函数的职责分别列在索引中；功能与配置仍以本页说明为准。

## 2026-10-08 插件边界检查

与 RSSHub 共用的 ExternalService 修复了 stop 期间重复 start 清除停止标记的竞态；停止仍只结束观测，不关闭已启动的独立语音服务。
