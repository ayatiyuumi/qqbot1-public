"""启动机器人时，自动拉起 GPT-SoVITS API（千花语音）。

效果：以后只需要 `nb run`，就会同时启动「机器人 + GPT-SoVITS API」。
如果 API 已经在运行（比如你手动用 start_api.bat 开过），则跳过，不会重复启动。

本模块读取服务路径并检查安装文件，实际身份确认、进程锁、日志与
后台等待由 bot_core.external_service 负责。没有配置则正常跳过；关闭
机器人只停止状态观测，不结束独立语音服务，也不切换模型或生成语音。
"""
import os
from pathlib import Path

from nonebot import get_driver
from nonebot.log import logger
from src.bot_core import health
from src.bot_core.external_service import ExternalService

# GPT-SoVITS 是单独安装的软件，不随机器人迁移。
# 在 .env.prod 中写 GPT_SOVITS_DIR=D:/你的/GPT-SoVITS/目录 后才会自动启动它。
def _setting(name):
    """兼容系统环境和 NoneBot 已加载的 .env 配置，不直接打开敏感文件。"""
    value = os.getenv(name)
    if value is None:
        value = getattr(get_driver().config, name.lower(), "")
    return str(value or "").strip()


GPT_SOVITS_DIR_TEXT = _setting("GPT_SOVITS_DIR")
GPT_SOVITS_DIR = Path(GPT_SOVITS_DIR_TEXT) if GPT_SOVITS_DIR_TEXT else None

# 不同电脑的 GPT-SoVITS Python 环境可能完全不同：官方整合包使用
# runtime/python.exe，而源码安装通常使用 Conda 环境里的 python.exe。
# 未配置时保留旧整合包的默认位置；迁移到另一台电脑时，可只改 .env.prod，
# 不需要改插件代码。
GPT_SOVITS_PYTHON_TEXT = _setting("GPT_SOVITS_PYTHON")
GPT_SOVITS_PYTHON = (
    Path(GPT_SOVITS_PYTHON_TEXT)
    if GPT_SOVITS_PYTHON_TEXT
    else (GPT_SOVITS_DIR / "runtime" / "python.exe" if GPT_SOVITS_DIR else None)
)

# 启动 API 的命令
_API_CMD = [
    str(GPT_SOVITS_PYTHON) if GPT_SOVITS_PYTHON else "",
    "api_v2.py",
    "-a", "127.0.0.1",
    "-p", "9880",
    "-c", "GPT_SoVITS/configs/tts_infer.yaml",
]

_API_PORT = 9880
_LOG_FILE = GPT_SOVITS_DIR / "logs" / "api.log" if GPT_SOVITS_DIR else None


_service = None


async def _start_gptsovits_api():
    """检查配置与安装文件，构造或复用 ExternalService，再启动后台观测。
    """
    global _service
    if not GPT_SOVITS_DIR:
        health.service_state("gptsovits_launcher", "skipped")
        logger.info("[gptsovits] 未配置 GPT_SOVITS_DIR，跳过自动启动。")
        return
    if not GPT_SOVITS_DIR.is_dir() or not GPT_SOVITS_PYTHON.is_file() or not (GPT_SOVITS_DIR / "api_v2.py").is_file():
        health.service_state("gptsovits_launcher", "failed", error_type="MissingServiceFiles")
        logger.warning("[gptsovits] 目录、Python 或 api_v2.py 不存在，请检查配置。")
        return
    if _service is None:
        _service = ExternalService("gptsovits_launcher", kind="gptsovits", port=_API_PORT,
            command=_API_CMD, cwd=GPT_SOVITS_DIR, log_path=_LOG_FILE,
            logger=logger, ready_timeout=300)
    _service.start()


async def _stop_observation():
    """停止本插件观测任务，独立语音服务不随机器人关闭。
    """
    if _service is not None:
        await _service.stop()


driver = get_driver()
driver.on_startup(_start_gptsovits_api)
driver.on_shutdown(_stop_observation)
