"""同一套合成数据对比本项目与 Steam-info 原版绘图；不修改线上实现。

参考 draw.py 保存在忽略目录，直接执行原版渲染。只有字体路径和样例输入由本脚本
提供；参考插件不会被 NoneBot 加载。所有头像、背景、横幅均为本地合成样例。

绘图对比工具，卡片使用固定示例与本地合成素材；上游参考资源通过PyPI联网下载。
这里只制作预览，不切换生产Steam卡片的绘图实现。
"""
import importlib
import importlib.util
import hashlib
import io
import json
from pathlib import Path
import sys
import time
import types
import urllib.request
import zipfile
from PIL import Image, ImageDraw, ImageFont
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
OUT = ROOT / ".community-check/steam-comparison"
REF = ROOT / ".community-check/references/nonebot-plugin-steam-info/nonebot_plugin_steam_info"
OUT.mkdir(parents=True, exist_ok=True)


def package(name, path):
    module = types.ModuleType(name)
    module.__path__ = [str(path)]
    sys.modules[name] = module
    return module


def font(size, bold=False):
    return ImageFont.truetype("C:/Windows/Fonts/msyhbd.ttc" if bold else "C:/Windows/Fonts/msyh.ttc", size)


def encoded(image):
    stream = io.BytesIO()
    image.save(stream, format="PNG")
    return stream.getvalue()


def main():
    package("_compare_local", ROOT / "src/plugins/steam_monitor")
    for part in ("api", "config"):
        sys.modules["_compare_local." + part] = types.ModuleType("_compare_local." + part)
    local = importlib.import_module("_compare_local.card")
    package("_compare_reference", REF)
    utils = types.ModuleType("_compare_reference.utils")
    utils.hex_to_rgb = lambda value: tuple(int(value[i:i + 2], 16) for i in (0, 2, 4))
    sys.modules[utils.__name__] = utils
    # 优先获取发行 wheel 中自带的模板/字体；不安装插件。
    metadata = json.load(urllib.request.urlopen("https://pypi.org/pypi/nonebot-plugin-steam-info/1.3.5/json", timeout=20))
    wheel = next(item for item in metadata["urls"] if item["filename"].endswith(".whl"))
    payload = urllib.request.urlopen(wheel["url"], timeout=30).read()
    if hashlib.sha256(payload).hexdigest() != wheel["digests"]["sha256"]:
        raise ValueError("Reference wheel digest mismatch")
    archive = zipfile.ZipFile(io.BytesIO(payload))
    for entry in archive.namelist():
        if entry in {"nonebot_plugin_steam_info/draw.py", "nonebot_plugin_steam_info/models.py"} or (
                entry.startswith("nonebot_plugin_steam_info/res/") and entry.endswith((".png", ".jpg"))):
            target = REF / Path(entry).relative_to("nonebot_plugin_steam_info")
            if REF.resolve() not in target.resolve().parents:
                raise ValueError("Unsafe reference path")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(archive.read(entry))
    reference = importlib.import_module("_compare_reference.draw")
    # MiSans 是上游可配置的外部字体，使用本机现有字体保证样例可复现。
    reference.set_font_paths("C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/msyhl.ttc", "C:/Windows/Fonts/msyhbd.ttc")
    reference.check_font()
    # 合成背景：相同的青紫光影与轮廓，避免用真实玩家和受版权保护的素材。
    w, h = 1920, 1080
    x, y = np.meshgrid(np.linspace(0, 1, w), np.linspace(0, 1, h))
    light = np.exp(-((x - .8) ** 2 + (y - .38) ** 2) / .08)
    pixels = np.stack((16 + 75 * light + 16 * x, 22 + 80 * light + 12 * (1-x), 40 + 110 * light), axis=-1).astype("uint8")
    background = Image.fromarray(pixels)
    draw = ImageDraw.Draw(background)
    draw.ellipse((1270, 115, 1500, 345), fill=(23, 44, 71))
    draw.polygon([(1365, 290), (1560, 1040), (1120, 1040)], fill=(13, 30, 53))
    draw.line([(1470, 365), (1750, 810)], fill=(49, 126, 143), width=18)
    avatar = Image.new("RGB", (256, 256), (46, 95, 120))
    ad = ImageDraw.Draw(avatar)
    ad.ellipse((42, 32, 212, 202), fill=(119, 190, 181))
    ad.text((128, 90), "N", font=font(88, True), fill=(22, 61, 83), anchor="mt")
    names = ["Counter-Strike 2", "Stardew Valley", "星露谷物语 · 示例游戏"]
    colors = [(126, 102, 65), (53, 96, 72), (88, 65, 124)]
    games, headers, achievements, ref_games = [], {}, {}, []
    for i, (name, color) in enumerate(zip(names, colors)):
        appid = 10 + i
        header = Image.new("RGB", (460, 172), color)
        hd = ImageDraw.Draw(header)
        hd.line((0, 170, 460, 0), fill=tuple(min(255, c + 50) for c in color), width=35)
        hd.text((22, 50), name[:24], font=font(24, True), fill="white")
        icons = []
        for k in range(5):
            icon = Image.new("RGB", (64, 64), (50 + 20*k, 84, 118))
            ImageDraw.Draw(icon).text((32, 12), str(k + 1), font=font(26, True), anchor="mt", fill="white")
            icons.append(encoded(icon))
        games.append({"appid": appid, "name": name, "playtime_forever": 7200 - 1200*i,
                      "playtime_2weeks": 360 - 60*i, "rtime_last_played": 1790966400 - 86400*i})
        headers[appid] = encoded(header)
        achievements[str(appid)] = {"achieved": 12 + i, "total": 40 + i*10, "status": "ok", "icon_bytes": icons}
        ref_games.append({"game_header": encoded(header), "game_name": name, "game_time": f"{120-20*i} 小时",
            "last_play_time": f"最后运行日期：{3-i} 10月, 2026", "achievements": [{"image": data} for data in icons],
            "completed_achievement_number": 12+i, "total_achievement_number": 40+i*10})
    player = {"personaname": "NoneBot 测试玩家", "steamid": "76561197960278073"}
    started = time.perf_counter()
    original = local._render_card(player, {"games": games}, encoded(avatar), encoded(background),
                                 headers=headers, profile_achievements=achievements)
    original_time = time.perf_counter() - started
    (OUT / "A-current-profile.png").write_bytes(original)
    np.random.seed(42)
    started = time.perf_counter()
    other = reference.draw_player_status(background.copy(), avatar.copy(), player["personaname"],
        str(int(player["steamid"]) - 76561197960265728), "", "15.0 小时（过去 2 周）", ref_games)
    other.save(OUT / "B-steam-info-profile.png")
    reference_time = time.perf_counter() - started
    (OUT / "A-current-notify.png").write_bytes(local._render_notify_card(encoded(avatar), player["personaname"], "正在玩", names[0]))
    reference.draw_start_gaming(avatar.copy(), player["personaname"], names[0]).save(OUT / "B-steam-info-notify.png")
    # 并排缩放仅用于展示，单图保留渲染器原始输出尺寸。
    board = Image.new("RGB", (1600, 610), (245, 247, 250))
    bd = ImageDraw.Draw(board)
    bd.text((30, 12), "A  你现在的版本（保留）", font=font(24, True), fill=(30, 43, 55))
    bd.text((830, 12), "B  Steam-info 原版布局（仅预览）", font=font(24, True), fill=(30, 43, 55))
    for image, left in [(Image.open(io.BytesIO(original)), 20), (other, 820)]:
        image = image.resize((760, 428), Image.Resampling.LANCZOS)
        board.paste(image, (left, 60))
    for path, left in [(OUT / "A-current-notify.png", 20), (OUT / "B-steam-info-notify.png", 820)]:
        image = Image.open(path).convert("RGB")
        board.paste(image, (left, 505))
    board.save(OUT / "comparison.png")
    (OUT / "comparison.json").write_text(json.dumps({"current_seconds": original_time, "reference_seconds": reference_time,
        "current_size": [2560,1440], "reference_size": list(other.size),
        "font_note": "Upstream MiSans external fonts substituted with installed Microsoft YaHei; layouts and renderer unchanged",
        "timing_note": "Single sample including PNG save; output sizes differ, so timings cannot establish which renderer is faster",
        "reference": "nonebot-plugin-steam-info 1.3.5", "synthetic_data": True}, indent=2), encoding="utf-8")
    print("COMPARISON", str(OUT / "comparison.png"))
    print("RENDER_SECONDS", round(original_time, 3), round(reference_time, 3))


if __name__ == "__main__":
    main()
