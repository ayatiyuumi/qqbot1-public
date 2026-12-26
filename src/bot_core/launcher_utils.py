"""外部启动器共用的文件工具，不负责启动具体服务。

ProcessLock 阻止多个启动器同时运行；RotatingLog 把 UTF-8 输出写成有限大小文件；
write_status/read_status 交换少量运行状态。只有调用这些工具时才访问本地文件。
锁要保持文件句柄打开直到任务结束；状态文件不代替端口和进程身份检查。
"""
import json
import os
import re
from pathlib import Path
import time
import uuid

RUNTIME_DIR = Path(__file__).resolve().parents[2] / ".runtime" / "launchers"


class ProcessLock:
    """锁由操作系统管理；进程异常退出也会释放，不用判断陈旧 PID。"""
    def __init__(self, path):
        self.path = Path(path)
        self.file = None

    def acquire(self):
        """立即尝试取锁，成功返回 True，已被占用则返回 False，不在这里等待。"""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        file = self.path.open("a+b")
        if file.tell() == 0:
            file.write(b"0")
            file.flush()
        file.seek(0)
        # Windows 锁住第一个字节；POSIX 锁住文件。句柄关闭时系统自动释放锁。
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            file.close()
            return False
        self.file = file
        return True

    def close(self):
        if self.file is not None:
            self.file.close()
            self.file = None

    def __enter__(self):
        if not self.acquire():
            raise BlockingIOError("启动器正在运行")
        return self

    # 上下文退出：正常结束和发生异常都会调用，清理逻辑写在这里以免遗漏。
    def __exit__(self, *args):
        self.close()


class RotatingLog:
    """以 UTF-8 追加，每份最多 2 MiB，保留三份备份；无超长行内存积累。"""
    # 参数 max_bytes：允许的字节数上限，用于约束内存或响应大小。
    def __init__(self, path, max_bytes=2 * 1024**2, backups=3):
        self.path = Path(path)
        self.max_bytes = max(64, max_bytes)
        self.backups = max(1, backups)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _rotate(self):
        # 先从最旧备份向后移动，再把当前文件变成 .1，避免覆盖尚未迁移的备份。
        oldest = Path(str(self.path) + f".{self.backups}")
        oldest.unlink(missing_ok=True)
        for number in range(self.backups - 1, 0, -1):
            source = Path(str(self.path) + f".{number}")
            if source.exists():
                source.replace(str(self.path) + f".{number + 1}")
        if self.path.exists():
            self.path.replace(str(self.path) + ".1")
            rolled = Path(str(self.path) + ".1")
            # 旧启动方式留下的大日志也要有上限，只保留最后一段。
            if rolled.stat().st_size > self.max_bytes:
                with rolled.open("rb") as file:
                    file.seek(-self.max_bytes, 2)
                    tail = file.read().decode("utf-8", errors="ignore")
                rolled.write_text(tail, encoding="utf-8")

    def write(self, text):
        # 按字符分块保证每个日志文件都是完整 UTF-8，不在汉字中间切开。
        step = self.max_bytes // 4
        for offset in range(0, len(text), step):
            data = text[offset:offset + step].encode("utf-8", errors="replace")
            size = self.path.stat().st_size if self.path.exists() else 0
            if size + len(data) > self.max_bytes:
                self._rotate()
            with self.path.open("ab") as file:
                file.write(data)


def write_status(path, state, **values):
    """只保存阶段、时间、PID、退出码和异常类型，不写账号、命令行或密钥。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"state": state, "updated_at": time.time()}
    data.update({key: values[key] for key in ("pid", "exit_code", "error_type") if key in values})
    temporary = path.with_suffix(f".tmp-{os.getpid()}")
    try:
        temporary.write_text(json.dumps(data), encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def read_status(path):
    """读取最多 8 KiB 的状态字典；不存在或损坏返回空字典，由调用者判定状态。"""
    try:
        path = Path(path)
        if path.stat().st_size > 8192:
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def new_status_path(directory: Path, name: str, *, include_reused: bool = False) -> Path:
    """为本次启动分配状态路径。保留最近八份和全部活动记录，历史清理失败不阻止启动。"""
    directory.mkdir(parents=True, exist_ok=True)
    finished = {"exited", "failed", "already_starting"}
    if include_reused:
        finished.add("reused")
    try:
        own_status = re.compile(rf"{re.escape(name)}-[a-f0-9]{{32}}\.json")
        history = sorted(
            (p for p in directory.iterdir() if own_status.fullmatch(p.name) and p.is_file() and not p.is_symlink()),
            key=lambda p: p.stat().st_mtime, reverse=True,
        )
        for path in history[8:]:
            if read_status(path).get("state") in finished:
                path.unlink(missing_ok=True)
    except OSError:
        # 其他启动器可能已经清理同一批记录，当前实例仍使用独立路径。
        pass
    return directory / f"{name}-{uuid.uuid4().hex}.json"
