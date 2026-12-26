/* 离线执行表情改标页。DOM、图片地址和请求顺序由测试控制。 */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

class Element {
  constructor(tag) {
    this.tag = tag;
    this.dataset = {};
    this.children = [];
    this.events = {};
    this.classList = { add() {}, toggle() {} };
    this.value = "";
  }
  get isConnected() { return this.tag === "main" || Boolean(this.parentNode?.isConnected); }
  append(...nodes) { for (const node of nodes) this.appendChild(node); }
  appendChild(node) { this.insertBefore(node, null); }
  insertBefore(node, next) {
    node.parentNode = this;
    this.children.splice(next ? this.children.indexOf(next) : this.children.length, 0, node);
  }
  remove() {
    const children = this.parentNode.children;
    children.splice(children.indexOf(this), 1);
    this.parentNode = null;
  }
  querySelectorAll(selector) {
    const tags = selector.split(", ");
    return this.children.flatMap(node => tags.includes(node.tag) ? [node] : node.querySelectorAll(selector));
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0]; }
  removeAttribute(key) { delete this[key]; }
  addEventListener(type, callback) { this.events[type] = callback; }
  set innerHTML(value) { throw new Error("不应把标注或接口错误作为 HTML 执行"); }
}

function harness() {
  const elements = new Map(["list", "status", "token", "search", "counts", "batch", "reload", "filters"]
    .map(id => [id, new Element(id === "list" ? "main" : id)]));
  const get = id => elements.get(id);
  const requests = [], released = [], watched = new Set();
  let onVisible, created = 0;
  const context = {
    document: { getElementById: get, createElement: tag => new Element(tag) },
    sessionStorage: { getItem: () => "test-only", setItem() {} },
    AbortController,
    URL: {
      createObjectURL: () => "blob:" + (++created),
      revokeObjectURL: url => released.push(url),
    },
    IntersectionObserver: class {
      constructor(callback) { onVisible = callback; }
      observe(img) { watched.add(img); }
      unobserve(img) { watched.delete(img); }
    },
    fetch: (url, options) => new Promise((resolve, reject) => {
      requests.push({ url, options, reject, reply: (body, status = 200) => resolve({
        status, ok: status === 200, json: async () => body, blob: async () => body,
      }) });
    }),
  };
  const source = fs.readFileSync(path.join(__dirname, "../src/plugins/ai_chat/sticker_audit_static/app.js"), "utf8");
  vm.runInNewContext(source, context);
  const search = value => { get("search").value = value; get("search").events.input(); };
  const viewport = (target, isIntersecting) => onVisible([{ target, isIntersecting }]);
  return { get, requests, released, watched, search, viewport, created: () => created };
}

const flush = () => new Promise(resolve => setImmediate(resolve));

async function main() {
  const { get, requests, released, watched, search, viewport, created } = harness();
  const items = Array.from({ length: 8 }, (_, i) => ({
    id: "图/" + i, name: i ? "小狗" : "小猫", has_image: true, incomplete: true,
  }));
  const list = get("list");
  requests[0].reply({ items });
  await flush();
  assert.equal(list.children.length, 8);
  assert.equal(watched.size, 8);
  assert.equal(requests.length, 1);
  const first = list.children[0], img = first.querySelector("img");
  viewport(img, true);
  viewport(img, true);
  assert.equal(requests.length, 2);
  assert.equal(requests[1].url, "api/stickers/" + encodeURIComponent(items[0].id) + "/image");
  assert.equal(requests[1].options.headers.authorization, "Bearer test-only");
  requests[1].reply("图片");
  await flush();
  assert.equal(img.src, "blob:1");
  const tags = first.querySelectorAll("input").find(node => node.name === "tags");
  tags.value = "   橘猫  晒太阳  ";
  search("小猫");
  assert.equal(list.children.length, 1);
  assert.equal(watched.size, 1);
  assert.equal(list.children[0], first);
  assert.equal(requests.length, 2);
  viewport(img, false);
  assert.deepEqual(released, ["blob:1"]);
  viewport(img, true);
  const imageRequest = requests.at(-1);
  const reload = get("reload").events.click();
  const pendingLoad = requests.at(-1);
  const save = first.querySelector("button").events.click();
  const posted = requests.at(-1);
  assert.equal(posted.options.headers["x-sticker-audit"], "1");
  assert.deepEqual(JSON.parse(posted.options.body).tags, ["橘猫", "晒太阳"]);
  posted.reply({ ...items[0], name: "小猫甲", incomplete: false });
  await save;
  assert.equal(imageRequest.options.signal.aborted, true);
  imageRequest.reply("过期图片");
  pendingLoad.reply({ items });
  await reload;
  await flush();
  assert.equal(created(), 1);
  assert.equal(list.children[0].querySelector("input").value, "小猫甲");
  search("");
  assert.deepEqual(list.children.map(node => node.dataset.id), items.map(item => item.id));
  const batch = get("batch").events.click();
  assert.equal(get("batch").disabled, true);
  assert.deepEqual(JSON.parse(requests.at(-1).options.body).ids, items.slice(1, 6).map(row => row.id));
  requests.at(-1).reply({}, 429);
  await batch;
  assert.equal(get("batch").disabled, false);
  assert.match(get("status").textContent, /已有一批/);
  const button = list.children[0].querySelector("button");
  const failed = button.events.click();
  requests.at(-1).reject(new Error("模拟断网"));
  await failed;
  assert.equal(button.disabled, false);
  assert.match(get("status").textContent, /模拟断网/);
  console.log("改标页的可见区加载、回收、筛选、保存、迟到响应和补标重试均通过。");
}

main().catch(error => { console.error(error); process.exitCode = 1; });
