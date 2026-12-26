"""独立服务的日志转发进程；机器人退出后服务和日志轮换仍继续。

由 external_service.py 按路径运行。只把子进程输出写入服务自己的日志，
给监控台的状态文件只写退出码和异常类型。

从 run 开始阅读：取跨进程锁 → 启动真实服务 → 逐块转发合并输出 → 记录退出并释放锁。
作为脚本运行时先把项目根加入 sys.path 以便导入公共工具，这是本文件的导入副作用；
真正启动服务只发生在调用 run 或执行文件入口时。
"""
import argparse
import codecs
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from src.bot_core.launcher_utils import ProcessLock, RotatingLog, write_status


def run(command, cwd, log_path, lock_path, status_path):
    """command 为程序参数列表；返回服务退出码，启动/日志异常时返回 1。"""
    lock = ProcessLock(lock_path)
    if not lock.acquire():
        write_status(status_path, "already_starting")
        return 0
    child = None
    try:
        output = RotatingLog(log_path)
        child = subprocess.Popen(command, cwd=str(cwd), stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        write_status(status_path, "started", pid=child.pid)
        # 4096 字节的块可能正好切开一个汉字，用增量解码器保留未完整的字节。
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        while data := child.stdout.read1(4096):
            output.write(decoder.decode(data))
        output.write(decoder.decode(b"", final=True))
        code = child.wait()
        write_status(status_path, "exited", pid=child.pid, exit_code=code)
        return code
    except Exception as exc:
        write_status(status_path, "failed", error_type=type(exc).__name__)
        # 只有本转发进程启动的服务，才在日志写入失败时收尾，避免管道堵死。
        if child is not None and child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
        return 1
    finally:
        if child is not None and child.stdout is not None:
            child.stdout.close()
        lock.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--cwd", type=Path, required=True)
    parser.add_argument("--log", type=Path, required=True)
    parser.add_argument("--lock", type=Path, required=True)
    parser.add_argument("--status", type=Path, required=True)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    raise SystemExit(run(command, args.cwd, args.log, args.lock, args.status))
