# 可选的工作区启动文件

仓库本身就是 `qqbot1` 目录。只运行机器人时，直接按[快速开始](../README.md#二快速开始)操作即可。需要配套服务时，再将这里的文件复制到仓库的上一级。已有同名目录时先核对配置，避免覆盖。

```text
工作区/
├── qqbot1/                  克隆的仓库
├── 启动QQ机器人.bat          可选，双击前确认同级目录名为 qqbot1
└── rsshub-server/           按需复制整个模板目录
    ├── package.json
    └── server.mjs
```

## 本地 RSSHub

1. 准备支持 `--use-env-proxy` 的 Node.js。在工作区下的 `rsshub-server` 目录中运行 `npm install`。
2. 如需认证，在该目录自行创建 `.env`。保留默认的 `127.0.0.1:1200` 监听地址，确保端口与 [rsshub_launcher](../src/plugins/rsshub_launcher/README.md) 一致。
3. 由机器人启动器管理服务，或在服务目录执行 `node --use-env-proxy server.mjs`。`/_qqbot1/health` 用于确认服务身份，具体路由和登录状态需单独验证。

模板仅含启动代码和直接依赖版本。NapCat、各类模型网关、语音引擎和浏览器登录信息都需要在本机准备。
