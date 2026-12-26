# 代码审阅与修复记录

记录日期：2026-10-04。上一轮先完成源码说明与等价排版，本轮检查实际调用链并修复
确认的问题。下面的问题均有离线复现和回归验证，状态为已修复。

## 1. 快手、AcFun、YouTube 的自动预览分类接口不一致

问题出现在“找到链接”的阶段，尚未请求平台内容。

当前调用链如下：

```text
平台 handlers.py 注册的消息匹配规则
  → platform_handlers.find(event, platform)
  → share_preview.find_share(message, classify_callback)
  → platform_media.classify(platform, url)
```

[platform_media.classify](../src/bot_core/platform_media.py) 匹配成功时返回一个 `Share`
对象，包含 `url`、`kind`、`value` 等字段。
[share_preview.find_share](../src/bot_core/share_preview.py) 却把回调结果直接解包成
`kind, identifier`，要求返回的是二元组。
[platform_handlers.find](../src/bot_core/platform_handlers.py) 修复前直接连接这两个接口，
修复前没有把 `Share` 转换成二元组。现在由 `platform_handlers.find` 显式转换接口，
媒体分类器保留 `Share` 返回值，消息读取器仍从原 QQ 卡片提取标题、简介和封面。

离线复现使用标准库、从源码提取的纯函数和虚拟文字消息。样例地址为
`https://www.youtube.com/watch?v=dQw4w9WgXcQ`：

1. 分类得到 `Share(kind='video', value='youtube:dQw4w9WgXcQ', ...)`。
2. `find_share` 执行 `kind, identifier = result`。
3. 抛出 `TypeError: cannot unpack non-iterable Share object`。

此复现没有联网、导入插件、读取配置或发送 QQ 消息。快手、AcFun、YouTube 的自动
预览共用该调用链，因此修复前的有效链接会遇到相同的返回类型冲突。其它调用 `classify` 的
功能是否受到影响，要分别看其是否要求二元组，不能据此断定 GIF 转换也发生同样问题。

回归覆盖三个平台的文字链接、JSON 分享卡片、无匹配消息与完整抓取/回复流程。
修复前的源码会使新增用例抛出相同的接口异常，修复后均通过。

## 2. 损坏的网址阻止正常分享识别与去重

修复前，一条消息包含 `https://[broken` 和正常分享时，URL 解析抛出的 `ValueError`
会中断整个识别流程。即使消息识别成功，去重层再次读取网址也可能在此处停止。

现在 [share_preview.find_share](../src/bot_core/share_preview.py) 跳过分类时格式错误的
网址；[parsed_share.seed_for](../src/bot_core/parsed_share.py) 同样跳过无法解析的地址。
两处都会继续检查同一消息里的后续链接。其它类型的程序异常继续向外抛出。

回归分别验证损坏网址后的 X 分享仍可识别，以及 YouTube 分享仍能取得正确去重身份。

## 3. YouTube 频道、搜索与播放列表被误识别为单视频

修复前，只要 YouTube 地址带有合法的 `v` 参数，频道、搜索、播放列表或多余路径段
都可能得到单视频身份，进而触发自动解析。

现在 [canonical_url](../src/bot_core/parsed_share.py) 只把播放页 `watch`、短链接
`youtu.be` 和完整的 `shorts/embed/live` 单视频路径归一化为视频身份。
频道、搜索、播放列表以及多余路径段不再触发单视频解析。

回归同时验证不支持的路径被拒绝，以及五种原有单视频地址保留相同作品身份。

## 4. 损坏的封面地址使整个文字预览失败

修复前，公共预览处理器在筛选图片域名时没有处理 URL 格式错误。平台返回一张损坏
的封面地址，就会使整个预览抛出异常，标题和正文也无法发送。

现在 [platform_handlers.handle](../src/bot_core/platform_handlers.py) 逐张读取域名，
忽略损坏地址，继续处理其它正常图片与文字。图片下载仍受原有允许域名和大小限制。

该问题在修复前已单独复现 `ValueError: Invalid IPv6 URL`，修复后文字回复成功。

## 5. 带空用户名的网址绕过原有链接验证

媒体分类器原本使用用户名的真假值检查地址，导致 `https://:password@...` 和
`https://@...` 这种含用户信息但用户名为空的地址漏过检查。

现在 [platform_media.classify](../src/bot_core/platform_media.py) 按“字段是否存在”
检查用户名和密码，统一拒绝含用户信息的地址。正常公开链接的识别行为保留。
同一回归在修复前能复现六个子用例失败，修复后用户名为空和非空的情况均通过。

## 6. 监控台插件管理在切群、切范围时使用旧状态

修复前，读取群 A 的请求未完成时切到群 B，新的读取会被 `loading` 拦下；群 A 的
结果随后按群 B 的页面显示。切换全局/本群范围也有同样的问题，旧按钮可能按旧状态
操作新目标。保存期间重新绘制页面还可能过早解除按钮禁用。

现在 [features.js](../src/plugins/_message_dashboard/static/features.js) 记录请求和页面
各自所属的管理范围、Bot 与群。目标变化时撤下旧按钮，丢弃旧结果，并在已有请求结束
后补查当前目标。保存回执只更新原目标仍在显示的页面；保存中的按钮在重新绘制后仍
保持禁用。登录失效会清空插件列表，恢复登录后重新读取全局列表。

[前端回归](../tests/test_dashboard_plugins.cjs) 运行真实插件管理脚本并主动控制请求
返回顺序，覆盖切群、切范围、旧保存回执、登录恢复、保存中刷新和过期按钮。
在修复前的脚本上运行相同用例，会因没有补查新群而失败；修复后全部通过。

## 7. 命令帮助的旧测试与 emoji 命令示例冲突

可读性整理期间在不含真实配置的临时副本中执行了 394 项测试：393 项通过，1 项断言失败。
另有 7 项需要实际创建本地子进程的集成测试没有纳入这次隔离执行。

失败项为
`tests.test_ai_chat_help.HelpMenuTests.test_regular_user_cmd_sees_full_catalog_with_role_labels`。
它要求完整命令清单不含任何 emoji，但命令清单已有 emoji 混合功能的表情参数示例。

在同一临时副本中将全部 207 个业务 Python 模块恢复成修改前保存的源码，再单独执行
该测试，仍出现相同失败。由此确认它是整理前已有的断言冲突。现在的
[帮助菜单测试](../tests/test_ai_chat_help.py) 继续验证模型标签的装饰性 emoji 会被清除，
同时明确要求保留 `/emojimix 😎 😁` 参数示例。命令帮助的实际显示内容未改。

## 本次修复的验证结果

- 405 项隔离 Python 回归全部通过，包含新增的 11 项平台预览回归。
- 7 项本地进程集成检查全部通过：FFmpeg 实际裁片/GIF 转换、输出上限、超时取消、
  跨进程锁、重复服务启动、缺失程序错误，以及隐藏 CMD 首次输出前的 UTF-8 设置。
- 以上共 412 项 Python 测试。两个前端回归分别验证插件管理和健康面板。
- 全部业务 Python 模块与辅助脚本通过语法检查；JavaScript 语法、命令清单和生成
  文档同步检查通过。本轮有明确的行为修复，不再用上一轮“语法树等价”作为修复验证。

测试在不含真实配置、Cookie、模型密钥和运行数据的临时副本中执行。允许的本地进程
只有上述已审阅测试使用的 FFmpeg 和替身程序；未启动真实 QQ、RSSHub 或语音服务，
未请求真实平台接口、调用模型或发送 QQ 消息。外部平台当前可用性仍需实际运行观察。
