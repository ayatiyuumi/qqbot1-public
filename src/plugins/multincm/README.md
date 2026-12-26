# 网易云点歌（multincm）

接入 [nonebot-plugin-multincm](https://github.com/lgc-NB2Dev/nonebot-plugin-multincm) 1.3.1.post1+qqbot1.1。


> 兼容包去掉了上游 `/get` 别名，避免与本项目 `image_store` 的 `/get` 冲突；请用 `/解析` / `/resolve` / `/parse`。
本机兼容包相对上游放宽了两项依赖，以便与现有环境共存：

-
onebot-plugin-htmlrender>=0.4.0,<0.5.0（复用棋类已装的 0.4.0，不升级）
- cachetools>=5.5.0,<6.0.0（兼容 ELF-RSS）

pyncm 已从 PyPI 下架；本项目使用 [Code-MonkeyZhang/pyncm](https://github.com/Code-MonkeyZhang/pyncm) 打的 1.8.1 wheel，放在 .community-wheels/。

## 发送方式（当前默认）

- **音乐卡片** + **语音**：NCM_SEND_AS_CARD=True、NCM_SEND_MEDIA=True、NCM_SEND_AS_FILE=False
- 语音转码：NCM_FFMPEG_EXECUTABLE 默认指向 imageio-ffmpeg 自带的 ffmpeg（项目已依赖）
- 另需 silk-python（已装）把音频编成 QQ 语音用的 silk

若改成上传文件：在 .env.prod 写 NCM_SEND_AS_FILE=True。

## 登录

默认 **游客**（NCM_ANONYMOUS=True），普通曲可听；VIP / 高音质需 Cookie：

1. 浏览器登录网页版网易云，F12 → Application/Storage → Cookies → 复制 MUSIC_U
2. .env.prod 写 NCM_COOKIE_MUSIC_U=...，并可去掉或设 NCM_ANONYMOUS=False
3. 重启 Bot

## NapCat 音卡签名（一般不必配）

默认把音卡交给协议端（NapCat）签名发送。若卡片发不出、日志提示签名失败，再自备签名服务并配置：

`dotenv
NCM_CARD_SIGN_URL=http://127.0.0.1:端口/签名路径
NCM_CARD_SIGN_TIMEOUT=5
`

与 LLOneBot / NapCat 共用同一签名地址即可；不配则继续走协议端自带签名。

## 命令

- /点歌 关键词或ID（别名：网易云 wyy 网易点歌 wydg wysong）
- /网易声音 /网易电台 /网易歌单 /网易专辑
- 回复卡片或链接：/解析 /直链 /上传 /歌词

默认常开；按群关闭用 /group switch 关 multincm。

<!-- command-catalog:start -->
## 命令与触发

本节由 `src/command_catalog.py` 生成。运行中 `/cmd multincm` 显示自己可用的普通入口；`/adm cmd multincm` 显示自己有角色权限的管理入口。菜单默认渲染为分页图片，末尾加 `文字` 可复制命令。`[参数]` 可省略，`a|b` 表示择一。

| 主命令与参数 | 功能 | 别名（参数相同） | 使用条件 |
|---|---|---|---|
| `/点歌 关键词或ID` | 搜索并点播网易云歌曲 | `/网易云`、`/wyy`、`/网易点歌`、`/wydg`、`/wysong` | `multincm` 普通命令白名单 |
| `/网易声音 名称或ID` | 搜索声音/节目 | `/wysy`、`/wyprog` | `multincm` 普通命令白名单 |
| `/网易电台 名称或ID` | 搜索电台 | `/wydt`、`/wydj` | `multincm` 普通命令白名单 |
| `/网易歌单 名称或ID` | 搜索歌单 | `/wygd`、`/wypli` | `multincm` 普通命令白名单 |
| `/网易专辑 名称或ID` | 搜索专辑 | `/wyzj`、`/wyal` | `multincm` 普通命令白名单 |
| `/解析` | 解析回复的音乐卡片或链接 | `/resolve`、`/parse` | `multincm` 普通命令白名单 |
| `/直链` | 获取下载直链 | `/direct` | `multincm` 普通命令白名单 |
| `/上传` | 下载并上传到群文件 | `/upload` | `multincm` 普通命令白名单 |
| `/歌词` | 以图片发送歌词 | `/lrc`、`/lyric`、`/lyrics` | `multincm` 普通命令白名单 |

使用说明：

- 默认常开；默认卡片+语音；游客登录；列表图复用 htmlrender；语音需 ffmpeg+silk。
<!-- command-catalog:end -->
