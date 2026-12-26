"""公开作品的联网诊断；默认只取元数据，不连接QQ。

真实网络检查脚本：请求指定平台的公开作品元信息，不能当作完全离线的单元测试。main 决定样本，每次检查单独记录成功或错误。
显式加 --gif 时，还会下载AcFun两秒片段并转换成GIF，结果存入 .community-check。
平台抓取可能使用共享代理和本机已配置的登录态；不要将本脚本当成隔离配置的离线测试。
"""
import asyncio
import json
from pathlib import Path
import sys
import time
import argparse
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.bot_core.platform_media import fetch
from src.bot_core.video_gif import convert_url, GifOptions


# 这是实际联网诊断，仅使用命令行给出的公开作品；默认取元数据，转换选项才下载/运行媒体工具。
# 诊断不连接 QQ，也不会创建平台账号订阅；错误按平台分别报告。
async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gif", action="store_true", help="额外下载 AcFun 的两秒片段验证 GIF，不向 QQ 发送")
    args = parser.parse_args()
    cases = {"acfun": "https://www.acfun.cn/v/ac35457073", "youtube": "https://youtu.be/aqz-KE-bpKQ",
             "kuaishou": "https://v.kuaishou.com/2yAnzeZ"}
    async def check(platform, url):
        start = time.monotonic()
        try:
            result = await fetch(platform, url)
            outcome = {"ok": True, "title": result.title, "images": len(result.images), "duration": result.duration,
                       "gif_source_available": bool(result.video_url)}
            if args.gif and platform == "acfun" and result.video_url:
                data = await convert_url(result.video_url, GifOptions(0, 2, 320, 10),
                    headers={"Referer": "https://www.acfun.cn/"}, protocol=result.video_protocol)
                (ROOT / ".community-check/acfun-clip-demo.gif").write_bytes(data)
                outcome["gif_bytes"] = len(data)
        except Exception as exc:
            outcome = {"ok": False, "error_type": type(exc).__name__}
        outcome["seconds"] = round(time.monotonic() - start, 2)
        print(platform, json.dumps(outcome, ensure_ascii=True), flush=True)
        return platform, outcome
    outcomes = dict(await asyncio.gather(*(check(platform, url) for platform, url in cases.items())))
    target = ROOT / ".community-check/platform-network-check.json"
    target.parent.mkdir(exist_ok=True)
    target.write_text(json.dumps(outcomes, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    asyncio.run(main())
