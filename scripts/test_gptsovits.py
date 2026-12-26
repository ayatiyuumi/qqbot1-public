"""测试本地 GPT-SoVITS 的 /tts 接口是否正常（API 启动后才能用）。

用法（在项目目录 qqbot1 下运行）：
    .venv\\Scripts\\python.exe scripts\\test_gptsovits.py [要合成的文字] [参考音频路径] [参考音频文字]

默认：
    文字 = "你好，我是千花"
    参考音频路径 = ""（先用集成包自带的示例参考音频）
    参考音频文字 = ""（参考音频里说的那句话，日语）

成功会把返回的 wav 存到 voice_ref/_api_test.wav。

请求固定本机地址127.0.0.1:9880的GPT-SoVITS API并保存返回音频，用于真实服务联调。
main 读取测试参数、发请求和检查结果；它不是启动NoneBot的脚本。
"""
import sys

import httpx

API_URL = "http://127.0.0.1:9880/tts"
TEXT = sys.argv[1] if len(sys.argv) > 1 else "你好，我是千花"
REF_AUDIO = sys.argv[2] if len(sys.argv) > 2 else ""
PROMPT_TEXT = sys.argv[3] if len(sys.argv) > 3 else ""


# 这是实际调用本地 /tts 的诊断入口，会请求语音合成并保存输出，不是只读健康检查。
# 按命令行参数组织文本/参考音频；失败返回非零状态供终端判断。
def main() -> int:
    payload = {
        "text": TEXT,
        "text_lang": "zh",
        "ref_audio_path": REF_AUDIO,
        "prompt_text": PROMPT_TEXT,
        "prompt_lang": "ja",
        "media_type": "wav",
        "streaming_mode": False,
    }
    print("POST", API_URL)
    print("payload:", payload)

    try:
        resp = httpx.post(API_URL, json=payload, timeout=300.0)
    except httpx.HTTPError as exc:
        print("请求失败（GPT-SoVITS 没启动？）：", exc)
        return 1

    print("status:", resp.status_code)
    if resp.status_code != 200:
        print("error body:", resp.text[:500])
        return 1

    out = "voice_ref/_api_test.wav"
    with open(out, "wb") as f:
        f.write(resp.content)
    print("OK ->", out, "bytes =", len(resp.content))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
