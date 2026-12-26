// RSSHub 本地服务启动脚本
//
// 作用：以「服务」方式运行已安装的 rsshub npm 包（默认监听 127.0.0.1:1200）。
// 配置（比如 TWITTER_AUTH_TOKEN）写在同目录的 .env 文件里，启动前会被读进环境变量。
//
// 为什么要单独写这个脚本？因为 npm 上的 rsshub 包默认是「库」而不是「服务器」，
// 没有可直接运行的命令行。这个脚本把它的 HTTP 服务拉起来，供机器人轮询使用。

// 阅读顺序：读取环境配置 → 定位安装包 → 导入路由 → 监听 HTTP 请求。
// 运行此文件会真正打开监听端口，通常由 rsshub_launcher 作为独立进程启动。
// 配置必须先准备，再导入 RSSHub，因为导入时就会读取 process.env。
// /_qqbot1/health 只确认本服务已响应；推特抓取是否成功要看具体路由请求。

import { readFile } from 'node:fs/promises';
import { fileURLToPath, pathToFileURL } from 'node:url';
import path from 'node:path';

// ---------------------------------------------------------------------------
// 1. 读取同目录的 .env 文件，把 key=value 写进 process.env（已存在的环境变量优先）
// ---------------------------------------------------------------------------
try {
    const envText = await readFile(path.join(path.dirname(fileURLToPath(import.meta.url)), '.env'), 'utf8');
    for (const rawLine of envText.split(/\r?\n/)) {
        const line = rawLine.trim();
        if (!line || line.startsWith('#')) continue;
        const eq = line.indexOf('=');
        if (eq === -1) continue;
        const key = line.slice(0, eq).trim();
        let value = line.slice(eq + 1).trim();
        if ((value.startsWith('"') && value.endsWith('"')) || (value.startsWith("'") && value.endsWith("'"))) {
            value = value.slice(1, -1);
        }
        if (key && process.env[key] === undefined) {
            process.env[key] = value;
        }
    }
} catch {
    // 此处捕获读取和解析阶段的异常，继续使用已有的系统环境变量。
    // 不会创建 .env，也不会把认证内容写到日志。
}

// 以「包」模式运行：使用 npm 包里预编译好的路由（含推特路由）。
// 这个模式下 RSSHub 会返回 JSON 而不是 RSS XML，机器人插件已按 JSON 格式适配。
process.env.IS_PACKAGE = 'true';

const PORT = Number(process.env.PORT || 1200);
const HOST = process.env.RSSHUB_HOST || '127.0.0.1';

// ---------------------------------------------------------------------------
// 2. 定位 rsshub 包，并动态找到它的 app 模块文件名
//    （app 模块文件名带构建哈希，每次版本可能不同，所以运行时从 pkg.mjs 里解析出来）
// ---------------------------------------------------------------------------
const pkgEntry = import.meta.resolve('rsshub');           // .../rsshub/dist-lib/pkg.mjs
const pkgMjsPath = fileURLToPath(pkgEntry);
const distLib = path.dirname(pkgMjsPath);                 // .../rsshub/dist-lib
const pkgSrc = await readFile(pkgMjsPath, 'utf8');
const match = pkgSrc.match(/import\("\.\/(app-[^"]+\.mjs)"\)/);
if (!match) {
    throw new Error('无法定位 rsshub 的 app 模块，请检查 rsshub 版本是否兼容。');
}
const appUrl = pathToFileURL(path.join(distLib, match[1])).href;

// ---------------------------------------------------------------------------
// 3. 导入 app（这一步会读取 process.env 里的配置，如 TWITTER_AUTH_TOKEN）
//    并用 @hono/node-server 启动 HTTP 服务
// ---------------------------------------------------------------------------
const { default: app } = await import(appUrl);
const { serve } = await import('@hono/node-server');

console.log(`[rsshub] 正在启动：http://${HOST}:${PORT}`);
console.log(`[rsshub] 推特订阅地址示例：http://${HOST}:${PORT}/twitter/user/博主名`);
serve({
    fetch: (request, ...args) => {
        // 只返回服务身份，不暴露环境变量或认证信息，也不触发推文抓取。
        if (request.method === 'GET' && new URL(request.url).pathname === '/_qqbot1/health') {
            return Response.json({ service: 'qqbot1-rsshub', status: 'ready' });
        }
        // 其它请求交给 RSSHub 路由，平台认证与内容抓取由安装包处理。
        return app.fetch(request, ...args);
    },
    port: PORT, hostname: HOST,
});
