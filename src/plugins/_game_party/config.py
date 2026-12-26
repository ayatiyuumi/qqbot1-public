"""game_party 的配置、文件路径与数据读写。

集中放：文件路径、可调常量、队伍数据的加载与保存。

本插件主线：组队创建/加入/退出命令 → 读写队伍记录 → 满员通知 → 后台清理过期队伍；目录前缀_表示当前不加载。
本模块负责状态结构和读写；用户命令在 handlers.py。
内存中的记录和磁盘JSON是两层状态，保存函数把变更原子写回，不能把运行数据当源码覆盖。
"""

import time
from copy import deepcopy
from pathlib import Path

from nonebot.log import logger

from src.bot_core.json_store import JsonCollection, atomic_write_json


# 文件路径 / 可调常量

# 队伍数据文件：{ "parties": { "group_群号": {...}, ... } }
# 结构见 _load_parties 函数的注释
DATA_FILE = Path(__file__).resolve().parent / "parties.json"

# 队伍默认有效期（秒）：从创建时起 2 小时，加入成员或满员都不会延长截止时间。
# 到期后由后台清理，/队伍 查看时也会检查并删除已过期的记录。
DEFAULT_EXPIRE_SECONDS = 2 * 3600

# 默认队伍人数上限（创建者可以通过 /开黑 游戏名 还差N人 指定）
DEFAULT_MAX_MEMBERS = 5

# 排查开关：True 时把队伍操作打到日志；排查完改回 False。
_DEBUG = False


# 队伍数据读写

# 内存中的队伍数据（模块加载时从文件读回）
_collection = JsonCollection("parties", dict)
_data: dict = {"parties": {}}


def _load_parties() -> None:
    global _data
    _data = _collection.load(DATA_FILE, _data, logger)


def _save_parties(parties: dict | None = None) -> None:
    """候选状态先原子落盘，再替换内存，失败不会让命令部分生效。"""
    global _data
    updated = _data if parties is None else {**_data, "parties": parties}
    _collection.require_writable(DATA_FILE)
    atomic_write_json(DATA_FILE, updated)
    _data = updated
    if _DEBUG:
        logger.info(f"[game_party] 已保存队伍数据，共 {len(_data['parties'])} 个群有活跃队伍")


def get_party(group_id: str) -> dict | None:
    """返回某个群的当前队伍（没有活跃队伍时返回 None）。"""
    party = _data["parties"].get(f"group_{group_id}")
    if party is None:
        return None
    # 后台每五分钟清理一次，命令不能在这段间隔里加入已过期队伍，
    # 也不能让过期记录阻止创建新队。返回副本，加入/退出先准备再保存。
    expires = party.get("expires_ts", 0)
    if expires and time.time() >= expires:
        return None
    return deepcopy(party)


def set_party(group_id: str, party: dict | None) -> None:
    """设置 / 删除某个群的队伍。party 为 None 表示删除。"""
    key = f"group_{group_id}"
    parties = dict(_data["parties"])
    if party is None:
        parties.pop(key, None)
    else:
        parties[key] = deepcopy(party)
    _save_parties(parties)


def cleanup_expired() -> int:
    """清理所有已过期的队伍，返回清理数量。"""
    now = time.time()
    removed = 0
    parties = dict(_data["parties"])
    for key, party in _data["parties"].items():
        expires = party.get("expires_ts", 0)
        if expires and now >= expires:
            del parties[key]
            removed += 1
    if removed:
        _save_parties(parties)
        if _DEBUG:
            logger.info(f"[game_party] 清理了 {removed} 个过期队伍")
    return removed


# 模块加载时自动读回数据
_load_parties()
