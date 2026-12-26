"""启动机器人时，自动拉起本地 RSSHub 服务（推特监控的数据源）。

效果：以后只需要 `nb run`，就会同时启动「机器人 + RSSHub」。
如果 RSSHub 已经在运行（比如你手动双击 start.bat 开过），则跳过，不会重复启动。

本地插件只提供路径、命令、子进程环境和启动钩子，详细身份检查、
跨进程锁、就绪等待与日志轮换由 bot_core.external_service 负责。
ExternalService.start 创建后台观测任务，stop 只停观测，独立服务继续运行。
"""
import os
from pathlib import Path

from nonebot import get_driver
from nonebot.log import logger

from src.bot_core.browser_cookies import cookie_value
from src.proxy_access import first_available_proxy
from src.bot_core import health
from src.bot_core.external_service import ExternalService

# RSSHub 与 qqbot1 同级。当前文件位于
# qqbot1/src/plugins/rsshub_launcher/__init__.py，向上四层才是工作区根目录。
# （parents[3] 是 qqbot1 本身，会错误地拼成 qqbot1/rsshub-server。）
PROJECT_ROOT = Path(__file__).resolve().parents[4]
RSSHUB_DIR = PROJECT_ROOT / "rsshub-server"

# 启动命令：在 RSSHUB_DIR 目录下运行 node server.mjs。
# --use-env-proxy 让 Node.js 的 fetch 读取 HTTPS_PROXY，从而使 RSSHub 能访问 X。
_CMD = ["node", "--use-env-proxy", "server.mjs"]

# RSSHub 监听端口（和 server.mjs 里的 PORT 保持一致）
_PORT = 1200

# 启动日志：把 node 进程打印的内容追加到这个文件（方便排查）
_LOG_FILE = RSSHUB_DIR / "logs" / "launcher.log"


def _child_environment():
    """只在确实需要启动时读取代理和认证，真实值不会写入状态文件。"""
    child_env = os.environ.copy()
    saved_token = cookie_value("TWITTER_AUTH_TOKEN", "auth_token")
    if saved_token:
        child_env["TWITTER_AUTH_TOKEN"] = saved_token
    proxy = first_available_proxy()
    if proxy:
        child_env.update(HTTP_PROXY=proxy, HTTPS_PROXY=proxy, NO_PROXY="127.0.0.1,localhost")
        logger.info("[rsshub] 已选择出站代理。")
    else:
        logger.warning("[rsshub] 未发现可用出站代理，RSSHub 将直连 X。")
    return child_env


_service = ExternalService("rsshub_launcher", kind="rsshub", port=_PORT,
    command=_CMD, cwd=RSSHUB_DIR, log_path=_LOG_FILE, logger=logger,
    env_factory=_child_environment, ready_timeout=120)


async def _start_rsshub():
    """检查脚本存在后启动后台身份检查与必要的服务启动，不等待就绪。
    """
    if not (RSSHUB_DIR / "server.mjs").is_file():
        health.service_state("rsshub_launcher", "failed", error_type="MissingServerScript")
        logger.warning("[rsshub] 找不到 server.mjs，跳过启动。")
        return
    _service.start()


# 启动钩子只创建后台任务；关闭时只停止观测，不终止独立服务。
driver = get_driver()
driver.on_startup(_start_rsshub)
driver.on_shutdown(_service.stop)
