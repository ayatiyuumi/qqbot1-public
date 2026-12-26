/* 验证切换访问令牌、附件取消及消息列表替换。请求都留在测试进程内。 */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

class Element {
  constructor() {
    this.handlers = {};
    this.children = [];
    this.classList = { toggle() {}, add() {}, remove() {}, contains: () => true };
    this.dataset = {};
    this.value = "";
    this.style = { setProperty() {} };
    this.textContent = "";
  }
  append(...nodes) { this.children.push(...nodes); }
  replaceChildren(...nodes) { this.children = nodes; }
  setAttribute() {}
  querySelector(key) {
    if (key === "details[open]") return null;
    return this[key] ||= new Element();
  }
  contains() { return false; }
  addEventListener(name, fn) { this.handlers[name] = fn; }
  getBoundingClientRect() { return { top: 200 }; }
  close() { this.open = false; }
  showModal() { this.open = true; }
  set innerHTML(value) { throw new Error("不解析群聊 HTML"); }
}

function harness() {
  const elements = {};
  const get = id => elements[id] ||= new Element();
  const events = {}, requests = [], released = [];
  let created = 0;
  const context = {
    Event, AbortController, URLSearchParams, HTMLDetailsElement: Element, Option: Element,
    window: { addEventListener() {} },
    sessionStorage: { getItem: () => "original", setItem() {}, removeItem() {} },
    document: {
      addEventListener(name, handler) { (events[name] ||= []).push(handler); },
      dispatchEvent(event) { for (const fn of events[event.type] || []) fn(event); },
      getElementById: get, querySelectorAll: () => [], createTextNode: text => ({ textContent: text }),
      createElement: () => new Element(), createElementNS: () => new Element(),
      createDocumentFragment: () => new Element(),
    },
    setTimeout() {}, clearTimeout() {}, setInterval() {},
    URL: {
      createObjectURL: () => "blob:" + (++created),
      revokeObjectURL: url => released.push(url),
    },
    fetch: (url, opts) => new Promise(resolve => requests.push({
      url, opts, reply: (body, status = 200) => resolve({ status, ok: status === 200,
        json: async () => body, blob: async () => body }),
    })),
  };
  const source = name => fs.readFileSync(path.join(__dirname, "../src/plugins/_message_dashboard/static", name), "utf8");
  vm.runInNewContext(source("app.js"), context);
  vm.runInNewContext(source("features.js").split("/* 插件管理。")[0], context);
  const expand = id => {
    const target = new Element();
    target.dataset.recordId = String(id);
    target.open = true;
    context.document.dispatchEvent({ type: "toggle", target });
  };
  const login = token => {
    get("auth-token").value = token;
    get("auth-form").handlers.submit({ preventDefault() {} });
  };
  return { get, requests, login, expand, released, created: () => created, dashboard: context.window.dashboard };
}

const flush = () => new Promise(resolve => setImmediate(resolve));
const overview = { groups: [{ bot_id: "2", group_id: "1", group_name: "合成群" }], bots: [], stats: { message_count: 3 } };
const detail = { nodes: [{ segments: [{ type: "image", image_key: "key" }] }] };

async function main() {
  const { get, requests, login, expand, released, created, dashboard } = harness();
  const [oldOverview, oldList] = requests;
  login("next");
  assert.equal(oldOverview.opts.signal.aborted, true);
  assert.equal(oldList.opts.signal.aborted, true);
  const [list, summary] = requests.slice(2);
  assert.equal(summary.opts.headers.Authorization, "Bearer next");
  summary.reply(overview);
  list.reply({ items: [] });
  await flush();
  oldOverview.reply({}, 401);
  oldList.reply({ items: [] });
  await flush();
  assert.equal(dashboard.context().unauthorized, false);
  assert.equal(dashboard.context().overview.groups[0].group_name, "合成群");
  assert.equal(get("stat-messages").textContent, "3");

  expand(8);
  requests.at(-1).reply(detail);
  await flush();
  assert.match(requests.at(-1).url, /images\/key$/);
  requests.at(-1).reply("合成图片");
  await flush();
  assert.equal(created(), 1);
  expand(9);
  requests.at(-1).reply(detail);
  await flush();
  const image = requests.at(-1);
  expand(10);
  const stale = requests.at(-1);
  get("all-groups").handlers.click();
  assert.equal(image.opts.signal.aborted, true);
  assert.equal(stale.opts.signal.aborted, true);
  assert.deepEqual(released, ["blob:1"]);
  const expected = requests.length;
  image.reply("迟到图片");
  stale.reply(detail);
  await flush();
  assert.equal(created(), 1);
  assert.equal(requests.length, expected);

  requests.at(-1).reply({ detail: "令牌失效" }, 401);
  await flush();
  assert.equal(dashboard.context().unauthorized, true);
  assert.equal(dashboard.context().overview, null);
  assert.equal(get("stat-messages").textContent, "—");
  assert.equal(get("auth-dialog").open, true);
  assert.equal(get("refresh-button").disabled, true);
  assert.equal(requests.length, expected);
  console.log("切换凭证、退出鉴权、取消附件和拒收旧请求均通过。");
}

main().catch(error => { console.error(error); process.exitCode = 1; });
