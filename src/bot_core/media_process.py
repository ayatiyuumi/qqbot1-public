"""以参数列表运行 FFmpeg / yt-dlp 等工具，限制时间和输出大小。

run_process 返回 stdout 字节，非零退出则转成可公开的固定错误提示。
stdout 和 stderr 并行读取，避免某个管道写满后进程卡住；异常、超时或取消
都会在退出前回收本次创建的进程和读取任务。本模块不拼接 shell 命令。
"""
import asyncio
import subprocess
import sys


async def _read_stream(stream: asyncio.StreamReader, limit: int) -> bytes:
    """上限按字节累计，两条管道各自独立计数。"""
    output = bytearray()
    while chunk := await stream.read(65536):
        if len(output) + len(chunk) > limit:
            raise ValueError("媒体工具输出过大")
        output.extend(chunk)
    return bytes(output)


def _process_error(errors: bytes) -> str:
    """工具输出可能包含签名地址或凭据，对外只使用固定文案。"""
    if b"Sign in to confirm" in errors:
        return "平台要求登录验证，请打开原链接，当前出口可能触发风控"
    if b"HTTP Error 429" in errors:
        return "平台请求过于频繁，请稍后重试"
    if b"HTTP Error 403" in errors:
        return "平台拒绝访问这个视频，请打开原链接"
    return "媒体工具未能读取视频，来源可能受限、过期或格式不支持"


async def _discard(stream: asyncio.StreamReader) -> None:
    while await stream.read(65536):
        pass


async def _reap(process, readers) -> None:
    """先停止生产输出，再排空管道。超限时读任务会提前退出，直接 wait 可能一直等管道。"""
    if process.returncode is None:
        try:
            process.kill()
        except ProcessLookupError:
            pass
    for reader in readers:
        reader.cancel()
    await asyncio.gather(*readers, return_exceptions=True)
    await asyncio.gather(_discard(process.stdout), _discard(process.stderr), return_exceptions=True)
    await process.wait()


async def run_process(args, *, timeout=60, max_output=2_000_000):
    """参数逐项传给进程，同时读取两个输出管道。超时、超限或取消时只回收本次启动的进程。"""
    options = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
    process = await asyncio.create_subprocess_exec(
        *map(str, args), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, **options,
    )
    readers = (
        asyncio.create_task(_read_stream(process.stdout, max_output)),
        asyncio.create_task(_read_stream(process.stderr, 128000)),
    )
    try:
        async with asyncio.timeout(timeout):
            output, errors = await asyncio.gather(*readers)
            code = await process.wait()
    except BaseException:
        await _reap(process, readers)
        raise
    if code:
        raise ValueError(_process_error(errors))
    return output
