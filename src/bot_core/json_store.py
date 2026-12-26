"""JSON 文件读写工具。

插件的数据文件大多很小，但直接覆盖写入时，如果进程恰好被终止，原文件可能只
剩下一半内容。这里统一采用“同目录临时文件 + 原子替换”，并使用唯一临时文件名，
避免两个保存动作共用固定 ``.tmp`` 文件。

load_json 和 atomic_write_json 负责单次读写。JsonCollection 为固定字段的列表或字典
检查外层结构，读取失败后防止意外覆盖。业务层仍负责并发协调和每条记录的验证。
"""

from __future__ import annotations

from copy import deepcopy
import json
import logging
import os
import tempfile
from pathlib import Path
from typing import Any


# path 是调用方已经定位的文件；函数只读取/解码，不创建缺失文件，也不吞掉损坏异常。
# 读取失败后的默认值或停止策略由业务层决定，权限文件与投递确认不能使用相同默认策略。
def load_json(path: Path) -> Any:
    """读取一个 JSON 文件。

    文件不存在、编码错误或 JSON 损坏时会保留原始异常，让各插件按自己的业务语义
    记录日志并选择默认值；公共层不擅自吞掉故障。
    """
    return json.loads(path.read_text(encoding="utf-8"))


# 先把完整 JSON 写入目标同目录的临时文件，flush/fsync 后用 os.replace 替换正式文件。
# 同目录替换降低半份文件被读到的风险；它不等于为整个读→修改→写流程提供跨任务锁。
# indent/separators 控制可读与紧凑输出，均不改变数据结构；失败时 finally 清理临时文件。
def atomic_write_json(
    path: Path,
    data: Any,
    *,
    indent: int | None = 2,
    separators: tuple[str, str] | None = None,
) -> None:
    """把数据完整、原子地写入 ``path``。

    临时文件必须和目标文件位于同一目录，才能保证 ``os.replace`` 不跨磁盘。写入后
    先 flush/fsync，再替换目标文件；异常时会清理未完成的临时文件。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(
        data,
        ensure_ascii=False,
        indent=indent,
        separators=separators,
    )

    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="",
            prefix=f".{path.name}.",
            suffix=".tmp",
            dir=path.parent,
            delete=False,
        ) as temp_file:
            temp_path = Path(temp_file.name)
            temp_file.write(text)
            temp_file.flush()
            os.fsync(temp_file.fileno())

        os.replace(temp_path, path)
        temp_path = None
    finally:
        if temp_path is not None:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                # 原始写入异常更重要；临时文件清理失败不应覆盖它。
                pass


class JsonCollection:
    """一个插件持有一个实例。文件缺失可以新建，已有文件损坏时保留上次的内存状态。"""

    def __init__(self, field: str, kind: type[list] | type[dict]) -> None:
        self.field = field
        self.kind = kind
        self._unreadable: set[Path] = set()

    def load(self, path: Path, current: dict, logger) -> dict:
        try:
            data = load_json(path)
            if not isinstance(data, dict) or not isinstance(data.get(self.field), self.kind):
                raise ValueError("集合字段缺失或类型不正确")
        except FileNotFoundError:
            data = current
        except Exception as exc:
            self._unreadable.add(path)
            logger.warning(f"[{self.field}] 数据读取失败，暂停写入原文件：{type(exc).__name__}")
            return current
        self._unreadable.discard(path)
        return data

    def require_writable(self, path: Path) -> None:
        if path in self._unreadable:
            raise OSError(f"{self.field} 读取失败，请先恢复并重新加载数据。")


class GroupRecords:
    """按群号存一份记录，保留 v1 格式和未知字段。调用方只修改副本，写成功后才可见。"""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._collection = JsonCollection("groups", dict)
        self._data: dict | None = None

    def _load(self) -> dict:
        if self._data is None:
            empty = {"v": 1, "groups": {}}
            self._data = self._collection.load(self.path, empty, logging.getLogger(__name__))
        return self._data

    def keys(self) -> tuple[str, ...]:
        return tuple(self._load()["groups"])

    def get(self, group_id: object) -> dict | None:
        record = self._load()["groups"].get(str(group_id))
        return deepcopy(record) if isinstance(record, dict) else None

    def replace(self, group_id: object, record: dict | None) -> None:
        """只替换一群。传入 None 表示移除该群的这项记录。"""
        data = self._load()
        self._collection.require_writable(self.path)
        groups = data["groups"].copy()
        key = str(group_id)
        if key in groups and not isinstance(groups[key], dict):
            raise ValueError("原群记录格式异常，保留原文件")
        if record is None:
            if key not in groups:
                return
            del groups[key]
        else:
            groups[key] = deepcopy(record)
        updated = {**data, "groups": groups}
        atomic_write_json(self.path, updated)
        self._data = updated
