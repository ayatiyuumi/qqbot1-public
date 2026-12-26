"""oopz_monitor 的配置加载。

集中放：config.json 的路径与兜底配置、读取 .env.prod 里的 Oopz 登录凭据。

登录项取系统环境或 NoneBot 已加载配置；本地 config.json 只负责
推送群、域和消息模板。它不建立网络连接，连接与重试在 client.py。
"""

# json / Path：读同目录下的 config.json。
import json
from pathlib import Path

from src.bot_core.runtime_settings import read_setting as _cfg


# 配置路径 + 兜底配置

# 配置文件就放在本插件文件夹里（和 __init__.py 同一个目录）。
_CONFIG_PATH = Path(__file__).parent / "config.json"

# config.json 缺失字段时的兜底值。用户没写就走这些默认。
_DEFAULT_CONFIG: dict = {
    # 要推送到的 QQ 群号列表（可以多个群）。
    "groups": [],
    # 要订阅的 Oopz 域 ID 列表；留空 = 自动订阅所有已加入的域。
    "areas": [],
    # 进入 / 离开时的消息模板。占位符：
    #   {name} 进入人的昵称   {room} 房间名   {area} 域名   {count} 当前人数
    "enter_text": " {name} 进入了「{room}」",
    "leave_text": " {name} 离开了「{room}」",
    # True 时在消息末尾追加「（当前 N 人）」。
    "show_active_count": True,
}


# 启动兜底：连不上 Oopz 时的重试

# 登录失败 / 主循环异常退出后，延迟多少秒再重试一次。
START_RETRY_DELAY = 5

# 登录、以及「主循环异常退出后自愈重启」，各自最多试几次（1 次原始尝试 + 重试）。
START_RETRY_MAX = 3
# 单次密码登录的网络等待上限；传给 SDK，也为外层协程设置上限。
LOGIN_TIMEOUT = 30


def _load_config() -> dict:
    """读取本插件的 config.json，缺失字段用 _DEFAULT_CONFIG 兜底。"""
    cfg = dict(_DEFAULT_CONFIG)
    try:
        data = json.loads(_CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        # 文件不存在 / 格式坏了，直接用兜底配置，不让插件崩掉。
        return cfg
    if isinstance(data, dict):
        cfg.update({k: v for k, v in data.items() if k in cfg})
    return cfg
