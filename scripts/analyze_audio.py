"""分析 wav 音频的能量分布，帮你找到「有说话」的时间段。

用法（在项目目录 qqbot1 下运行）：
    .venv\\Scripts\\python.exe scripts\\analyze_audio.py <wav文件> [窗口秒数]

输出：每 0.5 秒一段的声音响度（'#' 越多越响，'.' 表示静音），
以及「有声音」的连续时间段汇总，方便你挑一段干净的当参考音频。

分析本地音频的时长和音量区间。rms_db 把样本幅度转成分贝，main 读取输入并报告；它不会训练或启动语音模型。
"""
import array
import math
import sys
import wave
from pathlib import Path


def rms_db(samples) -> float:
    """把一段采样转成分贝（相对满幅），静音约 -90 以下。"""
    if not samples:
        return -100.0
    total = sum(s * s for s in samples)
    rms = math.sqrt(total / len(samples))
    if rms <= 0:
        return -100.0
    return 20.0 * math.log10(rms / 32768.0)


# 从命令行读取用户指定 wav，按窗口计算能量并输出有声区间；返回 0/1 作为进程退出状态。
# 结果用于挑参考片段，不会自动改写原音频或更新机器人语音配置。
def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 1

    path = Path(sys.argv[1]).resolve()
    if not path.exists():
        print(f"找不到文件: {path}")
        return 1

    win = float(sys.argv[2]) if len(sys.argv) > 2 else 0.5

    with wave.open(str(path), "rb") as w:
        nch = w.getnchannels()
        sw = w.getsampwidth()
        rate = w.getframerate()
        nframes = w.getnframes()
        frames = w.readframes(nframes)

    if sw != 2:
        print(f"仅支持 16 位 PCM，当前是 {sw * 8} 位")
        return 1

    samples = array.array("h")
    samples.frombytes(frames)
    if nch == 2:
        samples = samples[0::2]  # 只取左声道

    win_samples = int(rate * win)
    total_sec = nframes / rate
    print(f"采样率 {rate}Hz  声道 {nch}  总时长 {total_sec:.2f}s")
    print("时间轴（'#' 越多越响，静音显示 . ）：\n")

    segs = []
    t = 0.0
    i = 0
    n = len(samples)
    while i < n:
        chunk = samples[i:i + win_samples]
        db = rms_db(chunk)
        segs.append((t, db))
        if db >= -40:
            bar = "#" * max(1, int((db + 60) / 3))
        else:
            bar = "."
        print(f"{t:6.1f}s  {db:6.1f}dB  {bar}")
        t += win
        i += win_samples

    # 汇总连续有声音的时间段
    print("\n有声音的时间段（响度 >= -40dB）：")
    in_voice = False
    start = 0.0
    last_t = 0.0
    for (tt, db) in segs:
        last_t = tt + win
        loud = db >= -40
        if loud and not in_voice:
            start = tt
            in_voice = True
        elif not loud and in_voice:
            print(f"  {start:6.1f}s ~ {tt:6.1f}s")
            in_voice = False
    if in_voice:
        print(f"  {start:6.1f}s ~ {last_t:6.1f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
