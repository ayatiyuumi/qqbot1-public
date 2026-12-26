"""只读 OneBot 消息的结构。CQ 解析、媒体下载和转发层数由各入口自己决定。"""

from collections.abc import Mapping
from typing import Any


def field(value: Any, name: str, default: Any = None) -> Any:
    """同时读取适配器对象和 OneBot 接口返回的普通字典。"""
    if isinstance(value, Mapping):
        return value.get(name, default)
    return getattr(value, name, default)


def display_name(sender: Any, fallback: str = "") -> str:
    """群名片优先。没有显示名时按用途选择账号、群友或空字符串。"""
    for key in ("card", "nickname"):
        name = str(field(sender, key) or "").strip()
        if name:
            return name
    return fallback


def segment_type(segment: Any) -> str:
    kind = field(segment, "type")
    return kind if isinstance(kind, str) else ""


def segment_data(segment: Any) -> dict | None:
    """缺失或损坏时返回 None，让调用方决定是跳过、保留占位符还是拒绝收藏。"""
    data = field(segment, "data")
    return data if isinstance(data, dict) else None


def forward_records(response: Any) -> list:
    """兼容新旧 OneBot 的复数、单数键和单条记录。"""
    if not isinstance(response, dict):
        return []
    records = response.get("messages") or response.get("message") or response.get("nodes")
    if isinstance(records, dict):
        return [records]
    return records if isinstance(records, list) else []


def forward_node(record: Any) -> dict | None:
    """有些适配器会在每条记录外包装一层 node 消息段。"""
    if not isinstance(record, dict):
        return None
    if record.get("type") == "node" and "data" in record:
        return segment_data(record)
    return record


def node_content(record: dict) -> Any:
    return record.get("message") or record.get("content")
