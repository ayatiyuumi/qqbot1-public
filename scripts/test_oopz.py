"""测试 Oopz 房间进出监听（独立小脚本，不依赖 NoneBot）。

作用：验证 oopz-sdk 能不能用 .env.prod 里的手机号+密码登录、
能不能连上 WebSocket、能不能自动订阅已加入的域，并打印：
- 已加入的域 / 频道列表（确认有没有你的目标域、房间名长啥样）
- 实时收到的 voice.enter / voice.leave 事件（有人在测试期间进出房间才会出现）

用法（在项目目录 qqbot1 下运行）：
    .venv\\Scripts\\python.exe scripts\\test_oopz.py [监听秒数]

默认监听 50 秒后自动结束。想多等一会就把秒数改大，比如 120。

连接Oopz的独立真实联调工具。_read_env 读取所需配置，_mask 用于脱敏，main 创建SDK连接并监听事件；不应把它当完全离线测试运行。
"""
import asyncio
import sys
from pathlib import Path

from oopz_sdk import OopzBot, OopzConfig

# 脚本按路径运行时，把项目目录加入模块搜索路径，以便和插件复用 DNS 修复。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.bot_core.oopz_network import use_system_dns

# .env.prod 在项目根目录（scripts 的上一级）。
ENV_PATH = Path(__file__).resolve().parents[1] / ".env.prod"


# 只读取 KEY=VALUE 文本，不执行文件里的命令或 Python 表达式；这里只为独立脚本取得指定配置。
def _read_env(path: Path) -> dict[str, str]:
    """极简解析 .env.prod：只读 KEY=VALUE，跳过注释和空行。"""
    vals: dict[str, str] = {}
    if not path.exists():
        return vals
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        vals[key.strip()] = value.strip()
    return vals


def _mask(phone: str) -> str:
    """手机号打码，避免日志里泄露完整号码。"""
    phone = phone.strip()
    if len(phone) >= 7:
        return phone[:3] + "****" + phone[-4:]
    return "****"


# 独立诊断会真实登录 Oopz 并监听指定秒数；它不是 unittest 回归，也不会启动 NoneBot/QQ。
# 连接与运行结束都要关闭 SDK 会话；日志中的手机号使用 _mask 处理，不输出密码。
async def main(seconds: float) -> int:
    env = _read_env(ENV_PATH)
    phone = env.get("OOPZ_LOGIN_PHONE", "").strip()
    password = env.get("OOPZ_LOGIN_PASSWORD", "").strip()

    if not phone or not password:
        print("[FAIL] 没在 .env.prod 里读到 OOPZ_LOGIN_PHONE / OOPZ_LOGIN_PASSWORD")
        return 1

    print(f"[1] 用手机号 {_mask(phone)} 登录 Oopz ...")
    config = OopzConfig(auto_subscribe_joined_areas=True)
    await config.login_async(phone=phone, password=password, method="password")
    print(f"[1] 登录成功，person_uid = {config.person_uid}")

    bot = OopzBot(config)
    use_system_dns(bot)

    @bot.on_ready
    async def on_ready(ctx):
        print("[2] WebSocket 已连接（ready 事件）")
        try:
            areas = await bot.areas.get_joined_areas()
            print(f"[2] 已加入 {len(areas)} 个域：")
            for a in areas:
                print(f"     域「{a.name}」 id={a.area_id}")
                try:
                    groups = await bot.areas.get_area_channels(a.area_id)
                    for g in groups:
                        for ch in g.channels:
                            typ = getattr(ch, "channel_type", "") or "?"
                            print(f"         - [{typ}] {ch.name}  id={ch.channel_id}")
                except Exception as exc:
                    print(f"         （拉取频道列表失败：{exc!r}）")
        except Exception as exc:
            print(f"[2] 拉取域列表失败：{exc!r}")

    @bot.on("voice.enter")
    async def on_enter(ctx, event):
        print(
            f"[EVENT] voice.enter  area={event.area} channel={event.channel} "
            f"persons={event.persons} active={event.active_num}"
        )

    @bot.on("voice.leave")
    async def on_leave(ctx, event):
        print(
            f"[EVENT] voice.leave  area={event.area} channel={event.channel} "
            f"persons={event.persons} active={event.active_num}"
        )

    @bot.on_error
    async def on_error(ctx, error):
        print(f"[ERROR] {error!r}")

    # 打印没见过的原始事件（排查用，方便看 Oopz 还推了什么）。
    @bot.on_raw_event
    async def on_raw(ctx, event):
        name = getattr(event, "event_name", "?")
        if name not in (
            "message", "message.private", "message.edit", "message.private.edit",
            "recall", "recall.private", "voice.enter", "voice.leave",
        ):
            print(f"[RAW] {name}  event_type={getattr(event, 'event_type', '?')}")

    print(f"[3] 开始监听，{seconds:g} 秒后自动结束（期间有人进出房间会打印 EVENT）...")
    try:
        await asyncio.wait_for(bot.run(), timeout=seconds)
    except asyncio.TimeoutError:
        print(f"[4] 已监听 {seconds:g} 秒，准备停止 ...")
    finally:
        await bot.stop()
    print("[5] 测试结束")
    return 0


if __name__ == "__main__":
    secs = float(sys.argv[1]) if len(sys.argv) > 1 else 50.0
    raise SystemExit(asyncio.run(main(secs)))
