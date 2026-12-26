/* 离线执行真实前端脚本，验证健康数据展示与退出鉴权后的清理。 */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

// 最小 DOM 替身只接受 textContent，故意拒绝 innerHTML；含 HTML 形状的插件名也必须作为文字展示。
class Element {
  constructor() { this.children = []; this.events = {}; this.dataset = {}; this.textContent = ""; this.open = true; }
  querySelectorAll(selector) {
    assert.equal(selector, "thead th");
    return ["", "", "状态", "时间", "待发", "耗时", "缓存"].map(short => ({dataset: {short}}));
  }
  append(child) { this.children.push(child); }
  replaceChildren(...children) { this.children = children; }
  addEventListener(name, handler) { this.events[name] = handler; }
  set innerHTML(value) { throw new Error("外部字符串必须使用 textContent"); }
}

// 给真实 health.js 提供受控健康快照：同时存在成功阶段和失败阶段、缓存指标及工作计数。
// 随后撤销认证再刷新，核对列表清空且没有继续请求后台。
async function main() {
  const elements = new Map(["health-panel", "health-rows", "health-note", "health-refresh"].map(id => [id, new Element()]));
  let unauthorized = false;
  const data = {
    started_at: 100, workload: {limits_enabled: false, queries: 2, active: {parser: 1, memes: 0, ai: 0}},
    items: [{name: "<img src=x onerror=alert(1)>", loaded: true, enabled: true,
      stages: {render_danmaku: {consecutive_failures: 1, error_type: "RuntimeError", last_outcome: "failure"},
        render_comments: {consecutive_failures: 0, last_success: 150, last_outcome: "success"}},
      gauges: {caches: {render: {entries: 2, hits: 7, misses: 3, observed_at: 180}}}}]
  };
  let requests = 0;
  const listeners = {};
  const context = {
    window: {dashboard: {context: () => ({unauthorized}), request: async () => { requests++; return data; }}},
    document: {hidden: false, getElementById: id => elements.get(id), createElement: () => new Element(),
      createDocumentFragment: () => new Element(), addEventListener: (name, callback) => { listeners[name] = callback; }},
    setInterval: () => {}, Date, AbortController
  };
  const source = fs.readFileSync(path.join(__dirname, "../src/plugins/_message_dashboard/static/health.js"), "utf8");
  vm.runInNewContext(source, context);
  await elements.get("health-refresh").events.click();
  const row = elements.get("health-rows").children[0].children[0];
  // 逐列检查真实脚本生成的七列顺序，再确认双阶段失败不会被另一个阶段的成功时间覆盖。
  assert.equal(row.children.length, 7);
  assert.equal(row.children[2].dataset.label, "状态");
  assert.equal(row.children[6].dataset.label, "缓存");
  assert.equal(row.children[0].textContent, data.items[0].name);
  assert.equal(row.className, "health-warning");
  assert.match(row.children[2].textContent, /弹幕词云失败/);
  assert.match(row.children[6].textContent, /词云 2 条 · 命中 7 次 \/ 未命中 3 次/);
  assert.match(elements.get("health-note").textContent, /耗时查询 2 个/);
  assert.match(elements.get("health-note").textContent, /数据抓取 1/);
  assert.match(elements.get("health-note").textContent, /当前运行的阶段/);
  assert.doesNotMatch(elements.get("health-note").textContent, /限流|受限|占用名额/);
  // 退出后展示数据和访问能力都应撤回；requests 保持 1，说明这次刷新只清理页面而未再次取数。
  unauthorized = true;
  await elements.get("health-refresh").events.click();
  assert.equal(requests, 1);
  assert.equal(elements.get("health-rows").children.length, 0);
  assert.equal(elements.get("health-note").textContent, "验证后显示健康信息");
  // 即使 fetch 实现忽略了取消，前一凭证的结果也不得重绘到新会话。
  unauthorized = false;
  let resolveOld, oldSignal;
  context.window.dashboard.request = (url, signal) => new Promise(resolve => {
    oldSignal = signal;
    resolveOld = resolve;
  });
  const oldRefresh = elements.get("health-refresh").events.click();
  listeners["dashboard:reset"]();
  assert.ok(oldSignal.aborted);
  context.window.dashboard.request = async () => ({items: [{name: "weather", label: "天气查询（weather）"}]});
  await elements.get("health-refresh").events.click();
  resolveOld(data);
  await oldRefresh;
  assert.equal(elements.get("health-rows").children[0].children[0].children[0].textContent, "天气查询（weather）");
  console.log("健康前端行为验证通过：7列指标、双词云失败、查询与阶段、缓存计数和鉴权清理。");
}

main().catch(error => { console.error(error); process.exitCode = 1; });
