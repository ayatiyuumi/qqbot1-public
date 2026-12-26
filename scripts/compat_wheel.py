"""社区兼容包的离线构建步骤。验证上游内容，应用指定修改，最后为成品生成 RECORD。"""

from __future__ import annotations

import base64
import csv
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
from tempfile import NamedTemporaryFile
from zipfile import ZipFile, ZIP_DEFLATED

Patch = bytes | tuple[str, str] | tuple[tuple[str, str], ...]


def _patch_source(data: bytes, path: str, change: Patch) -> bytes:
    """整份替换与逐段替换都在生成文件校验表之前完成。"""
    if isinstance(change, bytes):
        return change
    text = data.decode("utf-8")
    pairs = (change,) if isinstance(change[0], str) else change
    for old, new in pairs:
        if old not in text:
            raise ValueError(f"未找到预期的源码片段：{path}")
        text = text.replace(old, new)
    return text.encode("utf-8")


def _metadata(data: bytes, version: str, local_version: str, changes: dict[str, str | None]) -> bytes:
    """只改头部。精确匹配包名，避免把 pydantic 的要求套给 pydantic-settings。"""
    header, split, description = data.decode("utf-8").replace("\r\n", "\n").partition("\n\n")
    pending = {key.casefold() for key in changes}
    requests = {key.casefold(): value for key, value in changes.items()}
    saw_version = False
    lines = []
    for line in header.splitlines():
        if line == f"Version: {version}":
            line = f"Version: {local_version}"
            saw_version = True
        match = re.match(r"Requires-Dist:\s*([A-Za-z0-9._-]+)", line, re.I)
        if match and (name := match[1].casefold()) in requests:
            pending.discard(name)
            requirement = requests[name]
            if requirement is None:
                continue
            line = f"Requires-Dist: {requirement}"
        lines.append(line)
    if not saw_version or pending:
        raise ValueError(f"版本或依赖声明与预期不符，未找到 {sorted(pending)}")
    return ("\n".join(lines) + (split + description if split else "\n")).encode("utf-8")


def _read_files(content: bytes, version: str, local_version: str, changes: dict, patches: dict) -> dict[str, bytes]:
    files = {}
    pending = set(patches)
    with ZipFile(io.BytesIO(content)) as archive:
        for entry in archive.namelist():
            if entry.endswith(".dist-info/RECORD"):
                continue
            if ".." in PurePosixPath(entry).parts or entry.startswith("/") or "\\" in entry or ":" in entry:
                raise ValueError("归档文件名不在包内")
            target = entry.replace(f"-{version}.dist-info/", f"-{local_version}.dist-info/")
            if target in files:
                raise ValueError(f"包内文件重复：{target}")
            data = archive.read(entry)
            if entry in patches:
                data = _patch_source(data, entry, patches[entry])
                pending.remove(entry)
            if entry.endswith(".dist-info/METADATA"):
                if not target.endswith(f"-{local_version}.dist-info/METADATA"):
                    raise ValueError("元数据路径与声明的版本不一致")
                data = _metadata(data, version, local_version, changes)
            files[target] = data
    if pending:
        raise ValueError(f"未找到需修改的文件：{sorted(pending)}")
    return files


def write_wheel(files: dict[str, bytes], output: Path) -> None:
    metadata, = (path for path in files if path.endswith(".dist-info/METADATA"))
    record_path = metadata.rsplit("/", 1)[0] + "/RECORD"
    record = io.StringIO(newline="")
    writer = csv.writer(record)
    output.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=output.parent, suffix=".tmp", delete=False) as handle:
        staging = Path(handle.name)
    try:
        with ZipFile(staging, "w", ZIP_DEFLATED) as archive:
            for path, data in files.items():
                if path == record_path:
                    continue
                digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
                writer.writerow((path, "sha256=" + digest, len(data)))
                archive.writestr(path, data)
            writer.writerow((record_path, "", ""))
            archive.writestr(record_path, record.getvalue().encode("utf-8"))
        os.replace(staging, output)
    finally:
        staging.unlink(missing_ok=True)


def build_wheel(
    name: str, version: str, asset: dict, content: bytes, directory: Path, *,
    changes: dict[str, str | None], patches: dict[str, Patch], notes: list[str] | None = None,
) -> Path:
    """不负责下载或安装。来源散列不一致或缺少预期替换点时保留已有成品。"""
    if hashlib.sha256(content).hexdigest() != asset["digests"]["sha256"]:
        raise ValueError(f"{name} 下载校验失败")
    filename = asset["filename"]
    if Path(filename).name != filename or not filename.endswith(f"-{version}-py3-none-any.whl"):
        raise ValueError("上游包名称或版本异常")
    local_version = version + "+qqbot1.1"
    output = directory / filename.replace(f"-{version}-", f"-{local_version}-", 1)
    files = _read_files(content, version, local_version, changes, patches)
    write_wheel(files, output)
    provenance = {
        "source": asset["url"], "sha256": asset["digests"]["sha256"],
        "version": local_version,
        "dependency_changes": {key: value or "removed (dev-only)" for key, value in changes.items()},
        "source_modified": bool(patches), "source_patches": notes if notes is not None else list(patches),
    }
    (directory / f"{name}-provenance.json").write_text(
        json.dumps(provenance, ensure_ascii=False, indent=2), encoding="utf-8",
    )
    return output
