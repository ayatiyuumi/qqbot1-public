"""把用户拿来的任意音/视频，转成 GPT-SoVITS 参考音频（16kHz 单声道 wav）。

用法（在项目目录 qqbot1 下运行）：
    .venv\\Scripts\\python.exe scripts\\prepare_ref_audio.py 输入文件 [输出文件] [起始秒] [时长秒]

示例：
    .venv\\Scripts\\python.exe scripts\\prepare_ref_audio.py voice_ref\\qianhua.mp4 voice_ref\\qianhua.wav 3 12
    （从第 3 秒开始，取 12 秒，输出 16k 单声道 wav）

从本地音频截取适合作为参考的一段，并按参数处理采样/声道。main 是命令行入口，运行前先确认输入与输出路径。
"""
import subprocess
import sys
from pathlib import Path

import imageio_ffmpeg


# 读取用户指定输入，使用 FFmpeg 按参数裁剪并转换参考音频；这是明确执行后才发生的文件操作。
# 生成音频与 GPT-SoVITS 当前使用哪份参考是两回事，后者还要由部署配置选择。
def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 1

    src = Path(sys.argv[1]).resolve()
    if not src.exists():
        print(f"找不到文件: {src}")
        return 1

    # 输出文件名：给了就用，没给就在输入文件名后加 .ref.wav
    out = Path(sys.argv[2]).resolve() if len(sys.argv) >= 3 else src.with_suffix(".ref.wav")
    start = float(sys.argv[3]) if len(sys.argv) >= 4 else 0.0
    duration = float(sys.argv[4]) if len(sys.argv) >= 5 else 15.0

    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    cmd = [
        ffmpeg, "-y",
        "-ss", f"{start}",
        "-i", str(src),
        "-t", f"{duration}",
        "-ar", "16000",     # 采样率 16k（GPT-SoVITS 常用）
        "-ac", "1",         # 单声道
        "-c:a", "pcm_s16le",  # 标准 wav 编码
        str(out),
    ]
    print("运行:", " ".join(cmd))
    try:
        subprocess.run(cmd, check=True)
    except subprocess.CalledProcessError as exc:
        print("ffmpeg 处理失败：", exc)
        return 1

    print(f"完成 -> {out}  (大小 {out.stat().st_size} 字节)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
