# GPT-SoVITS 搭建指南（千花本音，三机可迁移）

> 目标：在这台 Windows 机器上装 GPT-SoVITS，克隆藤原千花的声音，暴露一个本地 API，
> 让机器人 `/voice` 命令用千花本音说话。
>
> 机器人可能在不同电脑运行，因此 GPT-SoVITS **不随机器人目录打包迁移**。每台机器独立安装一次 GPT-SoVITS，机器人通过 `.env.prod` 指向本机的服务目录、Python 和参考音频。

## 先选择本机安装档位（重要）

| 运行电脑 | 推荐档位 | 为什么 |
|---|---|---|
| 当前台式机：RTX 5060 Ti 16 GB | `CU128`（CUDA 12.8 GPU 版） | 16 GB 显存充足，推理应使用 GPU。NVIDIA 驱动只需支持 CUDA 12.8 或更新。 |
| 神舟战神 Z7T-TA5NS | 先用 `CPU`；若 `nvidia-smi` 可用，再按显卡与驱动选择 `CU126` 或 `CU128` | 不假定这台机器的显卡/驱动状态，CPU 是兼容回退。 |
| REDMI 14 2025 | `CPU` | 笔记本通常没有可供 PyTorch 使用的 NVIDIA CUDA 显卡；CPU 可用但会较慢。 |

**不需要、也不建议在一台机器同时装 CPU 和 GPU 两套 PyTorch。** 每台机器只安装与它硬件相符的一套：GPU 台式机装 CUDA 版，其他机器装 CPU 版。模型、源码和机器人配置格式相同，迁移时只重建本机 Python 环境和模型缓存即可。

检查 NVIDIA GPU 的命令：

```powershell
nvidia-smi
```

能看到 NVIDIA GPU 和 CUDA 驱动版本时，优先用 GPU 档位；否则用 CPU。

---

## 第 1 步：下载整合包

1. 打开官方仓库：https://github.com/RVC-Boss/GPT-SoVITS
2. 在 README 里找「**整合包**」的下载链接（Windows 版，一般放在百度网盘 / 夸克网盘）。
   - 整合包 = 别人打包好的「Python 环境 + 依赖 + 可能含模型」，省得自己装环境，最适合新手。
3. 下载后解压到 **不含中文、不含空格** 的路径，例如：`C:\example\GPT-SoVITS`。

> 不同版本的整合包目录结构可能不同；以下接入步骤要求安装目录存在 `api_v2.py`
> 和 `GPT_SoVITS/configs/tts_infer.yaml`，Python 路径按本机安装方式配置。

---

## 第 2 步：确认模型文件

- 整合包一般自带预训练模型；如果启动时报「找不到模型 / ckpt / pth」，就按 README 下载对应模型，放进 `GPT_SoVITS/pretrained_models/` 文件夹。
- 关键模型通常是：GPT 权重（`.ckpt`）+ SoVITS 权重（`.pth`）+ 中文/日文 bert 等。

---

## 第 3 步：放参考音频

- 把千花的**干净语音**（5~15 秒，wav 最好）放进一个固定位置，例如：
  ```
  C:\example\GPT-SoVITS\ref\qianhua.wav
  ```
- 记住这个路径——之后填到机器人 `.env.prod` 的 `GPT_SOVITS_REF_AUDIO_PATH`，由 `ai_chat/config.py` 读取。

---

## 第 4 步：按本机硬件设置推理设备

1. 用记事本 / VS Code 打开：`GPT_SoVITS\configs\tts_infer.yaml`
2. 找到 `device` 这一行：

   - CPU 机器改成：
   ```yaml
   device: cpu
   ```
   - NVIDIA GPU 机器保持或改成：
   ```yaml
   device: cuda
   ```

   GPU 机器还应保持 `is_half: true`（若配置文件含这一项），以使用显卡半精度推理。不要把关闭半精度当作降低显存占用的办法；设备/精度参数按已安装版本的要求设置。

---

## 第 5 步：启动 API

在 GPT-SoVITS 根目录打开终端（PowerShell），按实际安装方式运行其一：

**官方源码 + Miniforge/Conda（推荐的可迁移方式）：**

```powershell
C:\example\tts-env\python.exe api_v2.py -a 127.0.0.1 -p 9880 -c GPT_SoVITS/configs/tts_infer.yaml
```

**旧式 Windows 整合包：**

```powershell
runtime\python.exe api_v2.py -a 127.0.0.1 -p 9880 -c GPT_SoVITS/configs/tts_infer.yaml
```

- `-a 127.0.0.1`：只监听本机（机器人也在本机，够用）。
- `-p 9880`：端口，保持 9880 即可（和机器人默认配置一致）。
- 上述 Python 必须来自 GPT-SoVITS 自己的环境，不能使用机器人 `qqbot1/.venv` 的 Python。

> 看到日志不再报错、停在那里监听，就说明 API 起来了。别关这个窗口。

### 验证 API 是否正常

浏览器打开：`http://127.0.0.1:9880/docs`

能看到 FastAPI 的接口文档页面 = 成功。

---

## 第 6 步：接到机器人

在 `qqbot1/.env.prod` 配置本机目录和音频路径，不再修改 `ai_chat/__init__.py`：

```env
GPT_SOVITS_DIR=C:/example/GPT-SoVITS
GPT_SOVITS_PYTHON=C:/example/tts-env/python.exe
GPT_SOVITS_REF_AUDIO_PATH=C:/example/qqbot1/voice_ref/reference.wav
```

以上路径都是示例，请换成真实存在的本机路径。整合包未设置 `GPT_SOVITS_PYTHON` 时默认使用
`<GPT_SOVITS_DIR>/runtime/python.exe`。未配置 `GPT_SOVITS_DIR` 时，launcher 跳过自动启动；
如果已经手动运行 API，也可以复用该服务。

重启机器人后，`gptsovits_launcher` 会检查 9880 端口，再按配置启动独立 API，日志写到
`<GPT_SOVITS_DIR>/logs/api.log`。`start_all.bat` 只启动 NoneBot，语音服务由此插件负责。

语音请求参数在 `src/plugins/ai_chat/config.py`：

```python
TTS_MODE = "gptsovits"                    # 进程启动时的默认引擎
TTS_API_URL = "http://127.0.0.1:9880/tts" # 与独立 API 的端口一致
TTS_PROMPT_TEXT = ""                    # 参考音频文字，按服务要求填写
TTS_PROMPT_LANG = "ja"                  # 参考音频语言
TTS_TEXT_LANG = "zh"                    # 输出语音语言
```

`TTS_REF_AUDIO_PATH` 从上面的 `GPT_SOVITS_REF_AUDIO_PATH` 环境变量读取；不要把示例绝对路径
写死到源码。改 `.env.prod` 或 `.py` 后重启机器人；改服务设备/模型配置后也需重启独立 API。

聊天中先发 `/ttsmode gptsovits`，再发 `/voice 你好` 验证。临时回退通用音色可发
`/ttsmode edge`，无需重启；此切换只保存在当前进程，重启后恢复 `TTS_MODE`。

## 常见问题

- **合成很慢**：CPU 模式一句话可能几十秒；确认有 NVIDIA GPU 的机器应检查 `tts_infer.yaml` 为 `device: cuda`，并在 GPT-SoVITS 环境执行 `python -c "import torch; print(torch.cuda.is_available())"`，结果应为 `True`。
- **返回 400 报错**：看报错 JSON，多半是 `ref_audio_path` 路径不对（必须是 GPT-SoVITS 机器上真实存在的路径）。
- **机器人收不到语音条**：检查机器人与 NapCat 的语音发送日志，确认音频生成成功、文件可读取以及语音消息段受支持。
