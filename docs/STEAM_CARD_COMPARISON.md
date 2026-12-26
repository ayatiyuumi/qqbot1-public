# Steam 卡片绘图对比（2026-10-03）

现有 `steam_monitor/card.py` 的绘图保持原样。对比脚本只在 `.community-check` 写样例，
不替换线上绘图、不加载参考插件、不使用真实玩家资料、不向 QQ 发消息。

运行 `.venv/Scripts/python.exe scripts/compare_steam_cards.py`，输出
`.community-check/steam-comparison/comparison.png` 和四张单独原尺寸 PNG。
参考来源：[nonebot-plugin-steam-info](https://github.com/zhaomaoniu/nonebot-plugin-steam-info)，
使用官方 PyPI 1.3.5 wheel 的 `draw.py` 和模板，下载校验 SHA256，不安装插件。
原版支持外部 MiSans Regular/Light/Bold；本机样例使用微软雅黑对应字重，
因此这是原版布局与绘图处理的对比，字体观感不保证与上游示例完全一致。

两边输入相同头像、背景、昵称、游戏横幅、时长与成就；背景和图标为合成数据。
A 当前资料卡原尺寸 2560×1440，B 原版资料卡 1920×1080。并排图统一缩放便于看布局，
原 PNG 保留各自原始尺寸。通知小卡 A 是 354×88，B 使用参考模板的原始尺寸。

当前资料卡保留全幅背景、四边渐隐、棕色成就区域和中西文字体分段，通知卡布局更紧凑。
参考版在中央资料区重采样并模糊背景、从背景色生成顶栏和成就条；通知名字与游戏字重较大。
两者均使用 Pillow；换绘图库不是优化的前提。一次样例计时包含 PNG 编码，但输出尺寸不同，
不能据此判断某版整体更快。

可在用户选定布局后继续做、不改变视觉的优化：

- 把 `_build_card` 末尾的 Pillow 绘图放入现有 `run_blocking`，减轻事件循环阻塞。
- 为通知卡字体和固定背景/蒙版增加有上限的缓存；大卡已有 `_profile_fonts` 缓存，应保留。
- 对较长标题做二分宽度裁切，减少反复测量；用同输入的像素对比确认省略位置不变。
- 对重复资料请求缓存渲染结果，键中包含状态、游戏与图像内容，避免显示过期状态。

最终采用 A、B 或两种卡片分别选择，由用户看图决定。
